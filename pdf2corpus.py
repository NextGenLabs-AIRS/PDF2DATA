#!/usr/bin/env python3
"""PDF2CORPUS MASSIVE

A resumable, page-preserving PDF corpus builder.

- Recursively scans nested input folders.
- Stores all documents in one SQLite database and one append-only JSONL corpus.
- Keeps one complete record per source PDF page (no arbitrary text chunking).
- Extracts page text, layout blocks/spans, table candidates, image assets,
  vector summaries, links, annotations, form fields, fonts, bookmarks and
  embedded files where supported by the installed PyMuPDF version.
- Uses process-based parallelism across PDFs (PyMuPDF is not thread-safe).
- Uses SHA-256 for exact PDF/image deduplication; never removes short/common text.
- Supports safe resume after interruption and explicit verification/re-export.

Requires: Python 3.10+ and PyMuPDF 1.24+ (newer is recommended).
OCR requires the separate Tesseract application and language data.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import io
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

APP_NAME = "PDF2CORPUS MASSIVE"
SCHEMA_VERSION = "pdf2corpus-page-v1"

CODE_RE = re.compile(
    r"(?im)^\s*(?:def\s+|class\s+|async\s+def\s+|import\s+|from\s+\S+\s+import\s+|"
    r"#include\s*[<\"]|using\s+namespace\s+|public\s+(?:static\s+)?|private\s+|"
    r"function\s+|const\s+\w+\s*=|let\s+\w+\s*=|var\s+\w+\s*=|SELECT\s+|CREATE\s+TABLE\s+|"
    r"for\s*\(|while\s*\(|if\s*\(|return\s+|package\s+|namespace\s+|#\s*include)"
)
MATH_RE = re.compile(r"(?:[=<>±×÷√∑∫∂∆πλμσθΩαβγ≤≥≈≠∞∝∴∵]|\\(?:frac|sqrt|sum|int|alpha|beta|theta)|\b(?:sin|cos|tan|log|ln|lim)\s*\()")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json_default(obj: Any) -> Any:
    # PyMuPDF geometry objects (Point, Rect, Quad) are sequence-like but are
    # not ordinary Python lists. Preserve numeric coordinates when possible.
    if isinstance(obj, (bytes, bytearray)):
        return {"_binary_bytes_not_embedded": len(obj)}
    if hasattr(obj, "x0") and hasattr(obj, "y0") and hasattr(obj, "x1") and hasattr(obj, "y1"):
        return [float(obj.x0), float(obj.y0), float(obj.x1), float(obj.y1)]
    if hasattr(obj, "x") and hasattr(obj, "y"):
        return [float(obj.x), float(obj.y)]
    try:
        return list(obj)
    except Exception:
        return str(obj)


def json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=_json_default)


def clean_ext(ext: str | None, default: str = "bin") -> str:
    ext = (ext or default).lower().lstrip(".")
    ext = re.sub(r"[^a-z0-9]+", "", ext)
    return (ext or default)[:12]


def sha256_file(path: Path, chunk_size: int = 8 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def atomic_save_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        with tmp.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.replace(tmp, path)
        except FileExistsError:
            tmp.unlink(missing_ok=True)
    finally:
        tmp.unlink(missing_ok=True)


def safe_float(value: Any) -> Any:
    try:
        return float(value)
    except Exception:
        return value


def rect_list(value: Any) -> list[float] | None:
    try:
        return [float(x) for x in value]
    except Exception:
        return None


def classify_block(text: str) -> list[str]:
    """Conservative labels only. Text is always retained in the main page record."""
    tags: list[str] = []
    stripped = text.strip()
    if not stripped:
        return tags
    lines = [x for x in stripped.splitlines() if x.strip()]
    code_hits = sum(1 for line in lines if CODE_RE.search(line))
    syntax_hits = sum(1 for ch in stripped if ch in "{}[]();=<>#")
    if code_hits >= 1 or (len(lines) >= 3 and syntax_hits >= 5 and " " in stripped):
        tags.append("code_candidate")
    math_hits = len(MATH_RE.findall(stripped))
    if math_hits >= 1 and (math_hits >= 2 or len(stripped) < 180):
        tags.append("equation_candidate")
    if len(lines) <= 3 and len(stripped) < 180:
        tags.append("short_block_preserved")
    return tags


def page_text_blocks(page: Any, images_root: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return normalized text/image blocks and conservative typed candidates.

    Image bytes are saved immediately, page by page, so they never accumulate
    in RAM and the PDF page dictionary is not extracted a second time.
    """
    data = page.get_text("dict")
    blocks: list[dict[str, Any]] = []
    elements: list[dict[str, Any]] = []
    for bno, block in enumerate(data.get("blocks", [])):
        btype = int(block.get("type", 0))
        bbox = rect_list(block.get("bbox"))
        if btype == 0:
            lines_out = []
            text_lines = []
            for line in block.get("lines", []):
                spans_out = []
                line_text_parts = []
                for span in line.get("spans", []):
                    st = str(span.get("text", ""))
                    line_text_parts.append(st)
                    spans_out.append({
                        "text": st,
                        "bbox": rect_list(span.get("bbox")),
                        "origin": rect_list(span.get("origin")),
                        "font": span.get("font"),
                        "size": safe_float(span.get("size")),
                        "flags": span.get("flags"),
                        "color": span.get("color"),
                        "alpha": span.get("alpha"),
                    })
                line_text = "".join(line_text_parts)
                text_lines.append(line_text)
                lines_out.append({
                    "text": line_text,
                    "bbox": rect_list(line.get("bbox")),
                    "direction": rect_list(line.get("dir")),
                    "wmode": line.get("wmode"),
                    "spans": spans_out,
                })
            block_text = "\n".join(text_lines)
            tags = classify_block(block_text)
            entry = {
                "block_no": bno,
                "type": "text",
                "bbox": bbox,
                "text": block_text,
                "lines": lines_out,
                "tags": tags,
            }
            blocks.append(entry)
            for tag in tags:
                if tag.endswith("_candidate"):
                    elements.append({
                        "kind": tag,
                        "block_no": bno,
                        "text": block_text,
                        "bbox": bbox,
                        "details": {"detector": "conservative_regex_v1", "is_candidate_not_ground_truth": True},
                    })
        elif btype == 1:
            raw = block.get("image")
            ext = clean_ext(block.get("ext"), "bin")
            asset = None
            if isinstance(raw, (bytes, bytearray)) and raw:
                blob = bytes(raw)
                digest = sha256_bytes(blob)
                asset_path = Path("assets") / "images" / f"{digest}.{ext}"
                asset = {
                    "sha256": digest,
                    "relative_path": asset_path.as_posix(),
                    "ext": ext,
                    "bytes": len(blob),
                    "width": block.get("width"),
                    "height": block.get("height"),
                }
                atomic_save_bytes(images_root / f"{digest}.{ext}", blob)
            blocks.append({
                "block_no": bno,
                "type": "image",
                "bbox": bbox,
                "width": block.get("width"),
                "height": block.get("height"),
                "ext": ext,
                "asset": asset,
            })
        else:
            # Preserve non-text block metadata. Unknown types are not discarded.
            blocks.append({"block_no": bno, "type": f"other_{btype}", "bbox": bbox})
    return blocks, elements


