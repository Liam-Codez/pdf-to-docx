# pdf-to-docx

Convert **native digital**, **image-based / scanned**, and **hybrid** PDF files into **clean, genuinely editable Microsoft Word (`.docx`)** documents in Python.

---

## Why This Tool?

Most PDF-to-Word tools fail in one of three ways when given PDFs created from images or scans:

1. **Flat Picture Dump**: Standard converters embed the scanned page as a giant uneditable picture inside Word.
2. **Floating Textbox Chaos**: Layout-rigid OCR exporters wrap every single line in an absolute-positioned frame, causing overlapping text as soon as you edit a sentence.
3. **Plain-Text Wall**: Naive `image_to_string` scripts dump raw text with hard line breaks at the end of every visual line, destroying headings, bullet lists, and tables.

**`pdf-to-docx`** solves all three by reconstructing **native, flowing Word document structure**:

- **Automatic Per-Page Hybrid Detection**: Uses rich vector/span extraction (`PyMuPDF`) on digital pages and automatically switches to a 300-DPI preprocessing + OCR + layout pipeline on image-only, scanned, or font-corrupted pages.
- **Image Enhancement & Sub-0.1° Deskewing**: Removes scanner edge bars, straightens tilted scans via coarse-to-fine projection-profile variance maximization, and normalizes uneven camera/flatbed shadows (`OpenCV`).
- **Dual OCR Engine Support**: Works out of the box with **Tesseract 5 LSTM** (`pytesseract`) and **RapidOCR** (`rapidocr-onnxruntime`, pure `pip` neural ONNX engine with zero external system binary requirements).
- **Native Editable Word Tables**:
  - Reconstructs **grid-bordered tables** in scanned images using morphological horizontal/vertical line intersection + boundary line erasure + merged-cell detection + per-cell OCR recovery.
  - Reconstructs **borderless column-aligned tables** from whitespace column clustering.
- **Flowing Paragraphs, Semantic Headings & Native Lists**:
  - Merges wrapped lines into real flowing Word paragraphs (smartly joining soft line-wrap hyphens like `docu-\nment` → `document` while preserving compound hyphens like `self-contained`).
  - Maps title/section hierarchy to native `Heading 1`, `Heading 2`, and `Heading 3` styles.
  - Converts bullet (`•`, `-`, `*`) and numbered items (including multi-line wrapped items) into native `List Bullet` and `List Number` styles.
  - Preserves multi-column reading order (reading left column top-to-bottom before right column) and genuine non-background figures.

---

## Architecture

```text
Input PDF
   │
   ▼
Per-Page Classifier (PyMuPDF)
   ├──► Digital Page ──► Span Styles + Vector TableFinder + Figures ──┐
   │                                                                  ▼
   └──► Scanned / Image Page                                   Unified Layout IR
          │                                                    (PDF Point Space)
          ├─► Preprocess (Border Trim, Deskew, Shadow Norm)           │
          ├─► Morphological Ruled Table Grid + Cell OCR               ├─► Multi-Column XY Order
          ├─► Dual OCR Engine (Tesseract / RapidOCR ONNX)             ├─► Borderless Table Clustering
          └─► Non-Text Embedded Figure Extraction ────────────────────┼─► Headings / Lists / Flowing Paragraphs
                                                                      ▼
                                                            Clean OOXML Writer (python-docx)
                                                                      │
                                                                      ▼
                                                             Editable .docx File
```

---

## Installation

### 1. Python Package

```bash
git clone https://github.com/<your-username>/pdf-to-docx.git
cd pdf-to-docx
pip install -e .
```

*(RapidOCR is installed automatically via `pip` and works immediately on Windows, macOS, and Linux even without external binaries.)*

### 2. Optional: System Tesseract OCR (Recommended for fastest Western/multi-language OCR)

- **Ubuntu / Debian**: `sudo apt-get install -y tesseract-ocr tesseract-ocr-eng`
- **macOS (Homebrew)**: `brew install tesseract`
- **Windows (Winget)**: `winget install UB-Mannheim.TesseractOCR`

---

## Quick Start

### Visual Interface (Streamlit Web App)

Launch the interactive browser UI with side-by-side PDF vs. editable `.docx` preview, batch upload, OCR/table settings, and 1-click `.docx` download:

```bash
streamlit run app.py
# or, after installing with `pip install -e .`:
pdf-to-docx-ui
```

*(Also ready for 1-click deployment on [Streamlit Community Cloud](https://share.streamlit.io/) — `app.py`, `requirements.txt`, and `packages.txt` are preconfigured.)*

### Command-Line Interface (CLI)

```bash
# Convert any PDF (digital, scanned/image-based, or hybrid) to editable .docx
pdf-to-docx report.pdf -o report.docx

# Batch-convert an entire folder of PDFs
pdf-to-docx ./incoming_pdfs/ -o ./converted_docx/

# Force OCR on all pages, specify language, or select specific pages
pdf-to-docx scanned_contract.pdf -o contract.docx --ocr-mode always --lang eng --pages 1-5,8

# Explicitly choose RapidOCR (pure pip ONNX) or Tesseract
pdf-to-docx camera_scan.pdf --ocr-engine rapidocr --dpi 300
```

### Python API

```python
from pdf_to_docx import ConversionConfig, convert_pdf_to_docx

config = ConversionConfig(
    ocr_mode="auto",          # "auto" | "always" | "never"
    ocr_engine="auto",        # "auto" | "tesseract" | "rapidocr"
    dpi=300,                  # High-DPI rendering for crisp scan OCR
    language="eng",           # Tesseract language code(s), e.g. "eng+fra"
    deskew=True,              # Straighten tilted scans automatically
    detect_tables=True,       # Reconstruct bordered & borderless tables
    preserve_figures=True,    # Keep real diagrams; never dump full-page scans as images
)

result = convert_pdf_to_docx("scanned_invoice.pdf", "editable_invoice.docx", config=config)

print(f"Converted {result.total_pages} pages ({result.scanned_pages} via OCR)")
print(f"Extracted {result.tables_extracted} editable tables, {result.paragraphs_created} paragraphs")
```

---

## Running Tests & Generating Sample Files

```bash
# Install dev/test extras and run full pytest suite
pip install -e ".[dev]"
pytest -v

# Generate a 2-page tilted/shadowed image-only PDF and convert it to editable DOCX
python examples/generate_samples.py
```

---

## Pushing to GitHub

If you have the [GitHub CLI (`gh`)](https://cli.github.com/) authenticated locally:

```bash
./scripts/push_to_github.sh pdf-to-docx --public
```

Or using standard `git`:

```bash
git remote add origin https://github.com/<your-username>/pdf-to-docx.git
git branch -M main
git push -u origin main
```

---

## License

MIT License — see [LICENSE](LICENSE).
