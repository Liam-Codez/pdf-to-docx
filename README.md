# pdf-to-docx

Convert **digital**, **scanned**, and **hybrid** PDFs into Word documents you can actually use,
in Python or from the command line.

Two output modes, one engine:

| Mode | What you get | Use it when |
| --- | --- | --- |
| **`exact`** (default) | Every page keeps its size, and every text line, image and table sits at the position it occupies in the PDF. Text stays real, selectable Word text — no page pictures, no shared text boxes. | The document *is* the deliverable: brochures, datasheets, invoices, two-column reports, cover pages with artwork. |
| **`flow`** | One editable text stream: wrapped lines merged into paragraphs, native `Heading 1-3`, native bullets/numbering, real Word tables. | You are going to rewrite the content: reports, articles, contracts. |

If you want "the PDF, but as a Word file", use `exact`. If you want "the text, but editable", use `flow`.

---

## What it does

- **Per-page hybrid detection.** Pages with a text layer are extracted as vectors (real fonts, sizes,
  colours, bold/italic). Pages that are images — or that only carry a stamp over a scan — go through
  render → de-skew → shadow normalisation → OCR.
- **Exact placement.** Each visual line becomes a `w:framePr` frame anchored to the page, with the
  page margins zeroed and one Word section per page, so nothing drifts when the document opens.
  Frame heights are tuned against Word's collision avoidance, and frame widths are capped against
  same-row neighbours, so frames do not overlap or re-flow.
- **Images extracted, not screenshotted.** Digital images are decoded with their soft mask
  (transparency preserved as alpha), cropped to the visible area, and placed at their PDF
  coordinates and size. Full-page scans are *not* dumped as pictures — they are OCR'd into text.
- **Tables stay tables.** Ruled tables come from PyMuPDF's table finder (digital) or from
  morphological line intersection plus per-cell OCR (scanned), including horizontal and vertical
  merged cells. In `exact` mode they are floating tables (`w:tblpPr`) at their PDF position.
- **Running headers and footers become real Word headers/footers.** Text repeated in the same band
  on most pages is lifted out of the body; page numbers are re-emitted as live `PAGE` / `NUMPAGES`
  fields instead of frozen numbers.
- **Multi-column reading order.** A gutter is detected from the text geometry, spans crossing it are
  split, and columns are read left-to-right before moving on — so `flow` mode does not interleave
  two columns into gibberish.
- **Per-page failure isolation.** One broken page produces a warning and a placeholder, never a
  half-written or missing output file. The `.docx` is written atomically.

## Architecture

```text
PDF ──► per-page classifier (PyMuPDF)
          ├─ digital ─► spans + colours + vector tables + figures ─┐
          └─ scanned ─► render (DPI-capped) ─► deskew/shadow ─► OCR │
                              └─► ruled/borderless tables, figures ─┤
                                                                    ▼
                                               layout IR in PDF point space
                                     (reading order, furniture, headings, lists)
                                                                    │
                                                                    ▼
                        OOXML writer: exact frames + floating tables  |  flow paragraphs
                                                                    │
                                                                    ▼
                                              atomic .docx (headers/footers, styles)
```

---

## Installation

```bash
pip install pdf-to-docx-clean            # exact + flow layout, digital PDFs
pip install "pdf-to-docx-clean[ocr]"     # + Tesseract and RapidOCR engines
pip install "pdf-to-docx-clean[ui]"      # + Streamlit web interface
```

From a checkout:

```bash
git clone https://github.com/Liam-Codez/pdf-to-docx.git
cd pdf-to-docx
python -m pip install -e ".[ocr,ui]"
```

**System requirements**

- Python 3.10+
- OpenCV system libraries (Debian/Ubuntu: `sudo apt-get install libgl1`)
- For Tesseract OCR: the `tesseract` binary and language data
  (`sudo apt-get install tesseract-ocr tesseract-ocr-eng`, macOS: `brew install tesseract`).
  RapidOCR is pure `pip` and needs no system binary — it is the better default on Windows.

`ocr_engine="auto"` picks whichever engine is installed; if none is, scanned pages produce a
warning and an empty page rather than a crash.

---

## Command line

```bash
pdf-to-docx report.pdf                       # -> report.docx (exact layout)
pdf-to-docx report.pdf -o out/report.docx    # explicit output
pdf-to-docx report.pdf --layout flow         # reflowable, editable prose
pdf-to-docx scans/ -o out/                   # batch: every PDF in a folder
pdf-to-docx scan.pdf --ocr-engine rapidocr --dpi 400
pdf-to-docx contract.pdf --pages 1-3,7 --password "$PDF_PW"
pdf-to-docx --help
```