def extract_tables(page: Any, strategy: str) -> list[dict[str, Any]]:
    if not hasattr(page, "find_tables") or strategy == "off":
        return []
    strategies = [strategy]
    if strategy == "both":
        strategies = ["lines", "text"]
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for st in strategies:
        try:
            # Some PyMuPDF builds print an informational layout-package hint
            # for every call. Suppress this chatter in large batch runs.
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                finder = page.find_tables(strategy=st)
            for idx, table in enumerate(getattr(finder, "tables", []) or []):
                try:
                    cells = table.extract()
                except Exception:
                    cells = []
                key = json_dumps(cells)
                if not cells or key in seen:
                    continue
                seen.add(key)
                out.append({
                    "table_index": len(out),
                    "strategy": st,
                    "bbox": rect_list(getattr(table, "bbox", None)),
                    "row_count": len(cells),
                    "column_count": max((len(r) for r in cells if r), default=0),
                    "cells": cells,
                })
        except Exception as exc:
            out.append({"table_index": len(out), "strategy": st, "extraction_error": str(exc)[:500]})
    return out


def extract_drawings(page: Any, include_items: bool = False) -> list[dict[str, Any]]:
    try:
        drawings = page.get_drawings()
    except Exception:
        return []
    out = []
    for i, d in enumerate(drawings):
        item = {
            "drawing_no": i,
            "type": d.get("type"),
            "rect": rect_list(d.get("rect")),
            "width": safe_float(d.get("width")),
            "color": d.get("color"),
            "fill": d.get("fill"),
            "fill_opacity": safe_float(d.get("fill_opacity")),
            "stroke_opacity": safe_float(d.get("stroke_opacity")),
            "closePath": d.get("closePath"),
            "item_count": len(d.get("items", [])),
        }
        if include_items:
            item["items"] = d.get("items", [])
        out.append(item)
    return out


def extract_annotations(page: Any) -> list[dict[str, Any]]:
    out = []
    try:
        annotations = page.annots()
        if annotations:
            for a in annotations:
                info = a.info or {}
                out.append({
                    "type": list(a.type) if a.type else None,
                    "rect": rect_list(a.rect),
                    "info": info,
                    "flags": a.flags,
                    "colors": a.colors,
                    "opacity": a.opacity,
                })
    except Exception:
        pass
    return out


def extract_widgets(page: Any) -> list[dict[str, Any]]:
    out = []
    try:
        widgets = page.widgets()
        if widgets:
            for w in widgets:
                out.append({
                    "field_name": w.field_name,
                    "field_label": w.field_label,
                    "field_value": w.field_value,
                    "field_type": w.field_type_string,
                    "rect": rect_list(w.rect),
                    "button_states": getattr(w, "button_states", None),
                })
    except Exception:
        pass
    return out


def extract_links(page: Any) -> list[dict[str, Any]]:
    out = []
    try:
        for link in page.get_links():
            item = dict(link)
            if "from" in item:
                item["from"] = rect_list(item["from"])
            if "to" in item:
                item["to"] = rect_list(item["to"])
            out.append(item)
    except Exception:
        pass
    return out


def extract_page_fonts(doc: Any, page_index: int) -> list[dict[str, Any]]:
    out = []
    try:
        for row in doc.get_page_fonts(page_index, full=True):
            out.append({"font_tuple": list(row)})
    except Exception:
        pass
    return out


def _read_spool_pages(spool: Path) -> set[int]:
    """Read valid records and discard a possibly truncated final JSONL line."""
    seen: set[int] = set()
    if not spool.exists():
        return seen
    good_end = 0
    with spool.open("rb+") as f:
        while True:
            line = f.readline()
            if not line:
                good_end = f.tell()
                break
            try:
                record = json.loads(line.decode("utf-8"))
                pno = int(record["page_number"])
                seen.add(pno)
                good_end = f.tell()
            except Exception:
                break
        f.seek(0, os.SEEK_END)
        if f.tell() != good_end:
            f.truncate(good_end)
    return seen


