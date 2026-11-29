"""End-to-end tests for image-based / scanned PDFs (zero text layer, skewed, shadowed)."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from docx import Document

from conftest import requires_rapidocr, requires_tesseract
from pdf_to_docx import ConversionConfig, convert_pdf_to_docx

ENGINE_MARKS = {"tesseract": requires_tesseract, "rapidocr": requires_rapidocr}


@pytest.mark.ocr
@pytest.mark.parametrize(
    "engine",
    [
        pytest.param("tesseract", marks=requires_tesseract),
        pytest.param("rapidocr", marks=requires_rapidocr),
    ],
)
def test_image_based_scanned_pdf_converts_to_editable_docx(
    sample_scanned_pdf: Path,
    tmp_path: Path,
    engine: str,
) -> None:
    # Sanity-check that the input PDF genuinely has ZERO selectable text (pure image PDF!)
    src = pymupdf.open(str(sample_scanned_pdf))
    assert src[0].get_text("text").strip() == ""
    src.close()

    out_docx = tmp_path / f"scanned_{engine}.docx"
    result = convert_pdf_to_docx(
        sample_scanned_pdf,
        out_docx,
        config=ConversionConfig(
            ocr_mode="auto",
            ocr_engine=engine,  # type: ignore[arg-type]
            layout_mode="flow",
            dpi=300,
            deskew=True,
            detect_tables=True,
        ),
    )

    assert out_docx.exists()
    assert result.total_pages == 1
    assert result.scanned_pages == 1
    assert result.digital_pages == 0
    assert result.ocr_engine_used == engine
    assert result.average_ocr_confidence is not None and result.average_ocr_confidence > 0.65

    # Crucial check: full-page scan was NOT dumped as an uneditable full-page image!
    assert result.images_preserved == 0

    doc = Document(str(out_docx))
    assert len(doc.inline_shapes) == 0

    all_para_text = "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    assert "Quarterly Operations Review" in all_para_text
    assert "Key Highlights" in all_para_text

    # Verify wrapped lines of the executive summary paragraph were merged into one editable paragraph
    summary_paras = [
        p.text.strip()
        for p in doc.paragraphs
        if "executive summary" in p.text.lower()
    ]
    assert len(summary_paras) == 1
    assert "reporting period" in summary_paras[0].lower()
    assert "\n" not in summary_paras[0]

    # Verify the bordered table in the scanned image became a real editable Word table!
    assert len(doc.tables) == 1
    tbl = doc.tables[0]
    assert len(tbl.rows) == 4
    assert len(tbl.columns) == 4

    flat_table_text = " | ".join(
        cell.text.strip() for row in tbl.rows for cell in row.cells
    )
    assert "Department" in flat_table_text
    assert "Cloud Platform" in flat_table_text
    assert "120,000" in flat_table_text
    assert "Security" in flat_table_text