| Flag | Default | Meaning |
| --- | --- | --- |
| `-o, --output PATH` | next to the input | Output file, or output directory in batch mode |
| `--layout {exact,flow}` | `exact` | Page-faithful frames vs. reflowable paragraphs |
| `--ocr-mode {auto,always,never}` | `auto` | Per-page detection, force OCR, or text layer only |
| `--ocr-engine {auto,tesseract,rapidocr}` | `auto` | OCR backend |
| `--dpi N` | `300` | Render resolution for OCR (150–600); large pages are down-scaled to a pixel budget |
| `--lang CODE` | `eng` | Tesseract language code |
| `--pages SPEC` | all | `1-3,7`, 1-based; out-of-range pages warn, an empty selection is an error |
| `--font NAME`, `--font-size PT` | `Calibri`, `11` | Base typography for generated text |
| `--min-confidence F` | `0.3` | Drop OCR words below this confidence |
| `--ocr-timeout SECONDS` | `120` | Per-page OCR guard (large scans) |
| `--password PW` | — | Password for encrypted PDFs |
| `--no-deskew`, `--no-shadow-normalization`, `--no-tables`, `--no-figures`, `--no-page-breaks` | — | Disable preprocessing / reconstruction steps |
| `--keep-page-furniture` | off | Keep running headers/footers in the body instead of Word header/footer parts |
| `-q, --quiet` | off | No summary, no progress |
| `-V, --version` | — | Print the version |

**Exit codes:** `0` success, `1` conversion failure (unreadable/encrypted/no matching pages/
partially failed batch), `2` bad usage or invalid options. Batch mode converts every file it can
and reports failures individually.

## Python API

```python
from pdf_to_docx import ConversionConfig, convert_pdf_to_docx

result = convert_pdf_to_docx(
    "report.pdf",
    "report.docx",
    config=ConversionConfig(layout_mode="exact", detect_page_furniture=True),
)

print(result.total_pages, result.digital_pages, result.scanned_pages)
print(result.tables_extracted, result.images_preserved, result.headings_created)
print(result.page_furniture)   # ['header: ACME Confidential', 'footer: Page # of #']
print(result.warnings)         # non-fatal problems, page by page
```

Lower-level pieces are importable too (`pdf_to_docx.layout`, `pdf_to_docx.digital_extractor`,
`pdf_to_docx.ocr`, `pdf_to_docx.table_detector`), which is what the test-suite does.

## Web interface

```bash
streamlit run app.py        # or: pdf-to-docx-ui
```

Upload one or more PDFs, pick the layout mode, adjust cleanup options, and download the
converted `.docx` (or a `.zip` for a batch). Limits: 20 files per run.

---

## Fidelity notes and limitations

- **Text is real text.** `exact` mode does not draw pages as images, so text can be selected,
  searched and edited — but it is placed per visual line, so re-typing a long paragraph inside one
  frame re-wraps only inside that frame. Use `flow` when you want to rewrite prose.
- **Word re-paginates.** Page geometry, margins and float anchors are reproduced, but a `.docx`
  has no fixed page canvas: adding content can push frames to the next page. Never assume output
  pages map 1:1 to input pages after editing.
- **Rotated pages** are normalised to their unrotated geometry, and text is emitted upright.
- **Scans** are reconstructed from OCR: expect per-word confidence issues, hyphenation artefacts,
  and misspelt kerning pairs. Ruled tables reconstruct well; complex nested tables and tables
  without any rules degrade to text lines.
- **Fonts** are mapped by family (`Arial`, `Times New Roman`, `Courier New`, …) with the closest of
  the default Word fonts; the embedded PDF font file is never copied (licensing).
- **Vector graphics** (charts, logos drawn as paths, shaded boxes) are not reconstructed. Large
  non-text regions on digital pages are exported as images when `--no-figures` is not used.
- **Documents with digital rights management**, or pages whose text layer is garbage, rely on
  `--ocr-mode always`.

### Troubleshooting

| Symptom | Fix |
| --- | --- |
| `ImportError: libGL.so.1` | `sudo apt-get install libgl1`, or use `opencv-python-headless` |
| Scanned pages come out empty | Install an OCR engine (`pip install "pdf-to-docx-clean[ocr]"`); check `--ocr-engine` and `--lang` |
| OCR is slow on big scans | Lower `--dpi` (250 is usually enough) or raise `--ocr-timeout` |
| Text overlaps in Word | Re-open in Word (not LibreOffice), and check you are on `exact`; frames rely on Word's float anchoring |
| Columns merged into one paragraph in `flow` | Report it — gutter detection needs ≥2 lines per column; try `exact` |
| Wrong page count after editing | Expected: Word re-paginates; see "Word re-paginates" above |

---

## Development

```bash
python -m pip install -e ".[dev]"
ruff check src tests
mypy
pytest -q                      # OCR tests skip automatically when no engine is installed
```

The tests build their own PDFs with ReportLab (digital, two-column, headers/footers, transparent
logo, rotated page, merged cells, and a rasterised "scan"), so they need no fixtures on disk.
CI runs lint, types and the full suite on Python 3.10–3.13 with Tesseract installed.

See [CONTRIBUTING.md](CONTRIBUTING.md) for layout invariants worth knowing before changing the
writer, and [CHANGELOG.md](CHANGELOG.md) for the release history.

## License

MIT — see [LICENSE](LICENSE).
