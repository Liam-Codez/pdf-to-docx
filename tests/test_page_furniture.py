"""Tests for running header/footer and page-number handling."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from docx import Document

from pdf_to_docx import ConversionConfig, convert_pdf_to_docx
from pdf_to_docx.layout import (
    RunningFurniture,
    detect_running_furniture,
    normalize_furniture_text,
    strip_running_furniture,
)
from pdf_to_docx.models import BBox, PageIR, TextLine, TextSpan


def _line(text: str, x0: float, y0: float, width: float = 200.0) -> TextLine:
    span = TextSpan(text=text, bbox=BBox(x0, y0, x0 + width, y0 + 12.0), font_size=10.0)
    return TextLine(spans=[span], bbox=span.bbox)


def test_running_furniture_is_detected_across_pages() -> None:
    pages = []
    for page_number in range(1, 4):
        pages.append(
            PageIR(
                page_number=page_number,
                width_pt=612.0,
                height_pt=792.0,
                text_lines=[
                    _line("ACME Corp Confidential", 72.0, 30.0),  # header
                    _line(f"Body content unique to page {page_number}", 72.0, 300.0),
                    _line(f"Page {page_number} of 3", 500.0, 760.0, width=80.0),  # footer
                ],
            )
        )

    furniture = detect_running_furniture(pages)
    bands = {(f.band, f.is_page_number) for f in furniture}
    assert ("header", False) in bands
    assert ("footer", True) in bands

    removed = strip_running_furniture(pages[0], furniture)
    assert removed == 2
    assert [ln.text for ln in pages[0].text_lines] == ["Body content unique to page 1"]


def test_single_page_documents_keep_all_text() -> None:
    page = PageIR(
        page_number=1,
        width_pt=612.0,
        height_pt=792.0,
        text_lines=[_line("Page 1 of 1", 500.0, 760.0, width=60.0)],
    )
    assert detect_running_furniture([page]) == []
    assert strip_running_furniture(page, []) == 0
    assert len(page.text_lines) == 1


def test_normalize_furniture_text_masks_page_numbers() -> None:
    assert normalize_furniture_text("Page 12 of 40") == normalize_furniture_text("Page 3 of 9")
    assert normalize_furniture_text("  ACME  CORP  ") == "acme corp"


def test_body_text_is_not_treated_as_furniture() -> None:
    pages = [
        PageIR(page_number=1, width_pt=612, height_pt=792, text_lines=[_line("Alpha body line", 72, 300)]),
        PageIR(page_number=2, width_pt=612, height_pt=792, text_lines=[_line("Beta body line", 72, 320)]),
    ]
    assert detect_running_furniture(pages) == []


def test_headers_and_footers_removed_from_body_and_written_to_word_parts(
    header_footer_pdf: Path,
    tmp_path: Path,
) -> None:
    out_docx = tmp_path / "headers.docx"
    result = convert_pdf_to_docx(
        header_footer_pdf, out_docx, config=ConversionConfig(layout_mode="flow")
    )

    assert result.total_pages == 3
    assert any("header" in item for item in result.page_furniture)
    assert any("footer" in item for item in result.page_furniture)

    doc = Document(str(out_docx))
    body_text = "\n".join(p.text for p in doc.paragraphs)
    assert "ACME Corp Confidential" not in body_text, "running header must not be repeated in the body"
    assert "Page 1 of 3" not in body_text
    assert all(f"Body paragraph number {i}" in body_text for i in (1, 2, 3))

    with zipfile.ZipFile(out_docx) as zf:
        names = zf.namelist()
        assert any(name.startswith("word/header") for name in names)
        assert any(name.startswith("word/footer") for name in names)
        footer_xml = "".join(zf.read(n).decode() for n in names if n.startswith("word/footer"))
        header_xml = "".join(zf.read(n).decode() for n in names if n.startswith("word/header"))
    assert "ACME Corp Confidential" in header_xml
    assert "PAGE" in footer_xml and "NUMPAGES" in footer_xml


def test_keep_page_furniture_option_preserves_body_text(
    header_footer_pdf: Path,
    tmp_path: Path,
) -> None:
    out_docx = tmp_path / "keep_furniture.docx"
    result = convert_pdf_to_docx(
        header_footer_pdf,
        out_docx,
        config=ConversionConfig(layout_mode="flow", detect_page_furniture=False),
    )
    assert result.page_furniture == []
    body_text = "\n".join(p.text for p in Document(str(out_docx)).paragraphs)
    assert "ACME Corp Confidential" in body_text


@pytest.mark.parametrize("mode", ["flow", "exact"])
def test_furniture_removal_works_in_both_layouts(
    mode: str, header_footer_pdf: Path, tmp_path: Path
) -> None:
    out_docx = tmp_path / f"furniture_{mode}.docx"
    convert_pdf_to_docx(header_footer_pdf, out_docx, config=ConversionConfig(layout_mode=mode))
    doc = Document(str(out_docx))
    body_text = "\n".join(p.text for p in doc.paragraphs)
    assert "Page 1 of 3" not in body_text


def test_furniture_objects_are_serialisable() -> None:
    item = RunningFurniture(band="footer", key="page # of #", text="Page 1 of 3", is_page_number=True)
    assert item.band == "footer" and item.is_page_number
