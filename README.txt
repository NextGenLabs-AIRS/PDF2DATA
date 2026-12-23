PDF2CORPUS MASSIVE - START HERE
===============================

PURPOSE
-------
A single combined, resumable corpus for many PDFs, including nested folders.
It does NOT split pages into arbitrary Part-1 / Part-2 text chunks.
Each source PDF page becomes one complete JSONL page record, with the original
PDF path and page number retained. All books are in one common corpus while
source attribution is preserved.

FOLDER LAYOUT
-------------
PDF2CORPUS_MASSIVE/
  PDF_INPUT/                  Put all PDFs here; nested folders are allowed.
  OUTPUT/
    corpus.sqlite             Main database / source of truth.
    corpus.jsonl              One combined JSONL file, one record per PDF page.
    assets/images/            Extracted images, globally exact-hash deduplicated.
    assets/attachments/       Embedded PDF attachments.
    reports/run_report.json   Run summary.
    reports/errors.jsonl      Files/pages that could not be processed.
    .work/                    Resume spool files; normally cleaned after success.
  pdf2corpus.py               Main single Python engine.
  RUN.bat                     Start extraction.
  EXPORT_JSONL.bat            Rebuild corpus.jsonl from SQLite if needed.
  VERIFY.bat                  Check database integrity and asset files.

SETUP
-----
1. Extract this whole folder anywhere, for example C:\NOVA_AI\PDF2CORPUS_MASSIVE\
2. Put PDFs into PDF_INPUT. You may create any number of subfolders and use any
   filenames. The tool scans recursively; there is no subject-name requirement.
3. Double-click RUN.bat.
4. Main outputs appear in OUTPUT.

COMMAND LINE
------------
Run default:
  python pdf2corpus.py run

Fast native extraction, no OCR:
  python pdf2corpus.py run --workers 3 --ocr off

OCR low-text visual pages (default):
  python pdf2corpus.py run --workers 3 --ocr auto

Force OCR on every page (slow; requires Tesseract and language data):
  python pdf2corpus.py run --workers 2 --ocr all --ocr-language eng

Hindi + English OCR (only if both Tesseract language packs are installed):
  python pdf2corpus.py run --workers 2 --ocr auto --ocr-language eng+hin

Try line-based and whitespace/text-based table detection:
  python pdf2corpus.py run --table-strategy both

Store complete vector drawing path items (can greatly increase output):
  python pdf2corpus.py run --full-vectors

Force hash verification of every input file:
  python pdf2corpus.py run --rehash

Rebuild the single combined JSONL from the database:
  python pdf2corpus.py export

Verify database and images:
  python pdf2corpus.py verify

DATA DESIGN
-----------
- corpus.sqlite: unified searchable structured data. Tables include documents,
  sources, pages, elements, assets, page_assets and errors.
- corpus.jsonl: one JSON record per complete PDF page. No arbitrary chunking.
- Every page record preserves text as extracted by PyMuPDF, a best-effort sorted
  reading-order version, blocks/spans/font details, image references, table
  candidates, code/equation candidates, vectors, links, annotations, form fields,
  OCR text (if available) and quality flags.
- assets/images: the actual extracted binary images. Same exact image bytes are
  stored once and referenced from each page.
- All original text remains in the page record. Code/equation/table detection is
  only tagging; it never deletes or replaces the original page text.
- Short lines, single words, formulas and snippets are not filtered by length.
- Exact duplicate PDF files are recognized by SHA-256. Similar-looking or merely
  repeated text in different books is NOT removed.
- Original PDFs are read-only from the tool's perspective; it never modifies or
  deletes the source PDFs.

RESUME / SAFETY
---------------
- The scan uses file size + modified time as a fast cache. If either changes,
  the file is hashed again. Use --rehash for strict full SHA-256 rechecking.
- Extraction workers write a page spool so a stopped run can resume from pages
  already completed. Do not delete OUTPUT/.work during an unfinished run.
- SQLite is the source of truth. The JSONL master append has a recovery journal.
- If the machine shuts down during export, run RUN.bat again. If the JSONL file
  is deleted or damaged, run EXPORT_JSONL.bat to rebuild it from SQLite.
