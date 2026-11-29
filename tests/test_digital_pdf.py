"""End-to-end tests for native digital PDF to clean editable DOCX conversion."""

from __future__ import annotations

from pathlib import Path

from docx import Document

from pdf_to_docx import ConversionConfig, convert_pdf_to_docx


def test_digital_pdf_produces_clean_editable_docx(
    sample_digital_pdf: Path,
    tmp_path: Path,
) -> None:
    out_docx = tmp_path / "digital_out.docx"
    result = convert_pdf_to_docx(
        sample_digital_pdf,
        out_docx,
        config=ConversionConfig(ocr_mode="auto", layout_mode="flow"),
    )

    assert out_docx.exists()
    assert result.total_pages == 1
    assert result.digital_pages == 1
    assert result.scanned_pages == 0
    assert result.tables_extracted == 1
    assert result.headings_created >= 2
    assert result.lists_created >= 1

    doc = Document(str(out_docx))

    # 1. Verify semantic headings exist and are editable text
    heading_texts = [
        p.text.strip() for p in doc.paragraphs if p.style and p.style.name.startswith("Heading")
    ]
    assert any("Quarterly Operations Review" in h for h in heading_texts)
    assert any("Key Highlights" in h for h in heading_texts)

    # 2. Verify multi-line prose was merged into ONE clean flowing paragraph (no hard \n breaks!)
    normal_paras = [p.text.strip() for p in doc.paragraphs if p.style and p.style.name == "Normal" and p.text.strip()]
    summary_matches = [p for p in normal_paras if "executive summary evaluates" in p]
    assert len(summary_matches) == 1
    assert "current reporting period." in summary_matches[0]
    assert "\n" not in summary_matches[0]

    # 3. Verify bullet list items use native 'List Bullet' style without duplicated bullet chars
    bullet_paras = [
        p.text.strip() for p in doc.paragraphs if p.style and p.style.name == "List Bullet"
    ]
    assert len(bullet_paras) == 3
    assert any("Automated deployment pipelines" in b for b in bullet_paras)
    assert not any(b.startswith("•") for b in bullet_paras)

    # 4. Verify table is a genuine editable Word Table with 4 rows x 4 cols (no sliver columns!)
    assert len(doc.tables) == 1
    tbl = doc.tables[0]
    assert len(tbl.rows) == 4
    assert len(tbl.columns) == 4
    header_cells = [c.text.strip() for c in tbl.rows[0].cells]
    assert header_cells == ["Department", "Q3 Budget", "Q4 Actual", "Status"]
    row1_cells = [c.text.strip() for c in tbl.rows[1].cells]
    assert row1_cells[0] == "Cloud Platform"
    assert "$120,000" in row1_cells[1]
