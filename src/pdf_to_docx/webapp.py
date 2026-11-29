"""Streamlit visual interface for converting digital and image/scanned PDFs to editable DOCX."""

from __future__ import annotations

import html
import io
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import pymupdf
import streamlit as st
from docx import Document
from docx.table import Table as DocxTable
from docx.text.paragraph import Paragraph as DocxParagraph

from .cli import parse_page_selection
from .config import ConversionConfig, LayoutMode, OCREngineType, OCRMode
from .converter import PDFToDocxConverter
from .digital_extractor import is_page_scanned
from .models import ConversionResult
from .ocr import RapidOCREngine, TesseractOCREngine

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

#: Upper bound on files per batch: converted DOCX bytes are kept in the browser session.
MAX_BATCH_FILES = 20


def _split_option(label: str) -> str:
    """Turn an ``"auto — description"`` selectbox label into the bare option name."""
    return label.split(" — ")[0].strip()


@dataclass
class ConvertedDocumentBundle:
    """Stores a converted file's bytes, source PDF bytes, and conversion metrics in session state."""

    source_filename: str
    output_filename: str
    pdf_bytes: bytes
    docx_bytes: bytes
    result: ConversionResult


def _inject_custom_styles() -> None:
    st.markdown(
        """
        <style>
        .block-container {
            padding-top: 1.6rem;
            padding-bottom: 2.5rem;
            max-width: 1280px;
        }
        .hero-banner {
            background: linear-gradient(135deg, #EFF6FF 0%, #F8FAFC 100%);
            border: 1px solid #DBEAFE;
            border-radius: 14px;
            padding: 1.25rem 1.5rem;
            margin-bottom: 1.25rem;
        }
        .hero-title {
            font-size: 1.65rem;
            font-weight: 700;
            color: #0F172A;
            margin: 0 0 0.35rem 0;
            letter-spacing: -0.02em;
        }
        .hero-sub {
            font-size: 0.96rem;
            color: #475569;
            margin: 0;
            line-height: 1.5;
        }
        .badge-row {
            display: flex;
            flex-wrap: wrap;
            gap: 0.5rem;
            margin-top: 0.75rem;
        }
        .engine-pill {
            display: inline-flex;
            align-items: center;
            gap: 0.35rem;
            font-size: 0.78rem;
            font-weight: 600;
            padding: 0.22rem 0.65rem;
            border-radius: 999px;
            border: 1px solid #CBD5E1;
            background: #FFFFFF;
            color: #1E293B;
        }
        .pill-ok {
            border-color: #BBF7D0;
            background: #F0FDF4;
            color: #166534;
        }
        .pill-warn {
            border-color: #FED7AA;
            background: #FFF7ED;
            color: #9A3412;
        }
        .docx-preview-paper {
            background: #FFFFFF;
            border: 1px solid #E2E8F0;
            border-radius: 10px;
            padding: 1.4rem 1.6rem;
            box-shadow: 0 1px 3px rgba(15, 23, 42, 0.05);
        }
        .docx-h1 {
            font-size: 1.38rem;
            font-weight: 700;
            color: #0F172A;
            margin: 0.7rem 0 0.35rem 0;
        }
        .docx-h2 {
            font-size: 1.15rem;
            font-weight: 700;
            color: #1E293B;
            margin: 0.65rem 0 0.3rem 0;
        }
        .docx-h3 {
            font-size: 1.02rem;
            font-weight: 700;
            color: #1E293B;
            margin: 0.55rem 0 0.25rem 0;
        }
        .docx-p {
            font-size: 0.95rem;
            line-height: 1.6;
            color: #1E293B;
            margin: 0 0 0.55rem 0;
        }
        .docx-li {
            font-size: 0.95rem;
            line-height: 1.55;
            color: #1E293B;
            margin: 0 0 0.3rem 1.1rem;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _render_header() -> None:
    tess_ok = TesseractOCREngine.is_available()
    rapid_ok = RapidOCREngine.is_available()

    tess_badge = (
        '<span class="engine-pill pill-ok">● Tesseract 5 LSTM Ready</span>'
        if tess_ok
        else '<span class="engine-pill pill-warn">○ Tesseract Not Installed</span>'
    )
    rapid_badge = (
        '<span class="engine-pill pill-ok">● RapidOCR (ONNX) Ready</span>'
        if rapid_ok
        else '<span class="engine-pill pill-warn">○ RapidOCR Not Installed</span>'
    )

    st.markdown(
        f"""
        <div class="hero-banner">
            <div class="hero-title">PDF to Clean, Editable Word (.docx)</div>
            <p class="hero-sub">
                Converts both <strong>native digital PDFs</strong> and <strong>image-based / scanned PDFs</strong>
                into genuinely editable Word documents — reconstructing flowing paragraphs, headings, lists,
                and native editable tables instead of flat page pictures.
            </p>
            <div class="badge-row">
                {tess_badge}
                {rapid_badge}
                <span class="engine-pill">Auto Deskew &amp; Shadow Cleanup</span>
                <span class="engine-pill">Native Word Table Reconstruction</span>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_sidebar() -> tuple[ConversionConfig | None, str | None]:
    """Render sidebar conversion controls and return ``(config, validation_error)``."""
    with st.sidebar:
        st.header("Conversion Settings")

        layout_label = st.radio(
            "Output Layout",
            options=[
                "exact — Look exactly like the PDF (recommended)",
                "flow — Reflowable, easiest to edit",
            ],
            index=0,
            help=(
                "'exact' keeps every page at its original size and places each text line, image "
                "and table at its original position. 'flow' merges lines into editable paragraphs "
                "with native Word headings and lists."
            ),
        )
        layout_mode: LayoutMode = "exact" if (layout_label or "").startswith("exact") else "flow"

        ocr_mode_label = st.selectbox(
            "OCR Mode",
            options=[
                "auto — Smart per-page detection (Recommended)",
                "always — Force OCR on every page",
                "never — Digital text layer only",
            ],
            index=0,
            help=(
                "'auto' uses exact vector extraction on digital pages and automatically switches "
                "to high-DPI OCR + layout reconstruction on scanned or image-only pages."
            ),
        )
        ocr_mode: OCRMode = _split_option(ocr_mode_label or "auto")  # type: ignore[assignment]

        ocr_engine_label = st.selectbox(
            "OCR Engine",
            options=[
                "auto — Best available engine",
                "tesseract — Tesseract 5 LSTM",
                "rapidocr — RapidOCR (ONNX Neural)",
            ],
            index=0,
        )
        ocr_engine: OCREngineType = _split_option(ocr_engine_label or "auto")  # type: ignore[assignment]

        dpi = st.slider(
            "Scan Render Resolution (DPI)",
            min_value=150,
            max_value=400,
            value=300,
            step=25,
            help="Higher DPI improves accuracy on small fonts and ruled tables in scanned PDFs.",
        )

        language = st.text_input(
            "OCR Language (Tesseract code)",
            value="eng",
            help="Examples: 'eng', 'fra', 'deu', 'spa', or multi-language 'eng+fra'.",
        ).strip() or "eng"

        pages_str = st.text_input(
            "Page Range (optional)",
            value="",
            placeholder="e.g. 1-3, 5",
            help="Leave blank to convert all pages, or specify 1-based ranges like '1-4, 7'.",
        ).strip()

        st.divider()
        st.subheader("Layout & Cleanup")
        keep_furniture = st.checkbox(
            "Keep running headers/footers as body text",
            value=False,
            help=(
                "Off (recommended): repeated page headers, footers and page numbers are detected and "
                "moved into real Word headers/footers instead of being repeated in the body."
            ),
        )
        deskew = st.checkbox("Auto-deskew tilted scans", value=True)
        normalize_illum = st.checkbox("Normalize scan shadows & lighting", value=True)
        detect_tables = st.checkbox("Reconstruct editable Word tables", value=True)
        preserve_figures = st.checkbox("Preserve embedded figures/diagrams", value=True)
        page_breaks = st.checkbox("Insert page breaks between PDF pages", value=True)

        st.divider()
        st.subheader("Word Typography")
        default_font = st.selectbox(
            "Base Font Family",
            options=["Calibri", "Arial", "Times New Roman", "Georgia", "Verdana", "Consolas"],
            index=0,
        )
        default_font_size = st.slider(
            "Base Body Font Size (pt)",
            min_value=9.0,
            max_value=14.0,
            value=11.0,
            step=0.5,
        )

        password = st.text_input(
            "PDF Password (if encrypted)",
            value="",
            type="password",
        )

    selected_pages: list[int] | None = None
    if pages_str:
        try:
            selected_pages = parse_page_selection(pages_str)
        except ValueError as exc:
            return None, str(exc)

    config = ConversionConfig(
        layout_mode=layout_mode,
        ocr_mode=ocr_mode,
        ocr_engine=ocr_engine,
        dpi=dpi,
        language=language,
        deskew=deskew,
        normalize_illumination=normalize_illum,
        detect_tables=detect_tables,
        preserve_figures=preserve_figures,
        page_breaks=page_breaks,
        default_font=default_font or "Calibri",
        default_font_size_pt=float(default_font_size),
        detect_page_furniture=not keep_furniture,
        pages=selected_pages,
        password=password or None,
    )
    return config, None


def _find_sample_scanned_pdf() -> Path | None:
    """Locate the bundled 2-page sample scanned PDF if present in the repo."""
    candidates = [
        Path(__file__).resolve().parents[2] / "examples" / "sample_scanned_input.pdf",
        Path.cwd() / "examples" / "sample_scanned_input.pdf",
    ]
    for p in candidates:
        if p.exists():
            return p
    return None


def _convert_files_batch(
    named_pdfs: list[tuple[str, bytes]],
    config: ConversionConfig,
) -> tuple[list[ConvertedDocumentBundle], list[tuple[str, str]]]:
    """Convert every uploaded PDF, isolating failures so one bad file cannot abort the batch."""
    converter = PDFToDocxConverter(config=config)
    bundles: list[ConvertedDocumentBundle] = []
    failures: list[tuple[str, str]] = []

    status_text = st.empty()
    progress_bar = st.progress(0.0)

    total_files = len(named_pdfs)
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = Path(tmp_dir)
        for file_idx, (orig_name, pdf_bytes) in enumerate(named_pdfs, start=1):
            safe_stem = Path(orig_name).stem or f"document_{file_idx}"
            in_pdf = tmp_root / f"{file_idx}_{safe_stem}.pdf"
            out_docx = tmp_root / f"{safe_stem}.docx"
            in_pdf.write_bytes(pdf_bytes)

            def on_page_progress(
                done: int,
                total: int,
                page_num: int,
                is_ocr: bool,
                file_idx: int = file_idx,
                orig_name: str = orig_name,
            ) -> None:
                pipeline_label = "OCR + Layout Reconstruction" if is_ocr else "Native Digital Extraction"
                overall_frac = ((file_idx - 1) + (done - 1) / max(1, total)) / max(1, total_files)
                progress_bar.progress(min(0.99, overall_frac))
                status_text.markdown(
                    f"**Converting `{orig_name}`** — Page **{page_num}** ({done}/{total}) "
                    f"via *{pipeline_label}*…"
                )

            try:
                res = converter.convert(in_pdf, out_docx, progress_callback=on_page_progress)
                bundles.append(
                    ConvertedDocumentBundle(
                        source_filename=orig_name,
                        output_filename=f"{safe_stem}.docx",
                        pdf_bytes=pdf_bytes,
                        docx_bytes=out_docx.read_bytes(),
                        result=res,
                    )
                )
            except Exception as exc:  # surfaced to the user instead of killing the batch
                failures.append((orig_name, str(exc)))

    progress_bar.progress(1.0)
    status_text.empty()
    progress_bar.empty()
    return bundles, failures


def _render_pdf_page_preview(pdf_bytes: bytes, page_index: int) -> tuple[bytes, int, bool, int]:
    """Render a single PDF page to PNG for inspection and report digital text count."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        total = len(doc)
        clamped = max(0, min(total - 1, page_index))
        page = doc[clamped]
        scanned = is_page_scanned(page)
        char_count = sum(1 for c in page.get_text("text") if c.isalnum())
        pix = page.get_pixmap(dpi=150, alpha=False)
        png_bytes = pix.tobytes("png")
        return png_bytes, total, scanned, char_count
    finally:
        doc.close()


def _render_docx_live_preview(docx_bytes: bytes) -> None:
    """Render an accurate HTML + DataFrame preview of the generated .docx in exact reading order."""
    doc = Document(io.BytesIO(docx_bytes))
    st.markdown('<div class="docx-preview-paper">', unsafe_allow_html=True)

    ordered_num = 0
    for item in doc.iter_inner_content():
        if isinstance(item, DocxParagraph):
            txt = item.text.strip()
            if not txt:
                continue
            style_name = item.style.name if item.style else "Normal"
            escaped = _format_paragraph_runs_html(item)

            if style_name == "Heading 1":
                ordered_num = 0
                st.markdown(f'<div class="docx-h1">{escaped}</div>', unsafe_allow_html=True)
            elif style_name == "Heading 2":
                ordered_num = 0
                st.markdown(f'<div class="docx-h2">{escaped}</div>', unsafe_allow_html=True)
            elif style_name.startswith("Heading"):
                ordered_num = 0
                st.markdown(f'<div class="docx-h3">{escaped}</div>', unsafe_allow_html=True)
            elif style_name == "List Bullet":
                ordered_num = 0
                st.markdown(f'<div class="docx-li">• {escaped}</div>', unsafe_allow_html=True)
            elif style_name == "List Number":
                ordered_num += 1
                st.markdown(
                    f'<div class="docx-li"><strong>{ordered_num}.</strong> {escaped}</div>',
                    unsafe_allow_html=True,
                )
            else:
                ordered_num = 0
                st.markdown(f'<p class="docx-p">{escaped}</p>', unsafe_allow_html=True)

        elif isinstance(item, DocxTable):
            ordered_num = 0
            rows_data = [[cell.text.strip() for cell in row.cells] for row in item.rows]
            if not rows_data:
                continue
            if len(rows_data) >= 2:
                headers = _dedup_column_names(rows_data[0])
                df = pd.DataFrame(rows_data[1:], columns=headers)
            else:
                df = pd.DataFrame(rows_data)
            st.dataframe(df, width="stretch", hide_index=True)

    st.markdown("</div>", unsafe_allow_html=True)


def _format_paragraph_runs_html(paragraph: DocxParagraph) -> str:
    if not paragraph.runs:
        return html.escape(paragraph.text)
    parts: list[str] = []
    for run in paragraph.runs:
        if not run.text:
            continue
        frag = html.escape(run.text)
        if run.bold:
            frag = f"<strong>{frag}</strong>"
        if run.italic:
            frag = f"<em>{frag}</em>"
        if run.underline:
            frag = f"<u>{frag}</u>"
        parts.append(frag)
    return "".join(parts)


def _dedup_column_names(cols: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out: list[str] = []
    for idx, name in enumerate(cols, start=1):
        base = name if name else f"Col {idx}"
        count = seen.get(base, 0)
        seen[base] = count + 1
        out.append(base if count == 0 else f"{base} ({count + 1})")
    return out


def _build_batch_zip(bundles: list[ConvertedDocumentBundle]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for b in bundles:
            zf.writestr(b.output_filename, b.docx_bytes)
    return buf.getvalue()


def _render_results_section(bundles: list[ConvertedDocumentBundle]) -> None:
    st.divider()

    clear_col, _ = st.columns([1, 4])
    with clear_col:
        if st.button("Clear results", type="secondary", width="stretch"):
            st.session_state["converted_bundles"] = []
            st.session_state["converted_failures"] = []
            st.rerun()

    if len(bundles) > 1:
        top_left, top_right = st.columns([3, 1])
        with top_left:
            selected_idx = st.selectbox(
                "Inspect Converted Document",
                options=list(range(len(bundles))),
                format_func=lambda i: f"{bundles[i].output_filename} ({bundles[i].result.total_pages} pages)",
            )
        with top_right:
            st.write("")
            st.download_button(
                label=f"Download All {len(bundles)} DOCX (.zip)",
                data=_build_batch_zip(bundles),
                file_name="converted_docx_documents.zip",
                mime="application/zip",
                type="primary",
                width="stretch",
                on_click="ignore",
            )
        active = bundles[selected_idx or 0]
    else:
        active = bundles[0]

    res = active.result

    # Metrics bar
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric(
        "Pages Converted",
        f"{res.total_pages}",
        f"{res.digital_pages} digital · {res.scanned_pages} OCR · {res.layout_mode}",
    )
    m2.metric("Headings & Paragraphs", f"{res.headings_created + res.paragraphs_created}")
    m3.metric("Editable Lists", f"{res.lists_created}")
    m4.metric("Editable Tables", f"{res.tables_extracted}")
    conf_display = (
        f"{res.average_ocr_confidence * 100:.1f}%"
        if res.average_ocr_confidence is not None
        else "Digital"
    )
    m5.metric("OCR Confidence", conf_display, res.ocr_engine_used or "Vector")

    if res.warnings:
        with st.expander(f"⚠️ {len(res.warnings)} conversion warning(s)", expanded=False):
            for warning in res.warnings:
                st.warning(warning)

    if res.page_furniture:
        with st.expander("Detected running headers / footers", expanded=False):
            st.caption(
                "These repeating page items were moved out of the document body so they are not "
                "duplicated on every page."
            )
            for item in res.page_furniture:
                st.write(f"- {item}")

    # Side-by-side Source PDF vs Editable DOCX Preview
    col_pdf, col_docx = st.columns([1, 1.15], gap="large")

    with col_pdf:
        st.subheader("Source PDF Page")
        _, total_pdf_pages, _, _ = _render_pdf_page_preview(active.pdf_bytes, 0)
        if total_pdf_pages > 1:
            page_num = st.number_input(
                "Preview PDF Page",
                min_value=1,
                max_value=total_pdf_pages,
                value=1,
                step=1,
                key=f"page_sel_{active.source_filename}",
            )
        else:
            page_num = 1

        png_bytes, _, is_scan_page, digital_chars = _render_pdf_page_preview(
            active.pdf_bytes, int(page_num) - 1
        )
        if is_scan_page:
            st.caption(
                f"Page {page_num} of {total_pdf_pages} — **Image / Scanned Page** "
                f"({digital_chars} selectable PDF chars → processed via OCR + Layout)"
            )
        else:
            st.caption(
                f"Page {page_num} of {total_pdf_pages} — **Native Digital Page** "
                f"({digital_chars} selectable chars → vector span & table extraction)"
            )
        st.image(png_bytes, width="stretch")

    with col_docx:
        hdr_left, hdr_right = st.columns([1.2, 1])
        with hdr_left:
            st.subheader("Editable Word Output")
        with hdr_right:
            st.download_button(
                label=f"Download {active.output_filename}",
                data=active.docx_bytes,
                file_name=active.output_filename,
                mime=DOCX_MIME,
                type="primary",
                width="stretch",
                on_click="ignore",
                key=f"dl_{active.output_filename}",
            )
        st.caption(
            "Live preview of the reconstructed `.docx` structure (native Word headings, "
            "merged flowing paragraphs, lists, and editable tables):"
        )
        _render_docx_live_preview(active.docx_bytes)


def run_app() -> None:
    st.set_page_config(
        page_title="PDF to Editable DOCX Converter",
        page_icon="📄",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    _inject_custom_styles()
    _render_header()

    config, err = _render_sidebar()
    if err:
        st.error(f"Invalid sidebar configuration: {err}")
        return
    assert config is not None

    if "converted_bundles" not in st.session_state:
        st.session_state["converted_bundles"] = []

    uploaded_files = st.file_uploader(
        "Upload PDF file(s) — supports native digital, scanned, or photographed image PDFs",
        type=["pdf"],
        accept_multiple_files=True,
    )

    sample_path = _find_sample_scanned_pdf()
    btn_col1, btn_col2, _ = st.columns([1.2, 1.4, 2.4])

    with btn_col1:
        convert_clicked = st.button(
            "Convert to Editable DOCX",
            type="primary",
            disabled=not uploaded_files,
            width="stretch",
        )

    with btn_col2:
        try_sample_clicked = (
            st.button(
                "Try Sample Scanned Image PDF",
                type="secondary",
                width="stretch",
                help="Loads a 2-page tilted, shadowed PDF made purely from images (zero text layer) and converts it.",
            )
            if sample_path is not None
            else False
        )

    if convert_clicked and uploaded_files:
        payloads = [(uf.name, uf.getvalue()) for uf in uploaded_files]
        if len(payloads) > MAX_BATCH_FILES:
            st.error(
                f"Please convert at most {MAX_BATCH_FILES} files per run "
                f"(received {len(payloads)}); the browser preview keeps every result in memory."
            )
        else:
            try:
                bundles, failures = _convert_files_batch(payloads, config)
                st.session_state["converted_bundles"] = bundles
                st.session_state["converted_failures"] = failures
            except Exception as exc:
                st.error(f"Conversion failed: {exc}")
            else:
                if failures:
                    for name, message in failures:
                        st.error(f"**{name}** could not be converted: {message}")
                if bundles:
                    st.success(
                        f"Successfully converted {len(bundles)} file(s) into Word (.docx) "
                        f"using **{config.layout_mode}** layout!"
                    )

    elif try_sample_clicked and sample_path is not None:
        try:
            bundles, failures = _convert_files_batch([(sample_path.name, sample_path.read_bytes())], config)
            st.session_state["converted_bundles"] = bundles
            st.session_state["converted_failures"] = failures
            if bundles:
                st.success(
                    "Converted the 2-page tilted/shadowed image-only sample PDF into a Word document!"
                )
        except Exception as exc:
            st.error(f"Sample conversion failed: {exc}")

    stored_bundles: list[ConvertedDocumentBundle] = st.session_state.get("converted_bundles", [])
    if stored_bundles:
        _render_results_section(stored_bundles)


if __name__ == "__main__":
    run_app()
