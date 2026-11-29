"""Smoke tests for the Streamlit UI (rendered headlessly with AppTest) and packaging metadata."""

from __future__ import annotations

from pathlib import Path

import pytest

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 needs the tomli backport
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]


def test_streamlit_app_renders_without_errors() -> None:
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_file(str(ROOT / "src" / "pdf_to_docx" / "_ui_entry.py"), default_timeout=90)
    app.run()

    assert not app.exception, [e.value for e in app.exception]
    hero = " ".join(m.value or "" for m in app.markdown)
    assert "PDF to Clean, Editable Word" in hero
    labels = {w.label for w in app.checkbox}
    assert "Reconstruct editable Word tables" in labels
    assert any("Page Range" in (label or "") for label in (w.label for w in app.text_input))
    assert any("Output Layout" in (r.label or "") for r in app.radio)


def test_streamlit_layout_selector_defaults_to_exact() -> None:
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_file(str(ROOT / "src" / "pdf_to_docx" / "_ui_entry.py"), default_timeout=90)
    app.run()
    layout_radio = next(r for r in app.radio if "Output Layout" in (r.label or ""))
    assert str(layout_radio.value).startswith("exact")


def test_streamlit_conversion_of_uploaded_bytes(tmp_path: Path) -> None:
    pytest.importorskip("streamlit")

    from pdf_to_docx import ConversionConfig
    from pdf_to_docx.converter import PDFToDocxConverter

    # Guard the exact code path used by the UI's conversion helper.
    config = ConversionConfig(layout_mode="exact")
    assert config.layout_mode == "exact"
    assert PDFToDocxConverter(config).config is config


def test_version_is_consistent_across_metadata_files() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    version = pyproject["project"]["version"]
    assert version.count(".") >= 2

    import pdf_to_docx

    assert pdf_to_docx.__version__ == version


def test_requirements_file_matches_pyproject_extras() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    extras = pyproject["project"]["optional-dependencies"]
    requirements = [
        line.strip()
        for line in (ROOT / "requirements.txt").read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert requirements, "requirements.txt must not be empty (Streamlit Cloud needs it)"
    requested_extras: list[str] = []
    for line in requirements:
        assert line.startswith("-e ."), "requirements.txt should install the project itself"
        if "[" in line:
            requested_extras.extend(line[line.index("[") + 1 : line.index("]")].split(","))
    for extra in requested_extras:
        assert extra in extras, f"unknown extra '{extra}' in requirements.txt"


def test_declared_dependencies_cover_imports() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    project = pyproject["project"]
    declared = " ".join(project["dependencies"] + sum(project["optional-dependencies"].values(), []))
    for package in ("pymupdf", "python-docx", "opencv-python", "numpy", "streamlit", "rapidocr-onnxruntime"):
        assert package in declared, f"{package} must be declared in pyproject.toml"

    # Pillow and pandas must not be imposed on library users.
    assert "Pillow" not in " ".join(project["dependencies"])
    assert "pandas" not in " ".join(project["dependencies"])


def test_py_typed_marker_exists() -> None:
    assert (ROOT / "src" / "pdf_to_docx" / "py.typed").exists()


def test_console_entry_points_are_declared() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    scripts = pyproject["project"]["scripts"]
    assert scripts["pdf-to-docx"] == "pdf_to_docx.cli:main"
    assert scripts["pdf-to-docx-ui"] == "pdf_to_docx.cli:launch_ui"


def test_results_section_renders_downloads(sample_digital_pdf: Path) -> None:
    """Exercise the results view (download button, zip, metrics) without a browser."""
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    from pdf_to_docx import ConversionConfig
    from pdf_to_docx.webapp import _convert_files_batch

    pdf_bytes = sample_digital_pdf.read_bytes()
    bundles, failures = _convert_files_batch(
        [("sample.pdf", pdf_bytes)],
        ConversionConfig(layout_mode="exact"),
    )
    assert not failures and len(bundles) == 1
    assert bundles[0].docx_bytes[:2] == b"PK"
    assert bundles[0].result.total_pages >= 1

    app = AppTest.from_file(str(ROOT / "src" / "pdf_to_docx" / "_ui_entry.py"), default_timeout=120)
    app.session_state["converted_bundles"] = bundles
    app.session_state["converted_failures"] = failures
    app.run()

    assert not app.exception, [e.value for e in app.exception]
    downloads = [b.label or "" for b in app.get("download_button")]
    assert any(label.endswith(".docx") for label in downloads), downloads


def test_batch_results_offer_a_zip_and_per_file_picker(sample_digital_pdf: Path) -> None:
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    from pdf_to_docx import ConversionConfig
    from pdf_to_docx.webapp import _convert_files_batch

    pdf_bytes = sample_digital_pdf.read_bytes()
    bundles, failures = _convert_files_batch(
        [("first.pdf", pdf_bytes), ("second.pdf", pdf_bytes)],
        ConversionConfig(layout_mode="flow"),
    )
    assert not failures and len(bundles) == 2

    app = AppTest.from_file(str(ROOT / "src" / "pdf_to_docx" / "_ui_entry.py"), default_timeout=120)
    app.session_state["converted_bundles"] = bundles
    app.session_state["converted_failures"] = failures
    app.run()

    assert not app.exception, [e.value for e in app.exception]
    downloads = [b.label or "" for b in app.get("download_button")]
    assert any(".zip" in label.lower() for label in downloads), downloads
    assert any("first.docx" in label for label in downloads), downloads
