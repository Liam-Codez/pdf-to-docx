"""Tests for image extraction (transparency, placement, no full-page dumps)."""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import cv2
import numpy as np
import pymupdf
from docx import Document

from pdf_to_docx import ConversionConfig, convert_pdf_to_docx
from pdf_to_docx.digital_extractor import extract_digital_page


def _image_parts(docx_path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(docx_path) as zf:
        return {n: zf.read(n) for n in zf.namelist() if n.startswith("word/media/")}


def test_transparent_images_keep_their_alpha_channel(transparent_logo_pdf: Path) -> None:
    doc = pymupdf.open(str(transparent_logo_pdf))
    try:
        ir = extract_digital_page(doc, doc[0], 1, ConversionConfig())
    finally:
        doc.close()

    images = [b for b in ir.blocks if type(b).__name__ == "ImageBlock"]
    assert len(images) == 1
    decoded = cv2.imdecode(np.frombuffer(images[0].image_bytes, np.uint8), cv2.IMREAD_UNCHANGED)
    assert decoded.shape[2] == 4, "the soft mask must be preserved as an alpha channel"
    # The area outside the circle is transparent, the circle itself is opaque red.
    assert decoded[0, 0, 3] == 0
    assert decoded[100, 100, 3] == 255
    assert decoded[100, 100, 2] > 200  # red channel (BGR)


def test_image_round_trips_into_the_docx(transparent_logo_pdf: Path, tmp_path: Path) -> None:
    out_docx = tmp_path / "logo.docx"
    result = convert_pdf_to_docx(
        transparent_logo_pdf, out_docx, config=ConversionConfig(layout_mode="flow")
    )
    assert result.images_preserved >= 1

    media = _image_parts(out_docx)
    assert media, "the logo must be embedded in the .docx"
    assert len(Document(str(out_docx)).inline_shapes) == 1


def test_full_page_scans_are_not_dumped_as_pictures(sample_scanned_pdf: Path, tmp_path: Path) -> None:
    from pdf_to_docx.ocr import RapidOCREngine, TesseractOCREngine

    if not (RapidOCREngine.is_available() or TesseractOCREngine.is_available()):
        import pytest

        pytest.skip("no OCR engine available")

    out_docx = tmp_path / "scan.docx"
    result = convert_pdf_to_docx(
        sample_scanned_pdf,
        out_docx,
        config=ConversionConfig(layout_mode="flow", ocr_engine="rapidocr" if RapidOCREngine.is_available() else "tesseract"),
    )
    assert result.images_preserved == 0
    assert not _image_parts(out_docx)


def test_image_bytes_are_deterministic(transparent_logo_pdf: Path) -> None:
    doc = pymupdf.open(str(transparent_logo_pdf))
    try:
        first = extract_digital_page(doc, doc[0], 1, ConversionConfig())
        second = extract_digital_page(doc, doc[0], 1, ConversionConfig())
    finally:
        doc.close()
    a = [b for b in first.blocks if type(b).__name__ == "ImageBlock"][0]
    b = [x for x in second.blocks if type(x).__name__ == "ImageBlock"][0]
    assert hashlib.sha256(a.image_bytes).hexdigest() == hashlib.sha256(b.image_bytes).hexdigest()
