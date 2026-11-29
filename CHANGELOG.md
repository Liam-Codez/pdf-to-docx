# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses semantic versioning.

## [1.1.0] — 2026-11-29

### Added

- **`layout_mode="exact"` (new default)** — page-faithful output: one Word section per page, zero
  margins, one `w:framePr` per visual line anchored to the page, floating tables (`w:tblpPr`) and
  images placed at their PDF coordinates. `flow` keeps the previous reflowable output and is
  reachable with `--layout flow`.
- **Running furniture becomes real Word headers/footers** — text repeated in the same band across
  pages is removed from the body and emitted into `word/header*.xml` / `word/footer*.xml`, with page
  numbers rewritten as live `PAGE`/`NUMPAGES` fields. Opt out with `--keep-page-furniture`.
- **Two-column reading order** — gutter detection splits spans that cross the gutter and orders
  columns left-before-right, in both layout modes.
- **Rotated pages** (`/Rotate 90/180/270`) are normalised to their unrotated geometry before
  extraction, so text and images keep their true coordinates.
- **Vertical merged cells** are detected from rule geometry and emitted with `vMerge`/`gridSpan`.
- `ConversionConfig` validation (`__post_init__`), `effective_dpi()` render budget, per-page OCR
  timeout, `--ocr-timeout`, `--min-confidence`, `--pages`, `--password`, `--font`, `--font-size`.
- CLI: `--version`, `--quiet`, rich progress/summary, directory batch mode with per-file isolation,
  documented exit codes (`0`/`1`/`2`).
- Web UI: layout-mode selector, keep-furniture toggle, clear-results button, batch of up to 20
  files with per-file failure reporting, and warnings/furniture expanders.
- Tests: self-contained PDF fixtures (ReportLab), exact-layout assertions, image transparency,
  reading order, furniture, CLI, units, and a headless Streamlit (`AppTest`) smoke test.
- CI (lint, types, tests on 3.10–3.13, wheel build), `py.typed`, `CHANGELOG`, `CONTRIBUTING`.

### Changed

- Defaults moved to the fidelity-preserving pipeline: `layout_mode="exact"`,
  `detect_page_furniture=True`. Use `--layout flow` for prose-oriented output.
- Public API is now `conversion_config`-driven everywhere; `pandas` and `Pillow` are no longer
  dependencies of the library (pandas is only required for the optional UI).
- `requirements.txt` installs the project (`-e .[ui,ocr]`), so `pyproject.toml` is the single source
  of dependency truth.
- `scripts/push_to_github.sh` creates a **private** repository unless `--public` is passed.

### Fixed

- Frame overlaps in exact mode: frame heights are capped relative to line height and frame widths
  are capped against same-row neighbours, so Word no longer re-flows frames on top of each other.
- `PAGE`/`NUMPAGES` fields are inserted directly into the paragraph (previously a stray empty run
  was left behind).
- Paragraph merging in two-column `flow` output used a single run-wide right edge, fusing columns;
  the right edge is now derived per column (`x0` buckets).
- `strip_running_furniture` counted lines with `len()` on a float area and never removed anything.
- Transparent images lost their alpha channel; the soft mask is now applied.
- Full-page scans were embedded as giant pictures instead of being OCR'd.
- Digital cover pages with a large background image were misclassified as scanned and destroyed
  their text layer.
- Out-of-range `--pages` selections produced an empty-but-successful document; they now fail loudly
  (and partially valid selections warn).
- Batches aborted on the first broken PDF; failures are now isolated per file.
- Unrotated page size was taken from the rotated `page.rect`, breaking coordinates on rotated pages.
- Table extraction left ~2 pt phantom columns from thick borders in the grid.

### Removed

- `docx_writer`'s dependence on LibreOffice/Word round-trips (never implemented; misleading).
- Unused imports and dead branches flagged by `ruff`/`mypy`.

## [1.0.0] — 2026-08-01

- Initial public release: hybrid digital/scanned extraction, dual OCR engines, ruled and borderless
  table reconstruction, heading/list inference, Streamlit UI, CLI.
