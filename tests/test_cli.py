"""Tests for CLI behaviour: exit codes, error handling, batch resilience and layout switch."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from docx import Document

from pdf_to_docx import __version__
from pdf_to_docx.cli import build_parser, launch_ui, main, parse_page_selection


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_parser_exposes_layout_modes() -> None:
    parser = build_parser()
    args = parser.parse_args(["in.pdf"])
    assert args.layout == "exact"
    args = parser.parse_args(["in.pdf", "--layout", "flow"])
    assert args.layout == "flow"


def test_missing_input_returns_error_code(tmp_path: Path) -> None:
    assert main([str(tmp_path / "nope.pdf"), "-q"]) == 1


def test_non_pdf_input_returns_error_code(tmp_path: Path) -> None:
    txt = tmp_path / "notes.txt"
    txt.write_text("hello")
    assert main([str(txt), "-q"]) == 1


def test_corrupt_pdf_returns_error_code_without_traceback(tmp_path: Path) -> None:
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.4 this is not really a pdf")
    assert main([str(broken), "-q"]) == 1
    assert not (tmp_path / "broken.docx").exists()


def test_out_of_range_pages_fail_loudly(sample_digital_pdf: Path, tmp_path: Path) -> None:
    out_docx = tmp_path / "should_not_exist.docx"
    exit_code = main([str(sample_digital_pdf), "-o", str(out_docx), "--pages", "9", "-q"])
    assert exit_code == 1
    assert not out_docx.exists(), "an empty document must never be reported as success"


def test_partially_valid_page_selection_warns_but_succeeds(
    sample_digital_pdf: Path, tmp_path: Path
) -> None:
    out_docx = tmp_path / "partial_pages.docx"
    exit_code = main([str(sample_digital_pdf), "-o", str(out_docx), "--pages", "1,7", "-q"])
    assert exit_code == 0
    assert out_docx.exists()


def test_invalid_page_spec_returns_config_error(sample_digital_pdf: Path) -> None:
    assert main([str(sample_digital_pdf), "--pages", "5-3", "-q"]) == 2
    assert main([str(sample_digital_pdf), "--pages", "abc", "-q"]) == 2


def test_output_must_not_be_a_directory_for_single_input(
    sample_digital_pdf: Path, tmp_path: Path
) -> None:
    out_dir = tmp_path / "out_dir"
    out_dir.mkdir()
    assert main([str(sample_digital_pdf), "-o", str(out_dir), "-q"]) == 2


def test_batch_mode_continues_after_a_broken_file(sample_digital_pdf: Path, tmp_path: Path) -> None:
    batch = tmp_path / "batch"
    batch.mkdir()
    (batch / "a_good.pdf").write_bytes(sample_digital_pdf.read_bytes())
    (batch / "b_broken.pdf").write_bytes(b"not a pdf at all")
    (batch / "c_good.pdf").write_bytes(sample_digital_pdf.read_bytes())
    out_dir = tmp_path / "batch_out"

    exit_code = main([str(batch), "-o", str(out_dir), "-q"])

    assert exit_code == 1, "a failed file must be reflected in the exit code"
    produced = sorted(p.name for p in out_dir.glob("*.docx"))
    assert produced == ["a_good.docx", "c_good.docx"]


def test_batch_mode_output_must_be_a_directory(sample_digital_pdf: Path, tmp_path: Path) -> None:
    batch = tmp_path / "batch2"
    batch.mkdir()
    (batch / "a.pdf").write_bytes(sample_digital_pdf.read_bytes())
    assert main([str(batch), "-o", str(tmp_path / "file.docx"), "-q"]) == 2


def test_layout_flag_controls_output_style(sample_digital_pdf: Path, tmp_path: Path) -> None:
    exact_out = tmp_path / "exact.docx"
    flow_out = tmp_path / "flow.docx"
    assert main([str(sample_digital_pdf), "-o", str(exact_out), "--layout", "exact", "-q"]) == 0
    assert main([str(sample_digital_pdf), "-o", str(flow_out), "--layout", "flow", "-q"]) == 0

    with zipfile.ZipFile(exact_out) as zf:
        assert "<w:framePr" in zf.read("word/document.xml").decode()
    with zipfile.ZipFile(flow_out) as zf:
        assert "<w:framePr" not in zf.read("word/document.xml").decode()

    assert len(Document(str(exact_out)).sections) == 1


def test_quiet_mode_writes_no_summary(sample_digital_pdf: Path, tmp_path: Path, capsys) -> None:
    out_docx = tmp_path / "quiet.docx"
    assert main([str(sample_digital_pdf), "-o", str(out_docx), "-q"]) == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == ""


def test_non_quiet_mode_prints_summary(sample_digital_pdf: Path, tmp_path: Path, capsys) -> None:
    out_docx = tmp_path / "loud.docx"
    assert main([str(sample_digital_pdf), "-o", str(out_docx)]) == 0
    assert "Conversion Summary" in capsys.readouterr().out


def test_parse_page_selection_variants() -> None:
    assert parse_page_selection("1-3,5") == [1, 2, 3, 5]
    assert parse_page_selection(" 4 ") == [4]
    assert parse_page_selection("2-2") == [2]
    for invalid in ("", "0", "-1", "3-1", "a", "1-", "1,,x"):
        with pytest.raises(ValueError):
            parse_page_selection(invalid)


def test_ui_entry_point_file_exists() -> None:
    entry = Path(launch_ui.__code__.co_filename).parent / "_ui_entry.py"
    assert entry.exists()
    assert "run_app" in entry.read_text()