- Check errors.jsonl after each large run.

IMPORTANT LIMITS
----------------
- PyMuPDF can extract text/layout and embedded image data, but no general PDF
  parser can perfectly infer every diagram's meaning or every mathematical
  formula's semantics. Candidate labels are hints, not guaranteed classification.
- OCR requires the separate Tesseract executable and trained language files.
  Installing the Python package alone is not sufficient. Auto OCR is attempted
  only on pages with little native text and visual content. If Tesseract is
  unavailable, native extraction continues and the issue is logged.
- OCR for Hindi needs the Tesseract Hindi language pack (hin). Use eng+hin only
  after installing both language data packs.
- Scanned pages that have no extractable native text may need OCR. Handwriting,
  complex equations, low-quality scans, unusual fonts and multi-column layouts
  may need visual checking.
- Speed is not fixed per GB. Text-only digital PDFs can be fast; image-heavy,
  scanned, table-heavy or OCR-all documents can be much slower. The tool reports
  real measured timings on your machine rather than promising a fake speed.
- It uses process-based workers across different PDF files. Start with 2 or 3;
  increase only if CPU, RAM and disk throughput can sustain it. Do not use a very
  high worker count on a low-RAM machine.
- A 1-2 TB local library needs enough free disk for the SQLite database, JSONL
  text/metadata and extracted images. Output size depends on the content. For
  petabyte-scale data or multiple machines, a distributed storage/index system
  would be required; this local tool does not claim that one PC can process PB.

SOURCES / DESIGN NOTES
----------------------
PyMuPDF is used for fast native PDF text, layout, image and drawing extraction.
It is not run concurrently in threads: each worker process opens its own PDF.
SQLite stores structured metadata and complete page records; image binaries are
stored outside the database so the DB stays lighter. JSONL is an interchange
export, not a training dataset by itself. A later AI retrieval step can index
whole pages and create query-time passages with source references, without
rewriting or losing the original page records.

OPTIONAL FULL-TEXT SEARCH
-------------------------
After extraction, build a word-search index (this takes extra time and disk):
  python pdf2corpus.py index
or double-click BUILD_TEXT_INDEX.bat.

Search indexed page text:
  python pdf2corpus.py search "ray tracing"
or double-click SEARCH.bat.

The FTS5 index is optional because a very large index consumes extra disk space.
If more PDFs are added later, run RUN.bat first; changed/new page records are
updated in the index when it already exists. Re-run BUILD_TEXT_INDEX.bat if you
want a complete rebuild.

OPTIONAL SINGLE PLAIN-TEXT COPY
-------------------------------
To create OUTPUT/corpus.txt with all pages in one file and simple source/page
markers (no artificial splitting):
  python pdf2corpus.py text-export
or double-click EXPORT_TEXT.bat.

OPTIONAL VECTOR-PAGE ARCHIVE
----------------------------
To additionally save a complete page SVG for pages that contain vector
figures/drawings:
  python pdf2corpus.py run --svg-pages
This can use substantially more storage because it saves a whole page vector
representation, not just the small diagram crop. It is opt-in, not default.

DEEP DETAIL MODE
----------------
Double-click RUN_DEEP_DETAIL.bat for more visual/vector information:
- lines + text-style table detection
- full vector path item metadata
- one full-page SVG for pages containing vector drawings
- automatic OCR for low-native-text visual pages
It may create much more data and take longer. Use RUN.bat for the normal balanced
mode. Deep mode is suitable for selected technical books where diagrams matter.

SEPARATE TYPE EXPORTS (OPTIONAL)
--------------------------------
The main corpus always remains unified. For tools that prefer separate data
classes, run:
  python pdf2corpus.py typed-export
or double-click EXPORT_TYPED_DATA.bat.
It creates OUTPUT/typed_data/ with documents.jsonl, tables.jsonl,
elements.jsonl, code_candidates.jsonl, equation_candidates.jsonl, images.jsonl
and vectors.jsonl. These are indexed views of the master corpus, not replacements.
CONFIG/page_record.schema.json documents the page JSON format.
