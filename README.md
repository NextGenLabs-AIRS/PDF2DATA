# PDF2DATA
it is an tool kit which can be used in making data from pdfs for Ai training and this is an open-source repositore so everyone can use this tool kit .
# 📄 PDF2DATA — Automated PDF-to-AI Training Dataset Toolkit

**PDF2DATA** is an open-source, zero-configuration toolkit built to transform unstructured PDF documents into clean, structured, and multimodal-ready datasets for AI and Machine Learning training. 

Standard PDF text extractors often strip away visual context—leaving text disconnected from charts, technical diagrams, and illustrations. **PDF2DATA** solves this problem by automatically extracting high-resolution raster images, crisp Scalable Vector Graphics (`SVG`), and structured text notes while injecting exact file path references directly into the text where each diagram belongs.

---

## 🎯 Why Use PDF2DATA?

* **Built for Modern AI Pipelines:** Ideal for preparing training corpora for Large Language Models (LLMs), Vision-Language Models (VLMs), and Retrieval-Augmented Generation (RAG) systems.
* **Preserves Visual-Text Context:** Instead of losing diagrams or dumping them into a separate unlinked folder, the generated `.txt` files record the exact relative path of every extracted visual at its original position in the document.
* **Dual Processing Modes:** Choose between fast standard extraction or deep high-DPI vector extraction depending on your dataset quality requirements.
* **One-Click Automation:** Designed with simple `.bat` runners so anyone can process batches of PDFs without writing complex command-line scripts.

---

## ⚙️ End-to-End Architecture & Workflow

```text
+-----------------------------------------------------------------------+

|                         1. INPUT STAGE                                |
|                                                                       |
|   [ Your Raw PDFs ]  --->  Drop into  --->  [ PDF_INPUT/ ]            |
+-----------------------------------------------------------------------+
                                   |
                                   v
+-----------------------------------------------------------------------+

|                         2. PROCESSING STAGE                           |
|                                                                       |
|                     Choose Your Execution Mode:                       |
|                                                                       |
|         +------------------------+------------------------+           |
|         |  Standard Mode (Fast)  | Deep Mode (High-Detail)|           |
|         v                        v                        |           |
|    [ RUN.bat ]          [ RUN_DEEP_DETAIL.bat ]           |           |
|    - Rapid text parsing  - High-DPI image rendering       |           |
|    - Standard images     - Scalable SVG vector extraction |           |
+-----------------------------------------------------------------------+
                                   |
                                   v
+-----------------------------------------------------------------------+

|                         3. OUTPUT STAGE                               |
|                                                                       |
|   Auto-generated inside  --->  [ OUTPUT/ ]                            |
|                                                                       |
|   ├── images/   ---> High-DPI PNG/JPG figures & illustrations         |
|   ├── svg/      ---> Lossless vector diagrams & technical charts      |
|   └── data.txt  ---> Clean notes with embedded [DIAGRAM_PATH] links   |
+-----------------------------------------------------------------------+
```

---

## 🚀 Step-by-Step Usage Guide

### Step 1: Place PDFs in the Input Folder
1. Locate the **`PDF_INPUT`** directory in the root folder of the project.
2. Copy and paste one or multiple `.pdf` files (textbooks, research papers, manuals, notes, etc.) into **`PDF_INPUT`**.

### Step 2: Launch the Extraction Runner
Double-click one of the two automated batch scripts based on your needs:

| Runner Script | Best For | What It Does |
| :--- | :--- | :--- |
| **`RUN.bat`** | Quick datasets & text-heavy PDFs | Rapidly extracts clean text and standard-resolution images. |
| **`RUN_DEEP_DETAIL.bat`** | Technical papers, diagrams & VLMs | Renders high-DPI images and extracts lossless **`SVG`** vector graphics for maximum visual clarity. |

*Once clicked, the tool automatically scans `PDF_INPUT`, processes every file sequentially, and saves the results without requiring any manual input.*

### Step 3: Explore Your AI-Ready Data
When the process finishes, open the **`OUTPUT`** folder. All extracted assets and text files are neatly organized and ready for tokenization or model training.

---

## 📂 Output Directory & Data Formats

After execution, your **`OUTPUT`** folder will look like this:

```text
PDF2DATA/
├── PDF_INPUT/                   # Place your source PDFs here
├── OUTPUT/                      # All generated AI training data appears here
│   ├── images/                  # High-DPI raster images (.png / .jpg)
│   │   ├── doc1_page02_fig1.png
│   │   └── doc1_page05_fig2.png
│   ├── svg/                     # Vector graphics (.svg) from RUN_DEEP_DETAIL.bat
│   │   └── doc1_page04_diag1.svg
│   └── doc1_dataset.txt         # Structured notes + inline diagram paths
├── RUN.bat                      # Standard extraction launcher
└── RUN_DEEP_DETAIL.bat          # High-DPI & SVG extraction launcher
```

### 📝 How Text & Diagram Paths Are Linked (`TXT` Format)
In AI training, knowing *where* a diagram belongs in the surrounding explanation is critical. **PDF2DATA** formats the `.txt` output so that clean notes flow naturally, and whenever a visual element is encountered, its exact file path is written inline:

```text
====================================================================
DOCUMENT: Transformer_Architecture_Notes.pdf | PAGE: 4
====================================================================

1. Self-Attention Mechanism
The attention function maps a query and a set of key-value pairs to an 
output, where the query, keys, values, and output are all vectors.

[EXTRACTED_DIAGRAM]: OUTPUT/svg/doc1_page04_diag1.svg
[IMAGE_PREVIEW]: OUTPUT/images/doc1_page04_fig1.png

As shown in the vector diagram above, scaled dot-product attention 
computes the weights assigned to each value...
```

This structure allows your data loader scripts to easily parse text blocks and load the matching `SVG` or high-DPI image whenever a `[EXTRACTED_DIAGRAM]` tag is detected.

---

## 💡 Best Practices for Optimal Results
* **Use `RUN_DEEP_DETAIL.bat` for STEM & Technical PDFs:** Circuit diagrams, mathematical graphs, flowcharts, and architectural blueprints retain infinite zoom clarity when exported as `.svg`.
* **Batch Processing:** You can drop dozens of PDFs into `PDF_INPUT` at once; the tool processes them automatically in a single run.
* **Clean Input Folder:** Clear out old PDFs from `PDF_INPUT` before starting a new batch if you do not want to re-process previous files.

---

## 🤝 Contributing & License
**PDF2DATA** is open-source and distributed under the **Apache-2.0 License**. Everyone is welcome to use, modify, and contribute to this toolkit. Feel free to fork the repository, report issues, or submit pull requests to help make AI dataset preparation faster and more accurate!
