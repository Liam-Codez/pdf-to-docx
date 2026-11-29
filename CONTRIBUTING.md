# Contributing

Thanks for helping improve `pdf-to-docx`. This file records the invariants that are easy to break
and expensive to debug, plus the workflow expected of a change.

## Setup

```bash
python -m pip install -e ".[dev]"
sudo apt-get install libgl1 tesseract-ocr tesseract-ocr-eng   # Debian/Ubuntu
ruff check src tests && mypy && pytest -q
```

Tests build their own PDFs with ReportLab, so no fixtures need to be committed. OCR tests are
marked `ocr` and skip when no engine is installed — CI installs Tesseract so they always run there.

## Layout invariants (read before touching the writer)

1. **Coordinate space.** Everything in the layout IR is in *unrotated* PDF points. `page.rect` is
   the rotated rectangle, while `page.get_text()`, `page.get_image_info()` and `page.find_tables()`
   already return unrotated coordinates. Use `_unrotated_page_size(page)`; never multiply by
   `page.rotation_matrix` (it double-rotates).
2. **`BBox.intersection_area` returns a float.** Do not wrap it in `len()`.
3. **One section per page, zero margins, page-anchored frames** in `exact` mode. That is what makes
   the page map onto the PDF canvas; changing the section model changes every coordinate.
4. **Frames must not overlap.** Word's collision avoidance pushes overlapping frames down the page,
   which silently breaks fidelity. Frame height is capped near the line height
   (`max(font_size * 1.10, bbox.height * 0.82, 6.0)`), and frame widths are capped against same-row
   neighbours (`_row_width_caps`) because wide frames collide with the next column.
5. **Images first, then tables, then text.** Anchoring order determines z-order inside a page.
6. **Paragraph merging needs per-column right edges.** A single run-wide right edge fuses parallel
   columns. `_column_right()` buckets lines by `x0` and takes the 80th percentile of `x1` per bucket.
7. **Line dicts are not columns.** PyMuPDF fuses co-linear text from parallel columns into one line
   dict; the gutter split (`_split_lines_at_gutter`) plus the `separated_by_gutter` guard in the
   merge step is what keeps them apart. Do not merge across a detected gutter.

## Testing expectations

- New behaviour needs a test that fails without it. Geometry assertions should compare against the
  IR (`extract_digital_page`) rather than magic numbers, so fixture tweaks do not break the suite.
- Assert on the OOXML when Word-rendering is not available: `w:framePr`, `w:tblpPr`, `w:sectPr`,
  `word/header*.xml`, `w:vMerge`, `w:fldSimple`. See `tests/test_exact_layout.py`.
- Keep the suite fast: it currently runs in well under a minute without OCR and about a minute with
  it. Prefer one small fixture over a large PDF.

## Style

- `ruff` (lint) and `mypy` run in CI and must be clean.
- Type hints are required on public functions; `from __future__ import annotations` everywhere.
- Summarise behaviour in docstrings, not history. `CHANGELOG.md` is the place for history.
- Warnings belong in `ConversionResult.warnings`; exceptions are for "the user must fix the input".

## Pull requests

1. Branch from `main`, keep commits focused, describe the before/after behaviour.
2. Add the changelog entry under `## [Unreleased]`.
3. Make sure `ruff check src tests`, `mypy` and `pytest -q` pass locally before pushing.
