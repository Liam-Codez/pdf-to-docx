"""Engine-level OCR tests that do not need a real Tesseract binary.

``pytesseract`` is replaced by a stub module that returns the same structure Tesseract does, so the
word parsing, confidence filtering and failure handling are exercised on every platform/CI runner.
"""

from __future__ import annotations

import sys
import types

import numpy as np
import pytest

from pdf_to_docx.ocr import (
    BaseOCREngine,
    OCRBox,
    RapidOCREngine,
    TesseractOCREngine,
    clean_ocr_text,
    create_ocr_engine,
)

WORDS = [
    # text, left, top, width, height, conf, block, par, line
    ("Report", 40, 20, 60, 14, 96.0, 1, 1, 1),
    ("Title", 110, 20, 40, 14, 91.5, 1, 1, 1),
    ("Body", 40, 60, 45, 13, 88.0, 1, 2, 1),
    ("noise", 40, 90, 30, 10, 12.0, 1, 3, 1),  # below threshold
    ("", 40, 120, 20, 10, 99.0, 1, 4, 1),  # empty text
    ("i", 40, 140, 1, 1, 99.0, 1, 5, 1),  # degenerate box
    ("|", 40, 160, 5, 12, 40.0, 1, 6, 1),  # speck noise
    ("•", 30, 180, 6, 6, 90.0, 1, 7, 1),  # bullet
]


class _StubOutput:
    DICT = "dict"
    STRING = "string"


def _stub_module(**overrides) -> types.ModuleType:
    module = types.ModuleType("pytesseract")
    module.Output = _StubOutput  # type: ignore[attr-defined]

    def image_to_data(image, **kwargs):  # noqa: ANN001, ANN202
        data = {
            "text": [w[0] for w in WORDS],
            "left": [w[1] for w in WORDS],
            "top": [w[2] for w in WORDS],
            "width": [w[3] for w in WORDS],
            "height": [w[4] for w in WORDS],
            "conf": [w[5] for w in WORDS],
            "block_num": [w[6] for w in WORDS],
            "par_num": [w[7] for w in WORDS],
            "line_num": [w[8] for w in WORDS],
        }
        return data

    module.image_to_data = image_to_data  # type: ignore[attr-defined]
    for name, value in overrides.items():
        setattr(module, name, value)
    return module


@pytest.fixture()
def stub_tesseract(monkeypatch: pytest.MonkeyPatch):
    module = _stub_module()
    monkeypatch.setitem(sys.modules, "pytesseract", module)
    return module


def _image() -> np.ndarray:
    return np.full((200, 300), 255, dtype=np.uint8)


def test_tesseract_parses_words_into_boxes(stub_tesseract) -> None:
    engine = TesseractOCREngine(language="eng")
    boxes = engine.recognize(_image(), min_confidence=0.3)

    assert [b.text for b in boxes] == ["Report", "Title", "Body", "•"]
    assert boxes[0] == OCRBox(
        text="Report", x0=40.0, y0=20.0, x1=100.0, y1=34.0, confidence=0.96, line_id=(1, 1, 1)
    )
    assert boxes[1].line_id == boxes[0].line_id, "words on the same OCR line share a line id"
    assert boxes[2].line_id != boxes[0].line_id


def test_tesseract_respects_custom_confidence_floor(stub_tesseract) -> None:
    boxes = TesseractOCREngine().recognize(_image(), min_confidence=0.95)
    assert [b.text for b in boxes] == ["Report"]


def test_tesseract_swallows_failures(stub_tesseract, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise RuntimeError("Tesseract timed out after 60s")

    monkeypatch.setattr(stub_tesseract, "image_to_data", boom)
    assert TesseractOCREngine(timeout_s=60).recognize(_image()) == []

    def file_missing(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise OSError("tesseract is not installed")

    monkeypatch.setattr(stub_tesseract, "image_to_data", file_missing)
    assert TesseractOCREngine().recognize(_image()) == []


def test_tesseract_availability_uses_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert TesseractOCREngine.is_available() is False
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/tesseract")
    assert TesseractOCREngine.is_available() is True


def test_create_engine_errors_are_actionable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(TesseractOCREngine, "is_available", staticmethod(lambda: False))
    monkeypatch.setattr(RapidOCREngine, "is_available", staticmethod(lambda: False))

    with pytest.raises(RuntimeError, match="Tesseract OCR binary not found"):
        create_ocr_engine("tesseract")
    with pytest.raises(RuntimeError, match="rapidocr-onnxruntime is not installed"):
        create_ocr_engine("rapidocr")
    with pytest.raises(RuntimeError, match="No OCR engine available"):
        create_ocr_engine("auto")


def test_create_engine_auto_prefers_tesseract(monkeypatch: pytest.MonkeyPatch, stub_tesseract) -> None:
    monkeypatch.setattr(TesseractOCREngine, "is_available", staticmethod(lambda: True))
    engine = create_ocr_engine("auto", language="deu", timeout_s=30)
    assert isinstance(engine, TesseractOCREngine)
    assert engine.language == "deu"
    assert engine.timeout_s == 30.0


def test_create_engine_falls_back_to_rapidocr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(TesseractOCREngine, "is_available", staticmethod(lambda: False))
    monkeypatch.setattr(RapidOCREngine, "is_available", staticmethod(lambda: True))
    monkeypatch.setattr(RapidOCREngine, "__init__", lambda self, timeout_s=60.0: setattr(self, "timeout_s", timeout_s))
    engine = create_ocr_engine("auto", language="eng")
    assert isinstance(engine, RapidOCREngine)


def test_base_engine_is_abstract() -> None:
    with pytest.raises(NotImplementedError):
        BaseOCREngine().recognize(_image())


def test_language_support_flags() -> None:
    assert TesseractOCREngine.supports_language is True
    assert RapidOCREngine.supports_language is False


def test_clean_ocr_text_keeps_real_symbols() -> None:
    assert clean_ocr_text("• Item") == "• Item"
    assert clean_ocr_text("|") == ""
    assert clean_ocr_text("ﬁle") == "file"
