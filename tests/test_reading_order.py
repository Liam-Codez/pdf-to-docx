"""Tests for digital multi-column reading order, rotated pages and scanned-page classification."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from docx import Document

from pdf_to_docx import ConversionConfig, convert_pdf_to_docx
from pdf_to_docx.digital_extractor import extract_digital_page, is_page_scanned
from pdf_to_docx.layout import order_lines_reading_order
from pdf_to_docx.models import BBox, TextLine, TextSpan


def _line(text: str, x0: float, y0: float, x1: float) -> TextLine:
    span = TextSpan(text=text, bbox=BBox(x0, y0, x1, y0 + 12.0), font_size=10.0)
    return TextLine(spans=[span], bbox=span.bbox)


def test_two_column_digital_reading_order_keeps_columns_apart(
    two_column_pdf: Path,
) -> None:
    doc = pymupdf.open(str(two_column_pdf))
    try:
        ir = extract_digital_page(doc, doc[0], 1, ConversionConfig())
    finally:
        doc.close()

    texts = [line.text for line in ir.text_lines]
    assert texts[0].startswith("Two Column Report Title")
    left_indexes = [i for i, t in enumerate(texts) if t.startswith("Left column")]
    right_indexes = [i for i, t in enumerate(texts) if t.startswith("Right column")]
    assert left_indexes and right_indexes
    assert max(left_indexes) < min(right_indexes), "left column must be read before the right column"
    # No line may contain text from both columns
    assert not any("Right column" in t and "Left column" in t for t in texts)


def test_two_column_flow_output_is_column_major(two_column_pdf: Path, tmp_path: Path) -> None:
    out_docx = tmp_path / "two_col_flow.docx"
    convert_pdf_to_docx(two_column_pdf, out_docx, config=ConversionConfig(layout_mode="flow"))

    paragraphs = [p.text.strip() for p in Document(str(out_docx)).paragraphs if p.text.strip()]
    left_indexes = [i for i, t in enumerate(paragraphs) if t.startswith("Left column")]
    right_indexes = [i for i, t in enumerate(paragraphs) if t.startswith("Right column")]
    assert max(left_indexes) < min(right_indexes)

    # Wrapped lines of each item are joined into one flowing paragraph
    assert any(t.startswith("Left column line 0") and t.endswith("line here.") for t in paragraphs)


def test_order_lines_reading_order_leaves_single_column_documents_alone() -> None:
    lines = [_line(f"Body line {i}", 56.0, 100.0 + i * 20.0, 556.0) for i in range(8)]
    ordered = order_lines_reading_order(list(reversed(lines)), page_width_pt=612.0)
    assert [ln.text for ln in ordered] == [ln.text for ln in lines]


def test_rotated_pages_are_normalized_to_the_unrotated_geometry(
    rotated_pdf: Path,
    tmp_path: Path,
) -> None:
    source = pymupdf.open(str(rotated_pdf))
    try:
        assert source[0].rotation == 90
        ir = extract_digital_page(source, source[0], 1, ConversionConfig())
    finally:
        source.close()

    assert (ir.width_pt, ir.height_pt) == (612.0, 792.0)
    assert len(ir.text_lines) == 6
    assert ir.text_lines[0].text.startswith("Rotated page body line 0")

    out_docx = tmp_path / "rotated.docx"
    convert_pdf_to_docx(rotated_pdf, out_docx, config=ConversionConfig(layout_mode="flow"))
    body = "\n".join(p.text for p in Document(str(out_docx)).paragraphs)
    for i in range(6):
        assert f"Rotated page body line {i}" in body


def test_digital_design_page_with_large_image_is_not_treated_as_scanned(
    tmp_path: Path,
) -> None:
    import cv2
    import numpy as np

    colored = np.full((716, 612, 3), 210, dtype=np.uint8)
    ok, png = cv2.imencode(".png", cv2.cvtColor(colored, cv2.COLOR_RGB2BGR))
    assert ok

    doc = pymupdf.open()
    try:
        page = doc.new_page(width=612, height=792)
        page.insert_image(pymupdf.Rect(0, 76, 612, 792), stream=png.tobytes())
        page.insert_text((72, 50), "Annual Report 2026", fontsize=24)
        assert not is_page_scanned(page), "a digital cover page must keep its text layer"
    finally:
        doc.close()


def test_scan_with_only_a_digital_stamp_is_treated_as_scanned(tmp_path: Path) -> None:
    import cv2
    import numpy as np

    # White page with one small digital stamp and one huge raster image: a scan.
    img = np.full((1000, 800, 3), 245, dtype=np.uint8)
    ok, png = cv2.imencode(".png", cv2.cvtColor(img, cv2.COLOR_RGB2BGR))
    assert ok
    doc = pymupdf.open()
    try:
        page = doc.new_page(width=612, height=792)
        page.insert_image(page.rect, stream=png.tobytes())
        page.insert_text((60, 770), "Job 12345", fontsize=7)
        assert is_page_scanned(page)
    finally:
        doc.close()


@pytest.mark.parametrize("mode", ["exact", "flow"])
def test_merged_table_cells_are_reproduced(mode: str, merged_table_pdf: Path, tmp_path: Path) -> None:
    out_docx = tmp_path / f"merged_{mode}.docx"
    result = convert_pdf_to_docx(
        merged_table_pdf, out_docx, config=ConversionConfig(layout_mode=mode)
    )
    assert result.tables_extracted == 1

    doc = Document(str(out_docx))
    table = doc.tables[0]
    assert len(table.rows) == 3
    # The vertically merged cell repeats across the merged rows, which is how Word exposes it.
    assert table.cell(0, 0).text.strip() == table.cell(1, 0).text.strip() == "Name"
