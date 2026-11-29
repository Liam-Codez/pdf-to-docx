"""Shared fixtures generating realistic digital, image-scanned, and hybrid test PDFs."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pymupdf
import pytest
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from pdf_to_docx.ocr import RapidOCREngine, TesseractOCREngine

requires_tesseract = pytest.mark.skipif(
    not TesseractOCREngine.is_available(),
    reason="system Tesseract binary is not installed",
)
requires_rapidocr = pytest.mark.skipif(
    not RapidOCREngine.is_available(),
    reason="rapidocr-onnxruntime is not installed",
)


def build_rich_digital_pdf(pdf_path: Path) -> Path:
    """Create a rich native digital PDF with headings, wrapped prose, hyphenation, bullets, and a table."""
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "DocTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=20,
        leading=24,
        spaceAfter=12,
    )
    h2_style = ParagraphStyle(
        "SecHeading",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=14,
        leading=18,
        spaceBefore=10,
        spaceAfter=6,
    )
    body_style = ParagraphStyle(
        "BodyClean",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=11,
        leading=15,
        spaceAfter=8,
    )
    bullet_style = ParagraphStyle(
        "BulletClean",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=11,
        leading=15,
        leftIndent=14,
        spaceAfter=4,
    )

    doc = SimpleDocTemplate(
        str(pdf_path),
        pagesize=letter,
        leftMargin=54,
        rightMargin=54,
        topMargin=54,
        bottomMargin=54,
    )

    story = [
        Paragraph("Quarterly Operations Review", title_style),
        Paragraph(
            "This executive summary evaluates regional infrastructure performance across "
            "all active engineering divisions. Continuous reliability improvements delivered "
            "measurable gains in customer satisfaction and operational efficiency throughout "
            "the current reporting period.",
            body_style,
        ),
        Paragraph("Key Highlights", h2_style),
        Paragraph("• Automated deployment pipelines reduced release overhead by forty percent", bullet_style),
        Paragraph("• Regional latency dropped below eighteen milliseconds across core clusters", bullet_style),
        Paragraph("• Zero critical security incidents occurred during the quarterly audit", bullet_style),
        Spacer(1, 8),
        Paragraph("Financial Summary", h2_style),
    ]

    table_data = [
        ["Department", "Q3 Budget", "Q4 Actual", "Status"],
        ["Cloud Platform", "$120,000", "$114,500", "On Track"],
        ["Data Analytics", "$85,000", "$82,300", "Completed"],
        ["Security Ops", "$64,000", "$63,900", "Verified"],
    ]
    tbl = Table(table_data, colWidths=[150, 110, 110, 110])
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E2E8F0")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 0), (-1, -1), 10.5),
                ("GRID", (0, 0), (-1, -1), 1.0, colors.black),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    story.append(tbl)
    doc.build(story)
    return pdf_path


def build_two_column_pdf(pdf_path: Path) -> Path:
    """Two-column digital PDF (the classic case PyMuPDF reports as one fused line)."""
    styles = getSampleStyleSheet()
    body = ParagraphStyle("TwoCol", parent=styles["Normal"], fontName="Helvetica", fontSize=10, leading=13)
    left = "<br/>".join(
        [f"Left column line {i} has enough words to fill a visual line here." for i in range(12)]
    )
    right = "<br/>".join(
        [f"Right column line {i} has enough words to fill a visual line here." for i in range(12)]
    )
    tbl = Table([[Paragraph(left, body), Paragraph(right, body)]], colWidths=[250, 250])
    tbl.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    doc = SimpleDocTemplate(
        str(pdf_path), pagesize=letter, leftMargin=56, rightMargin=56, topMargin=56, bottomMargin=56
    )
    doc.build([Paragraph("Two Column Report Title", styles["Heading1"]), tbl])
    return pdf_path


def build_header_footer_pdf(pdf_path: Path, pages: int = 3) -> Path:
    """Digital PDF with a running header, a running footer and page numbers."""
    doc = pymupdf.open()
    try:
        for i in range(pages):
            page = doc.new_page(width=612, height=792)
            page.insert_text((72, 40), "ACME Corp Confidential - Internal Use Only", fontsize=9)
            page.insert_text(
                (72, 200),
                f"Body paragraph number {i + 1} with unique content for the page. " * 3,
                fontsize=11,
            )
            page.insert_text((520, 760), f"Page {i + 1} of {pages}", fontsize=9)
        doc.save(str(pdf_path))
    finally:
        doc.close()
    return pdf_path


def build_logo_pdf(pdf_path: Path) -> Path:
    """Digital PDF with a transparent PNG logo (soft mask) and a caption."""
    img = np.zeros((200, 200, 4), dtype=np.uint8)
    cv2.circle(img, (100, 100), 70, (0, 0, 255, 255), -1)
    ok, png = cv2.imencode(".png", img)
    assert ok
    doc = pymupdf.open()
    try:
        page = doc.new_page(width=400, height=400)
        page.insert_image(pymupdf.Rect(100, 100, 300, 300), stream=png.tobytes())
        page.insert_text((100, 350), "Caption under the logo", fontsize=12)
        doc.save(str(pdf_path))
    finally:
        doc.close()
    return pdf_path


def build_rotated_pdf(pdf_path: Path) -> Path:
    """Page with /Rotate 90: text coordinates live in the unrotated page space."""
    doc = pymupdf.open()
    try:
        page = doc.new_page(width=612, height=792)
        for i in range(6):
            page.insert_text((72, 120 + i * 30), f"Rotated page body line {i} that is fairly long", fontsize=12)
        page.set_rotation(90)
        doc.save(str(pdf_path))
    finally:
        doc.close()
    return pdf_path


def build_merged_table_pdf(pdf_path: Path) -> Path:
    """PDF whose table has a vertically merged cell (no rule between two rows)."""
    tbl = Table(
        [["Name", "Role"], ["Alice", "Lead"], ["Bob", "Dev"]],
        colWidths=[150, 150],
        rowHeights=[24, 24, 24],
    )
    tbl.setStyle(TableStyle([("SPAN", (0, 0), (0, 1)), ("GRID", (0, 0), (-1, -1), 1, colors.black)]))
    SimpleDocTemplate(str(pdf_path), pagesize=letter).build([tbl])
    return pdf_path


def rasterize_pdf_to_scanned_pdf(
    source_digital_pdf: Path,
    scanned_pdf_path: Path,
    dpi: int = 260,
    skew_deg: float = 2.2,
    add_shadow_and_border: bool = True,
) -> Path:
    """Convert a digital PDF into a pure image-only PDF (zero text layer) simulating a real scanner."""
    src_doc = pymupdf.open(str(source_digital_pdf))
    out_doc = pymupdf.open()

    try:
        for page in src_doc:
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            img = (
                np.frombuffer(pix.samples, dtype=np.uint8)
                .reshape(pix.height, pix.width, 3)
                .copy()
            )
            h, w = img.shape[:2]

            if add_shadow_and_border:
                # Apply subtle illumination gradient simulating uneven flatbed/camera lighting
                x_grad = np.linspace(0.86, 1.0, w, dtype=np.float32)[None, :, None]
                y_grad = np.linspace(0.92, 1.0, h, dtype=np.float32)[:, None, None]
                shaded = np.clip(img.astype(np.float32) * x_grad * y_grad, 0, 255).astype(np.uint8)
                img = shaded

            if abs(skew_deg) > 0.05:
                # Apply clockwise tilt (-skew_deg in getRotationMatrix2D rotates clockwise!)
                mat = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), -skew_deg, 1.0)
                img = cv2.warpAffine(
                    img,
                    mat,
                    (w, h),
                    flags=cv2.INTER_CUBIC,
                    borderMode=cv2.BORDER_CONSTANT,
                    borderValue=(245, 245, 245),
                )

            if add_shadow_and_border:
                # Add thin dark scanner lid bar on left edge
                img[:, :4] = 25

            ok, png_buf = cv2.imencode(".png", cv2.cvtColor(img, cv2.COLOR_RGB2BGR))
            assert ok

            new_page = out_doc.new_page(width=page.rect.width, height=page.rect.height)
            new_page.insert_image(new_page.rect, stream=png_buf.tobytes())

        out_doc.save(str(scanned_pdf_path))
    finally:
        src_doc.close()
        out_doc.close()

    return scanned_pdf_path


@pytest.fixture(scope="session")
def sample_digital_pdf(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("pdfs")
    return build_rich_digital_pdf(base / "digital_report.pdf")


@pytest.fixture(scope="session")
def sample_scanned_pdf(
    tmp_path_factory: pytest.TempPathFactory,
    sample_digital_pdf: Path,
) -> Path:
    base = tmp_path_factory.mktemp("scanned_pdfs")
    return rasterize_pdf_to_scanned_pdf(
        sample_digital_pdf,
        base / "scanned_report.pdf",
        dpi=260,
        skew_deg=2.2,
        add_shadow_and_border=True,
    )


@pytest.fixture(scope="session")
def sample_hybrid_pdf(
    tmp_path_factory: pytest.TempPathFactory,
    sample_digital_pdf: Path,
    sample_scanned_pdf: Path,
) -> Path:
    base = tmp_path_factory.mktemp("hybrid_pdfs")
    out_path = base / "hybrid_report.pdf"
    d1 = pymupdf.open(str(sample_digital_pdf))
    d2 = pymupdf.open(str(sample_scanned_pdf))
    merged = pymupdf.open()
    try:
        merged.insert_pdf(d1)
        merged.insert_pdf(d2)
        merged.save(str(out_path))
    finally:
        d1.close()
        d2.close()
        merged.close()
    return out_path


@pytest.fixture(scope="session")
def two_column_pdf(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("two_column")
    return build_two_column_pdf(base / "two_column.pdf")


@pytest.fixture(scope="session")
def header_footer_pdf(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("furniture")
    return build_header_footer_pdf(base / "header_footer.pdf")


@pytest.fixture(scope="session")
def transparent_logo_pdf(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("logo")
    return build_logo_pdf(base / "logo.pdf")


@pytest.fixture(scope="session")
def rotated_pdf(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("rotated")
    return build_rotated_pdf(base / "rotated.pdf")


@pytest.fixture(scope="session")
def merged_table_pdf(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("merged")
    return build_merged_table_pdf(base / "merged_table.pdf")
