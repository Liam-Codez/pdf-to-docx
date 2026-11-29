"""Tests for hybrid (mixed digital + scanned) PDFs and CLI execution."""

from __future__ import annotations

from pathlib import Path

from docx import Document

from pdf_to_docx import ConversionConfig, convert_pdf_to_docx
from pdf_to_docx.cli import main as cli_main


def test_hybrid_pdf_auto_detects_digital_and_scanned_pages(
    sample_hybrid_pdf: Path,
    tmp_path: Path,
) -> None:
    out_docx = tmp_path / "hybrid_out.docx"
    result = convert_pdf_to_docx(
        sample_hybrid_pdf,
        out_docx,
        config=ConversionConfig(ocr_mode="auto", layout_mode="flow"),
    )

    assert out_docx.exists()
    assert result.total_pages == 2
    assert result.digital_pages == 1
    assert result.scanned_pages == 1
    assert result.tables_extracted == 2

    doc = Document(str(out_docx))
    assert len(doc.tables) == 2


def test_cli_single_and_page_selection(
    sample_hybrid_pdf: Path,
    tmp_path: Path,
) -> None:
    out_docx = tmp_path / "cli_page2_only.docx"
    exit_code = cli_main(
        [
            str(sample_hybrid_pdf),
            "-o",
            str(out_docx),
            "--pages",
            "2",
            "--quiet",
        ]
    )
    assert exit_code == 0
    assert out_docx.exists()

    doc = Document(str(out_docx))
    assert len(doc.tables) == 1
    full_text = " ".join(p.text for p in doc.paragraphs)
    assert "Quarterly Operations Review" in full_text
