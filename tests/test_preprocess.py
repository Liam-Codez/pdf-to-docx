"""Unit tests for scanned image preprocessing (deskewing, border cleanup, illumination)."""

from __future__ import annotations

import cv2
import numpy as np

from pdf_to_docx.preprocess import (
    detect_skew_angle,
    normalize_background_illumination,
    preprocess_scanned_page,
    trim_scanner_border_artifacts,
)


def test_detect_and_correct_skew_angle() -> None:
    canvas = np.full((1200, 900, 3), 255, dtype=np.uint8)
    for row_idx in range(8):
        y = 180 + row_idx * 85
        cv2.putText(
            canvas,
            "Editable document layout reconstruction from scanned images",
            (90, y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (15, 15, 15),
            2,
        )

    # Rotate clockwise by 3.0 degrees (-3.0 in OpenCV getRotationMatrix2D)
    h, w = canvas.shape[:2]
    mat = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), -3.0, 1.0)
    tilted = cv2.warpAffine(canvas, mat, (w, h), borderValue=(255, 255, 255))

    gray_tilted = cv2.cvtColor(tilted, cv2.COLOR_RGB2GRAY)
    estimated = detect_skew_angle(gray_tilted)
    assert abs(estimated - 3.0) < 0.45

    prep = preprocess_scanned_page(tilted, deskew=True, normalize_illumination=True)
    residual = detect_skew_angle(prep.ocr_gray)
    assert abs(residual) < 0.30


def test_trim_scanner_border_artifacts_and_shadow_normalization() -> None:
    gray = np.full((600, 500), 195, dtype=np.uint8)
    # Dark scanner bar along left border
    gray[:, :4] = 10
    # Interior text stroke
    cv2.putText(gray, "Clean Text", (100, 300), cv2.FONT_HERSHEY_SIMPLEX, 1.0, 20, 2)

    trimmed = trim_scanner_border_artifacts(gray)
    assert int(np.mean(trimmed[:, :4])) > 240

    norm = normalize_background_illumination(trimmed)
    # Paper background becomes bright crisp white (>= 245) while text remains dark
    assert int(np.percentile(norm, 80)) >= 245
    assert int(np.min(norm[260:320, 95:300])) < 60