def extract_pdf_worker(task: dict[str, Any]) -> dict[str, Any]:
    """Worker process: open one PDF, stream one complete record per page to spool."""
    import pymupdf

    pdf_path = Path(task["absolute_path"])
    doc_id = task["doc_id"]
    spool = Path(task["spool_path"])
    images_root = Path(task["images_root"])
    attachments_root = Path(task["attachments_root"])
    svg_root = Path(task["svg_root"])
    relative_path = task["relative_path"]
    options = task["options"]
    spool.parent.mkdir(parents=True, exist_ok=True)
    images_root.mkdir(parents=True, exist_ok=True)
    attachments_root.mkdir(parents=True, exist_ok=True)
    svg_root.mkdir(parents=True, exist_ok=True)
    seen = _read_spool_pages(spool)
    start = time.time()
    doc = pymupdf.open(pdf_path)
    try:
        if getattr(doc, "needs_pass", False) and not doc.authenticate(""):
            raise RuntimeError("PDF is password-protected; no password was supplied.")
        metadata = doc.metadata or {}
        try:
            toc = doc.get_toc(simple=False)
        except Exception:
            toc = []
        page_count = len(doc)
        attachment_records = []
        try:
            attachment_count = doc.embfile_count()
        except Exception:
            attachment_count = 0
        for ai in range(attachment_count):
            try:
                info = doc.embfile_info(ai) or {}
                data = doc.embfile_get(ai)
                if data:
                    digest = sha256_bytes(data)
                    name = clean_ext(Path(info.get("filename", "attachment.bin")).suffix, "bin")
                    asset_rel = Path("assets") / "attachments" / f"{digest}.{name}"
                    atomic_save_bytes(attachments_root / f"{digest}.{name}", data)
                    attachment_records.append({
                        "index": ai, "filename": info.get("filename"), "description": info.get("desc"),
                        "sha256": digest, "relative_path": asset_rel.as_posix(), "bytes": len(data),
                    })
            except Exception as exc:
                attachment_records.append({"index": ai, "error": str(exc)[:500]})

        ocr_runtime_disabled = False
        ocr_unavailable_message = None
        with spool.open("a", encoding="utf-8", newline="\n") as out:
            for page_index in range(page_count):
                page_no = page_index + 1
                if page_no in seen:
                    continue
                page = doc[page_index]
                raw_text = page.get_text("text", sort=False)
                sorted_text = page.get_text("text", sort=True)
                blocks, elements = page_text_blocks(page, images_root)
                images: list[dict[str, Any]] = [b for b in blocks if b.get("type") == "image"]
                tables = extract_tables(page, options["table_strategy"])
                for t in tables:
                    if "cells" in t:
                        elements.append({
                            "kind": "table_candidate", "table_index": t["table_index"],
                            "text": "\n".join(" | ".join("" if c is None else str(c) for c in row) for row in t["cells"]),
                            "bbox": t.get("bbox"), "details": {"strategy": t.get("strategy"), "cells": t["cells"]},
                        })
                drawings = extract_drawings(page, options["full_vectors"])
                page_svg = None
                if options["svg_pages"] and drawings:
                    try:
                        svg_bytes = page.get_svg_image(text_as_path=False).encode("utf-8")
                        svg_sha = sha256_bytes(svg_bytes)
                        svg_rel = Path("assets") / "page_svg" / f"{doc_id}_p{page_no:06d}.svg"
                        atomic_save_bytes(Path(task["svg_root"]) / f"{doc_id}_p{page_no:06d}.svg", svg_bytes)
                        page_svg = {"sha256": svg_sha, "relative_path": svg_rel.as_posix(), "ext": "svg", "bytes": len(svg_bytes)}
                    except Exception as exc:
                        page_svg = {"error": str(exc)[:500]}
                links = extract_links(page)
                annotations = extract_annotations(page)
                widgets = extract_widgets(page)
                fonts = extract_page_fonts(doc, page_index)
                ocr_text = None
                ocr_error = None
                if options["ocr"] != "off" and not ocr_runtime_disabled:
                    image_or_vector = bool(images or drawings)
                    should_ocr = options["ocr"] == "all" or (
                        options["ocr"] == "auto" and len(raw_text.strip()) < options["ocr_min_chars"] and image_or_vector
                    )
                    if should_ocr:
                        try:
                            tp = page.get_textpage_ocr(
                                language=options["ocr_language"],
                                dpi=options["ocr_dpi"],
                                full=True,
                            )
                            ocr_text = page.get_text("text", textpage=tp)
                        except Exception as exc:
                            ocr_error = str(exc)[:600]
                            ocr_runtime_disabled = True
                            ocr_unavailable_message = ocr_error
                # Image records in the page JSON intentionally contain only references, never raw binary blobs.
                quality_flags = []
                if not raw_text.strip() and not images:
                    quality_flags.append("no_native_text_or_embedded_image_found")
                if len(raw_text.strip()) < options["ocr_min_chars"]:
                    quality_flags.append("low_native_text_volume")
                if ocr_error:
                    quality_flags.append("ocr_failed_or_unavailable")
                page_rect = page.rect
                record = {
                    "schema": SCHEMA_VERSION,
                    "doc_id": doc_id,
                    "source_path": relative_path,
                    "file_name": pdf_path.name,
                    "document_metadata": metadata if page_no == 1 else None,
                    "bookmarks": toc if page_no == 1 else None,
                    "embedded_attachments": attachment_records if page_no == 1 else None,
                    "page_number": page_no,
                    "page_count": page_count,
                    "page_size_points": [float(page_rect.width), float(page_rect.height)],
                    "rotation": int(page.rotation),
                    "text": raw_text,
                    "text_reading_order_best_effort": sorted_text,
                    "text_char_count": len(raw_text),
                    "blocks": blocks,
                    "tables": tables,
                    "images": images,
                    "elements": elements,
                    "vectors": drawings,
                    "page_svg": page_svg,
                    "links": links,
                    "annotations": annotations,
                    "form_fields": widgets,
                    "fonts": fonts,
                    "ocr_text": ocr_text,
                    "ocr_error": ocr_error,
                    "quality_flags": quality_flags,
                }
                out.write(json_dumps(record) + "\n")
                out.flush()
        return {
            "doc_id": doc_id,
            "absolute_path": str(pdf_path),
            "relative_path": relative_path,
            "file_size": pdf_path.stat().st_size,
            "page_count": page_count,
            "metadata": metadata,
            "toc": toc,
            "attachments": attachment_records,
            "ocr_unavailable_message": ocr_unavailable_message,
            "elapsed_seconds": round(time.time() - start, 3),
            "spool_path": str(spool),
            "status": "complete",
        }
    finally:
        doc.close()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS documents (
  doc_id TEXT PRIMARY KEY,
  canonical_path TEXT NOT NULL,
  file_name TEXT NOT NULL,
  file_size INTEGER NOT NULL,
  page_count INTEGER,
  metadata_json TEXT,
  toc_json TEXT,
  attachments_json TEXT,
  status TEXT NOT NULL DEFAULT 'pending',
  error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sources (
  relative_path TEXT PRIMARY KEY,
  absolute_path TEXT NOT NULL,
  doc_id TEXT NOT NULL,
  file_size INTEGER NOT NULL,
  mtime_ns INTEGER NOT NULL,
  last_seen TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sources_doc ON sources(doc_id);
CREATE TABLE IF NOT EXISTS pages (
  doc_id TEXT NOT NULL,
  page_no INTEGER NOT NULL,
  text_chars INTEGER NOT NULL,
  record_json TEXT NOT NULL,
  PRIMARY KEY(doc_id, page_no)
);
CREATE INDEX IF NOT EXISTS idx_pages_doc_page ON pages(doc_id, page_no);
CREATE TABLE IF NOT EXISTS elements (
  doc_id TEXT NOT NULL,
  page_no INTEGER NOT NULL,
  element_no INTEGER NOT NULL,
  kind TEXT NOT NULL,
  text TEXT,
  bbox_json TEXT,
  details_json TEXT,
  PRIMARY KEY(doc_id, page_no, element_no)
);
CREATE INDEX IF NOT EXISTS idx_elements_kind ON elements(kind);
CREATE TABLE IF NOT EXISTS assets (
  asset_sha TEXT PRIMARY KEY,
  asset_type TEXT NOT NULL,
  extension TEXT,
  relative_path TEXT NOT NULL,
  byte_size INTEGER,
  width INTEGER,
  height INTEGER
);
CREATE TABLE IF NOT EXISTS page_assets (
  doc_id TEXT NOT NULL,
  page_no INTEGER NOT NULL,
  asset_sha TEXT NOT NULL,
  asset_index INTEGER NOT NULL,
  bbox_json TEXT,
  role TEXT,
  PRIMARY KEY(doc_id, page_no, asset_index, asset_sha)
);
CREATE TABLE IF NOT EXISTS errors (
  error_id INTEGER PRIMARY KEY AUTOINCREMENT,
  timestamp TEXT NOT NULL,
  source_path TEXT,
  stage TEXT NOT NULL,
  message TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS export_journal (
  doc_id TEXT PRIMARY KEY,
  status TEXT NOT NULL,
  start_offset INTEGER,
  updated_at TEXT NOT NULL
);
"""


def connect_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=120)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    return conn


def log_error(conn: sqlite3.Connection, log_path: Path, source: str, stage: str, message: str) -> None:
    conn.execute("INSERT INTO errors(timestamp,source_path,stage,message) VALUES(?,?,?,?)", (utc_now(), source, stage, message))
    conn.commit()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json_dumps({"timestamp": utc_now(), "source_path": source, "stage": stage, "message": message}) + "\n")


def iter_pdf_paths(root: Path) -> Iterable[Path]:
    # os.walk is streaming: it does not load the entire library into memory.
    for current, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            if name.lower().endswith(".pdf"):
                yield Path(current) / name


def hash_candidate(path: Path) -> tuple[str, int, int]:
    st = path.stat()
    return sha256_file(path), st.st_size, st.st_mtime_ns


def upsert_source(conn: sqlite3.Connection, rel: str, absolute: str, doc_id: str, size: int, mtime_ns: int) -> None:
    conn.execute(
        "INSERT INTO sources(relative_path,absolute_path,doc_id,file_size,mtime_ns,last_seen) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(relative_path) DO UPDATE SET absolute_path=excluded.absolute_path,doc_id=excluded.doc_id,"
        "file_size=excluded.file_size,mtime_ns=excluded.mtime_ns,last_seen=excluded.last_seen",
        (rel, absolute, doc_id, size, mtime_ns, utc_now()),
    )


def recover_jsonl_append(conn: sqlite3.Connection, corpus_path: Path) -> None:
    rows = conn.execute("SELECT doc_id,start_offset FROM export_journal WHERE status='writing'").fetchall()
    if not rows:
        return
    if corpus_path.exists():
        # Only one parent process appends, so the interrupted document is the last append.
        with corpus_path.open("r+b") as f:
            for _, offset in rows:
                f.truncate(int(offset or 0))
                break
    for doc_id, _ in rows:
        conn.execute("UPDATE export_journal SET status='pending',start_offset=NULL,updated_at=? WHERE doc_id=?", (utc_now(), doc_id))
    conn.commit()


def ingest_spool(conn: sqlite3.Connection, summary: dict[str, Any], spool: Path, output_root: Path) -> int:
    doc_id = summary["doc_id"]
    rel = summary["relative_path"]
    now = utc_now()
    conn.execute(
        "INSERT INTO documents(doc_id,canonical_path,file_name,file_size,page_count,metadata_json,toc_json,attachments_json,status,error,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(doc_id) DO UPDATE SET "
        "canonical_path=excluded.canonical_path,file_name=excluded.file_name,file_size=excluded.file_size,"
        "page_count=excluded.page_count,metadata_json=excluded.metadata_json,toc_json=excluded.toc_json,"
        "attachments_json=excluded.attachments_json,status='processing',error=NULL,updated_at=excluded.updated_at",
        (doc_id, rel, Path(rel).name, summary["file_size"], summary["page_count"], json_dumps(summary.get("metadata", {})),
         json_dumps(summary.get("toc", [])), json_dumps(summary.get("attachments", [])), "processing", None, now, now),
    )
    image_root = output_root / "assets" / "images"
    attachment_root = output_root / "assets" / "attachments"
    count = 0
    with spool.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            record = json.loads(line)
            pno = int(record["page_number"])
            try:
                conn.execute("DELETE FROM pages_fts WHERE doc_id=? AND page_no=?", (doc_id, pno))
            except sqlite3.OperationalError:
                pass
            conn.execute(
                "INSERT INTO pages(doc_id,page_no,text_chars,record_json) VALUES(?,?,?,?) "
                "ON CONFLICT(doc_id,page_no) DO UPDATE SET text_chars=excluded.text_chars,record_json=excluded.record_json",
                (doc_id, pno, int(record.get("text_char_count", 0)), json_dumps(record)),
            )
            try:
                fts_text = (record.get("text") or "") + "\n" + (record.get("ocr_text") or "")
                conn.execute("INSERT INTO pages_fts(doc_id,page_no,text) VALUES(?,?,?)", (doc_id, pno, fts_text))
            except sqlite3.OperationalError:
                pass
            conn.execute("DELETE FROM elements WHERE doc_id=? AND page_no=?", (doc_id, pno))
            conn.execute("DELETE FROM page_assets WHERE doc_id=? AND page_no=?", (doc_id, pno))
            for eno, el in enumerate(record.get("elements", [])):
                conn.execute(
                    "INSERT INTO elements(doc_id,page_no,element_no,kind,text,bbox_json,details_json) VALUES(?,?,?,?,?,?,?)",
                    (doc_id, pno, eno, el.get("kind", "unknown"), el.get("text"), json_dumps(el.get("bbox")), json_dumps(el.get("details", {}))),
                )
            asset_index = 0
            for im in record.get("images", []):
                asset = im.get("asset") or {}
                digest = asset.get("sha256")
                if not digest:
                    continue
                rel_asset = asset.get("relative_path", "")
                conn.execute(
                    "INSERT OR IGNORE INTO assets(asset_sha,asset_type,extension,relative_path,byte_size,width,height) VALUES(?,?,?,?,?,?,?)",
                    (digest, "image", asset.get("ext"), rel_asset, asset.get("bytes"), asset.get("width"), asset.get("height")),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO page_assets(doc_id,page_no,asset_sha,asset_index,bbox_json,role) VALUES(?,?,?,?,?,?)",
                    (doc_id, pno, digest, asset_index, json_dumps(im.get("bbox")), "embedded_image"),
                )
                asset_index += 1
            svg_asset = record.get("page_svg") or {}
            if svg_asset.get("sha256") and svg_asset.get("relative_path"):
                conn.execute(
                    "INSERT OR IGNORE INTO assets(asset_sha,asset_type,extension,relative_path,byte_size,width,height) VALUES(?,?,?,?,?,?,?)",
                    (svg_asset["sha256"], "page_svg", "svg", svg_asset["relative_path"], svg_asset.get("bytes"), None, None),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO page_assets(doc_id,page_no,asset_sha,asset_index,bbox_json,role) VALUES(?,?,?,?,?,?)",
                    (doc_id, pno, svg_asset["sha256"], asset_index, None, "full_page_svg"),
                )
            conn.commit()
            count += 1
    # Record attachments separately in the same assets catalogue.
    for a in summary.get("attachments", []):
        if a.get("sha256"):
            conn.execute(
                "INSERT OR IGNORE INTO assets(asset_sha,asset_type,extension,relative_path,byte_size,width,height) VALUES(?,?,?,?,?,?,?)",
                (a["sha256"], "attachment", Path(a.get("relative_path", "")).suffix.lstrip("."), a.get("relative_path"), a.get("bytes"), None, None),
            )
    conn.execute("UPDATE documents SET status='complete',error=NULL,updated_at=? WHERE doc_id=?", (utc_now(), doc_id))
    conn.commit()
    return count


def append_doc_jsonl(conn: sqlite3.Connection, doc_id: str, spool: Path, corpus_path: Path) -> None:
    row = conn.execute("SELECT status FROM export_journal WHERE doc_id=?", (doc_id,)).fetchone()
    if row and row[0] == "done":
        return
    corpus_path.parent.mkdir(parents=True, exist_ok=True)
    start_offset = corpus_path.stat().st_size if corpus_path.exists() else 0
    conn.execute(
        "INSERT INTO export_journal(doc_id,status,start_offset,updated_at) VALUES(?,?,?,?) "
        "ON CONFLICT(doc_id) DO UPDATE SET status='writing',start_offset=excluded.start_offset,updated_at=excluded.updated_at",
        (doc_id, "writing", start_offset, utc_now()),
    )
    conn.commit()
    with corpus_path.open("ab") as dst, spool.open("rb") as src:
        shutil.copyfileobj(src, dst, length=8 * 1024 * 1024)
        dst.flush()
        os.fsync(dst.fileno())
    conn.execute("UPDATE export_journal SET status='done',updated_at=? WHERE doc_id=?", (utc_now(), doc_id))
    conn.commit()


def append_doc_from_db(conn: sqlite3.Connection, doc_id: str, corpus_path: Path) -> None:
    """Crash-safe append of one completed document, sourced from SQLite."""
    row = conn.execute("SELECT status FROM export_journal WHERE doc_id=?", (doc_id,)).fetchone()
    if row and row[0] == "done":
        return
    corpus_path.parent.mkdir(parents=True, exist_ok=True)
    start_offset = corpus_path.stat().st_size if corpus_path.exists() else 0
    conn.execute(
        "INSERT INTO export_journal(doc_id,status,start_offset,updated_at) VALUES(?,?,?,?) "
        "ON CONFLICT(doc_id) DO UPDATE SET status='writing',start_offset=excluded.start_offset,updated_at=excluded.updated_at",
        (doc_id, "writing", start_offset, utc_now()),
    )
    conn.commit()
    with corpus_path.open("ab") as dst:
        for (record_json,) in conn.execute("SELECT record_json FROM pages WHERE doc_id=? ORDER BY page_no", (doc_id,)):
            dst.write(record_json.encode("utf-8"))
            dst.write(b"\n")
        dst.flush()
        os.fsync(dst.fileno())
    conn.execute("UPDATE export_journal SET status='done',updated_at=? WHERE doc_id=?", (utc_now(), doc_id))
    conn.commit()


def export_pending_documents(conn: sqlite3.Connection, corpus_path: Path) -> None:
    pending = conn.execute(
        "SELECT d.doc_id FROM documents d LEFT JOIN export_journal e ON e.doc_id=d.doc_id "
        "WHERE d.status='complete' AND (e.doc_id IS NULL OR e.status!='done') ORDER BY d.canonical_path"
    ).fetchall()
    for (doc_id,) in pending:
        append_doc_from_db(conn, doc_id, corpus_path)
        stale_spool = corpus_path.parent / ".work" / f"{doc_id}.pages.jsonl"
        stale_spool.unlink(missing_ok=True)


def write_report(conn: sqlite3.Connection, report_path: Path, started: float, scanned: int, new_docs: int, errors: int) -> None:
    docs = conn.execute("SELECT COUNT(*) FROM documents WHERE status='complete'").fetchone()[0]
    pages = conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
    image_count, image_bytes = conn.execute("SELECT COUNT(*),COALESCE(SUM(byte_size),0) FROM assets WHERE asset_type='image'").fetchone()
    stats = {
        "tool": APP_NAME,
        "schema_version": SCHEMA_VERSION,
        "updated_at": utc_now(),
        "elapsed_seconds_this_run": round(time.time() - started, 2),
        "pdf_paths_scanned_this_run": scanned,
        "new_or_incomplete_documents_processed_this_run": new_docs,
        "errors_this_run": errors,
        "complete_unique_documents_in_database": docs,
        "total_pages_in_database": pages,
        "unique_extracted_images": image_count,
        "unique_image_bytes": image_bytes,
        "database_is_source_of_truth": True,
        "corpus_jsonl_is_append_only_page_export": True,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = report_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, report_path)
    print("\nRUN SUMMARY")
    for k, v in stats.items():
        print(f"  {k}: {v}")


def run_pipeline(args: argparse.Namespace) -> int:
    input_root = Path(args.input).resolve()
    output_root = Path(args.output).resolve()
    if not input_root.exists():
        print(f"ERROR: input folder not found: {input_root}")
        return 2
    output_root.mkdir(parents=True, exist_ok=True)
    for name in ["assets/images", "assets/attachments", "assets/page_svg", ".work", "reports", "typed_data"]:
        (output_root / name).mkdir(parents=True, exist_ok=True)
    db_path = output_root / "corpus.sqlite"
    corpus_path = output_root / "corpus.jsonl"
    error_log = output_root / "reports" / "errors.jsonl"
    conn = connect_db(db_path)
    recover_jsonl_append(conn, corpus_path)
    export_pending_documents(conn, corpus_path)
    started = time.time()
    scanned = processed = errors = 0
    workers = max(1, int(args.workers))
    batch_size = max(1, int(args.batch_size))
    options = {
        "ocr": args.ocr,
        "ocr_language": args.ocr_language,
        "ocr_dpi": args.ocr_dpi,
        "ocr_min_chars": args.ocr_min_chars,
        "table_strategy": args.table_strategy,
        "full_vectors": args.full_vectors,
        "svg_pages": args.svg_pages,
    }
    print(f"{APP_NAME} | workers={workers} | batch_size={batch_size} | OCR={args.ocr}")
    print(f"Input : {input_root}\nOutput: {output_root}")

    def make_batches() -> Iterable[list[Path]]:
        batch: list[Path] = []
        for p in iter_pdf_paths(input_root):
            batch.append(p)
            if len(batch) >= batch_size:
                yield batch
                batch = []
        if batch:
            yield batch

    try:
        with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as pool:
            for file_batch in make_batches():
                scanned += len(file_batch)
                # Hash only new/changed files. Same size + mtime is cached; --rehash forces a full read.
                hash_jobs: dict[concurrent.futures.Future, tuple[Path, str]] = {}
                candidates: list[tuple[Path, str, int, int]] = []
                for path in file_batch:
                    try:
                        st = path.stat()
                        rel = path.relative_to(input_root).as_posix()
                        old = conn.execute("SELECT doc_id,file_size,mtime_ns FROM sources WHERE relative_path=?", (rel,)).fetchone()
                        if old and not args.rehash and int(old[1]) == st.st_size and int(old[2]) == st.st_mtime_ns:
                            digest = old[0]
                            upsert_source(conn, rel, str(path), digest, st.st_size, st.st_mtime_ns)
                            status = conn.execute("SELECT status FROM documents WHERE doc_id=?", (digest,)).fetchone()
                            if status and status[0] == "complete":
                                continue
                            candidates.append((path, digest, st.st_size, st.st_mtime_ns))
                        else:
                            # New/changed: hash in a bounded I/O thread pool (no PyMuPDF runs in threads).
                            candidates.append((path, "__HASH_PENDING__", st.st_size, st.st_mtime_ns))
                    except Exception as exc:
                        errors += 1
                        log_error(conn, error_log, str(path), "scan", str(exc))
                pending = [x for x in candidates if x[1] == "__HASH_PENDING__"]
                if pending:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, max(1, workers))) as hash_pool:
                        futs = {hash_pool.submit(sha256_file, item[0]): item for item in pending}
                        resolved = {}
                        for future in concurrent.futures.as_completed(futs):
                            item = futs[future]
                            try:
                                resolved[str(item[0])] = future.result()
                            except Exception as exc:
                                errors += 1
                                log_error(conn, error_log, str(item[0]), "hash", str(exc))
                    updated_candidates = []
                    for path, digest, size, mtime_ns in candidates:
                        if digest == "__HASH_PENDING__":
                            digest = resolved.get(str(path))
                            if not digest:
                                continue
                            rel = path.relative_to(input_root).as_posix()
                            upsert_source(conn, rel, str(path), digest, size, mtime_ns)
                        updated_candidates.append((path, digest, size, mtime_ns))
                    candidates = updated_candidates
                    conn.commit()

                tasks = []
                seen_ids = set()
                for path, digest, size, mtime_ns in candidates:
                    if digest in seen_ids:
                        continue
                    seen_ids.add(digest)
                    rel = path.relative_to(input_root).as_posix()
                    # If identical bytes were already completed through another path, no new extraction is needed.
                    status = conn.execute("SELECT status FROM documents WHERE doc_id=?", (digest,)).fetchone()
                    if status and status[0] == "complete":
                        continue
                    spool = output_root / ".work" / f"{digest}.pages.jsonl"
                    tasks.append({
                        "absolute_path": str(path), "relative_path": rel, "doc_id": digest,
                        "spool_path": str(spool),
                        "images_root": str(output_root / "assets" / "images"),
                        "attachments_root": str(output_root / "assets" / "attachments"),
                        "svg_root": str(output_root / "assets" / "page_svg"),
                        "options": options,
                    })
                futures = {pool.submit(extract_pdf_worker, task): task for task in tasks}
                for future in concurrent.futures.as_completed(futures):
                    task = futures[future]
                    try:
                        summary = future.result()
                        spool = Path(summary["spool_path"])
                        page_rows = ingest_spool(conn, summary, spool, output_root)
                        append_doc_from_db(conn, summary["doc_id"], corpus_path)
                        processed += 1
                        print(f"[OK] {summary['relative_path']} | {summary['page_count']} pages | {page_rows} page records | {summary['elapsed_seconds']}s")
                        if summary.get("ocr_unavailable_message"):
                            print(f"[OCR NOTE] {summary['relative_path']}: {summary['ocr_unavailable_message']}")
                        spool.unlink(missing_ok=True)
                    except Exception as exc:
                        errors += 1
                        msg = f"{type(exc).__name__}: {exc}"
                        log_error(conn, error_log, task.get("relative_path", ""), "extract_or_ingest", msg + "\n" + traceback.format_exc(limit=4))
                        print(f"[ERROR] {task.get('relative_path')}: {msg}")
                        conn.execute(
                            "INSERT INTO documents(doc_id,canonical_path,file_name,file_size,status,error,created_at,updated_at) "
                            "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(doc_id) DO UPDATE SET status='error',error=excluded.error,updated_at=excluded.updated_at",
                            (task["doc_id"], task["relative_path"], Path(task["relative_path"]).name, 0, "error", msg, utc_now(), utc_now()),
                        )
                        conn.commit()
        export_pending_documents(conn, corpus_path)
        write_report(conn, output_root / "reports" / "run_report.json", started, scanned, processed, errors)
        print(f"\nMASTER CORPUS: {corpus_path}")
        print(f"DATABASE     : {db_path}")
        print("One complete source-PDF page = one corpus JSONL record. No arbitrary text chunking.")
        return 0 if errors == 0 else 1
    finally:
        conn.close()


def export_full(args: argparse.Namespace) -> int:
    output_root = Path(args.output).resolve()
    db_path = output_root / "corpus.sqlite"
    if not db_path.exists():
        print(f"Database not found: {db_path}")
        return 2
    conn = connect_db(db_path)
    target = output_root / "corpus.jsonl"
    tmp = target.with_suffix(".jsonl.tmp")
    count = 0
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        for (record_json,) in conn.execute(
            "SELECT p.record_json FROM pages p JOIN documents d ON d.doc_id=p.doc_id "
            "WHERE d.status='complete' ORDER BY d.canonical_path,p.page_no"
        ):
            f.write(record_json)
            f.write("\n")
            count += 1
            if count % 10000 == 0:
                f.flush()
    os.replace(tmp, target)
    conn.execute("DELETE FROM export_journal")
    conn.execute(
        "INSERT INTO export_journal(doc_id,status,start_offset,updated_at) "
        "SELECT doc_id,'done',NULL,? FROM documents WHERE status='complete'",
        (utc_now(),),
    )
    conn.commit()
    conn.close()
    print(f"Rebuilt {target} with {count:,} complete page records.")
    return 0


def verify_db(args: argparse.Namespace) -> int:
    output_root = Path(args.output).resolve()
    db_path = output_root / "corpus.sqlite"
    if not db_path.exists():
        print(f"Database not found: {db_path}")
        return 2
    conn = sqlite3.connect(db_path)
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    docs = conn.execute("SELECT COUNT(*) FROM documents WHERE status='complete'").fetchone()[0]
    pages = conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
    assets = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    missing_assets = 0
    for (rel,) in conn.execute("SELECT relative_path FROM assets"):
        if not (output_root / rel).exists():
            missing_assets += 1
    corpus = output_root / "corpus.jsonl"
    corpus_lines = 0
    if corpus.exists():
        with corpus.open("rb") as f:
            for _ in f:
                corpus_lines += 1
    corpus_match = corpus.exists() and corpus_lines == pages
    error_count = conn.execute("SELECT COUNT(*) FROM errors").fetchone()[0]
    print(f"SQLite integrity : {integrity}")
    print(f"Complete docs    : {docs:,}")
    print(f"Page records     : {pages:,}")
    print(f"Unique assets    : {assets:,}")
    print(f"Missing assets   : {missing_assets:,}")
    print(f"Corpus JSONL     : {corpus_lines:,}/{pages:,} lines ({'OK' if corpus_match else 'MISMATCH/NOT EXPORTED'})")
    print(f"Logged errors    : {error_count:,}")
    conn.close()
    return 0 if integrity == "ok" and missing_assets == 0 and corpus_match else 1


def export_typed_data(args: argparse.Namespace) -> int:
    """Create separate type views without modifying the unified page corpus."""
    output_root = Path(args.output).resolve()
    db_path = output_root / "corpus.sqlite"
    if not db_path.exists():
        print(f"Database not found: {db_path}")
        return 2
    typed_root = output_root / "typed_data"
    typed_root.mkdir(parents=True, exist_ok=True)
    conn = connect_db(db_path)
    targets = {
        "documents.jsonl": typed_root / "documents.jsonl",
        "tables.jsonl": typed_root / "tables.jsonl",
        "elements.jsonl": typed_root / "elements.jsonl",
        "code_candidates.jsonl": typed_root / "code_candidates.jsonl",
        "equation_candidates.jsonl": typed_root / "equation_candidates.jsonl",
        "images.jsonl": typed_root / "images.jsonl",
        "vectors.jsonl": typed_root / "vectors.jsonl",
    }
    temps = {name: path.with_suffix(path.suffix + ".tmp") for name, path in targets.items()}
    counts = {name: 0 for name in targets}
    handles = {name: path.open("w", encoding="utf-8", newline="\n") for name, path in temps.items()}
    try:
        for doc_id, path, file_name, file_size, page_count, metadata_json, toc_json, attachments_json in conn.execute(
            "SELECT doc_id,canonical_path,file_name,file_size,page_count,metadata_json,toc_json,attachments_json "
            "FROM documents WHERE status='complete' ORDER BY canonical_path"
        ):
            rec = {
                "doc_id": doc_id, "source_path": path, "file_name": file_name,
                "file_size": file_size, "page_count": page_count,
                "metadata": json.loads(metadata_json or "{}"),
                "bookmarks": json.loads(toc_json or "[]"),
                "embedded_attachments": json.loads(attachments_json or "[]"),
            }
            handles["documents.jsonl"].write(json_dumps(rec) + "\n")
            counts["documents.jsonl"] += 1
        cursor = conn.execute(
            "SELECT d.canonical_path,d.file_name,p.doc_id,p.page_no,p.record_json "
            "FROM pages p JOIN documents d ON d.doc_id=p.doc_id "
            "WHERE d.status='complete' ORDER BY d.canonical_path,p.page_no"
        )
        for source_path, file_name, doc_id, page_no, record_json in cursor:
            record = json.loads(record_json)
            base = {"doc_id": doc_id, "source_path": source_path, "file_name": file_name, "page_number": page_no}
            for table in record.get("tables", []):
                if "cells" in table:
                    handles["tables.jsonl"].write(json_dumps({**base, **table}) + "\n")
                    counts["tables.jsonl"] += 1
            for element in record.get("elements", []):
                item = {**base, **element}
                handles["elements.jsonl"].write(json_dumps(item) + "\n")
                counts["elements.jsonl"] += 1
                if element.get("kind") == "code_candidate":
                    handles["code_candidates.jsonl"].write(json_dumps(item) + "\n")
                    counts["code_candidates.jsonl"] += 1
                elif element.get("kind") == "equation_candidate":
                    handles["equation_candidates.jsonl"].write(json_dumps(item) + "\n")
                    counts["equation_candidates.jsonl"] += 1
            for image in record.get("images", []):
                handles["images.jsonl"].write(json_dumps({**base, **image}) + "\n")
                counts["images.jsonl"] += 1
            for vector in record.get("vectors", []):
                handles["vectors.jsonl"].write(json_dumps({**base, **vector}) + "\n")
                counts["vectors.jsonl"] += 1
        for f in handles.values():
            f.flush()
            os.fsync(f.fileno())
            f.close()
        for name, tmp in temps.items():
            os.replace(tmp, targets[name])
        print("Typed exports written:")
        for name, count in counts.items():
            print(f"  {name}: {count:,} records")
        return 0
    except Exception:
        for f in handles.values():
            try:
                f.close()
            except Exception:
                pass
        raise
    finally:
        conn.close()


def export_plain_text(args: argparse.Namespace) -> int:
    output_root = Path(args.output).resolve()
    db_path = output_root / "corpus.sqlite"
    if not db_path.exists():
        print(f"Database not found: {db_path}")
        return 2
    conn = connect_db(db_path)
    target = output_root / "corpus.txt"
    tmp = target.with_suffix(".txt.tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as out:
        cursor = conn.execute(
            "SELECT d.canonical_path,p.page_no,p.record_json FROM pages p "
            "JOIN documents d ON d.doc_id=p.doc_id WHERE d.status='complete' ORDER BY d.canonical_path,p.page_no"
        )
        for source_path, page_no, record_json in cursor:
            out.write(f"\n\n========== SOURCE: {source_path} | PDF PAGE: {page_no} ==========\n")
            try:
                page_record = json.loads(record_json)
                raw_text = page_record.get("text") or ""
                ocr_text = page_record.get("ocr_text")
            except Exception:
                raw_text, ocr_text = "", None
            out.write(raw_text)
            if ocr_text:
                out.write("\n[OCR TEXT - separate recognition layer]\n")
                out.write(ocr_text)
    os.replace(tmp, target)
    conn.close()
    print(f"Created combined plain-text export: {target}")
    return 0


def build_text_index(args: argparse.Namespace) -> int:
    output_root = Path(args.output).resolve()
    db_path = output_root / "corpus.sqlite"
    if not db_path.exists():
        print(f"Database not found: {db_path}")
        return 2
    conn = connect_db(db_path)
    try:
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(doc_id UNINDEXED, page_no UNINDEXED, text, tokenize='unicode61')")
        conn.execute("DELETE FROM pages_fts")
        conn.commit()
        total = conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
        done = 0
        cursor = conn.execute("SELECT doc_id,page_no,record_json FROM pages ORDER BY doc_id,page_no")
        batch = []
        for doc_id, page_no, record_json in cursor:
            try:
                page_record = json.loads(record_json)
                searchable_text = (page_record.get("text") or "") + "\n" + (page_record.get("ocr_text") or "")
            except Exception:
                searchable_text = ""
            batch.append((doc_id, page_no, searchable_text))
            if len(batch) >= 1000:
                conn.executemany("INSERT INTO pages_fts(doc_id,page_no,text) VALUES(?,?,?)", batch)
                conn.commit()
                done += len(batch)
                print(f"Indexed {done:,}/{total:,} pages", end="\r", flush=True)
                batch.clear()
        if batch:
            conn.executemany("INSERT INTO pages_fts(doc_id,page_no,text) VALUES(?,?,?)", batch)
            conn.commit()
            done += len(batch)
        print(f"\nFull-text index ready: {done:,} pages")
        return 0
    except sqlite3.OperationalError as exc:
        print(f"FTS5 is unavailable in this Python SQLite build: {exc}")
        return 2
    finally:
        conn.close()


def search_text(args: argparse.Namespace) -> int:
    output_root = Path(args.output).resolve()
    db_path = output_root / "corpus.sqlite"
    if not db_path.exists():
        print(f"Database not found: {db_path}")
        return 2
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT f.doc_id,f.page_no,d.canonical_path,snippet(pages_fts,2,'[',']',' … ',18) "
            "FROM pages_fts f JOIN documents d ON d.doc_id=f.doc_id WHERE pages_fts MATCH ? "
            "ORDER BY rank LIMIT ?", (args.query, args.limit)
        ).fetchall()
        if not rows:
            print("No matches. Build/update the full-text index with: python pdf2corpus.py index")
            return 0
        for doc_id, page_no, path, snippet_text in rows:
            print(f"\n{path} | page {page_no} | {doc_id[:12]}")
            print(f"  {snippet_text}")
        return 0
    except sqlite3.OperationalError as exc:
        print(f"Search index missing or query invalid: {exc}")
        print("Build it with: python pdf2corpus.py index")
        return 2
    finally:
        conn.close()


def add_common_paths(parser: argparse.ArgumentParser) -> None:
    root = Path(__file__).resolve().parent
    parser.add_argument("--input", default=str(root / "PDF_INPUT"), help="Input folder; nested PDF folders are scanned.")
    parser.add_argument("--output", default=str(root / "OUTPUT"), help="Unified output folder.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=APP_NAME)
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", help="Scan PDFs and incrementally build the master corpus.")
    add_common_paths(run)
    default_workers = min(4, max(1, (os.cpu_count() or 2)))
    run.add_argument("--workers", type=int, default=default_workers, help="Separate processes across PDFs; start with 2-4.")
    run.add_argument("--batch-size", type=int, default=64, help="How many paths to schedule at a time; does not load the full library into RAM.")
    run.add_argument("--rehash", action="store_true", help="Recalculate SHA-256 even when file size and modified time are unchanged.")
    run.add_argument("--ocr", choices=["off", "auto", "all"], default="auto", help="auto OCRs low-text visual pages; requires Tesseract installed separately.")
    run.add_argument("--ocr-language", default="eng", help="Tesseract language code, e.g. eng or eng+hin if both packs are installed.")
    run.add_argument("--ocr-dpi", type=int, default=180)
    run.add_argument("--ocr-min-chars", type=int, default=35)
    run.add_argument("--table-strategy", choices=["off", "lines", "text", "both"], default="lines")
    run.add_argument("--full-vectors", action="store_true", help="Store vector drawing items, increasing output size.")
    run.add_argument("--svg-pages", action="store_true", help="Save full-page SVGs for pages with vector drawings; can increase output size significantly.")
    exp = sub.add_parser("export", help="Rebuild corpus.jsonl from the SQLite source of truth.")
    add_common_paths(exp)
    ver = sub.add_parser("verify", help="Run SQLite integrity and asset existence checks.")
    add_common_paths(ver)
    typed = sub.add_parser("typed-export", help="Export tables, code/equation candidates, images and vectors into separate JSONL views.")
    add_common_paths(typed)
    txt = sub.add_parser("text-export", help="Create one combined plain-text file with source and page markers.")
    add_common_paths(txt)
    idx = sub.add_parser("index", help="Build optional SQLite FTS5 full-text search index.")
    add_common_paths(idx)
    search = sub.add_parser("search", help="Search pages after building the optional FTS5 index.")
    add_common_paths(search)
    search.add_argument("query", help="FTS5 query; quote phrases, e.g. \"ray tracing\"")
    search.add_argument("--limit", type=int, default=20)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.command is None:
        # Running `python pdf2corpus.py` directly means the standard run command.
        args = parser.parse_args(["run"] + sys.argv[1:])
    if args.command == "run":
        if args.workers < 1:
            parser.error("--workers must be at least 1")
        return run_pipeline(args)
    if args.command == "export":
        return export_full(args)
    if args.command == "verify":
        return verify_db(args)
    if args.command == "typed-export":
        return export_typed_data(args)
    if args.command == "text-export":
        return export_plain_text(args)
    if args.command == "index":
        return build_text_index(args)
    if args.command == "search":
        return search_text(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
