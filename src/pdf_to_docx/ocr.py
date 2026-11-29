"""Unified OCR engine abstraction supporting Tesseract OCR and RapidOCR (ONNX)."""

from __future__ import annotations

import logging
import re
import shutil
import unicodedata
from dataclasses import dataclass

import cv2
import numpy as np

from .config import OCREngineType

logger = logging.getLogger(__name__)


@dataclass
class OCRBox:
    """Single OCR detection in pixel coordinates."""

    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    confidence: float
    line_id: tuple[int, int, int] | None = None


_GARBAGE_ONLY_RE = re.compile(r"^[\|\¦\_\~\`\^\¨]+$")


def clean_ocr_text(text: str) -> str:
    """Normalize ligatures, control characters, and stray scan-line noise."""
    if not text:
        return ""
    # NFKC converts typographic ligatures (ﬁ -> fi, ﬂ -> fl) cleanly
    normalized = unicodedata.normalize("NFKC", text)
    normalized = normalized.replace("\xad", "").replace("\u200b", "")
    normalized = re.sub(r"[ \t]+", " ", normalized).strip()
    if _GARBAGE_ONLY_RE.match(normalized):
        return ""
    return normalized


class BaseOCREngine:
    name: str = "base"
    #: True when the engine honours the ``language`` setting.
    supports_language: bool = False

    def recognize(self, gray_or_rgb: np.ndarray, min_confidence: float = 0.30) -> list[OCRBox]:
        raise NotImplementedError


class TesseractOCREngine(BaseOCREngine):
    """Word-level OCR backed by Tesseract 5 LSTM."""

    name = "tesseract"
    supports_language = True

    def __init__(self, language: str = "eng", psm: int = 3, timeout_s: float = 60.0) -> None:
        import pytesseract

        self._pytesseract = pytesseract
        self.language = language
        self.psm = psm
        self.timeout_s = timeout_s

    @staticmethod
    def is_available() -> bool:
        return shutil.which("tesseract") is not None

    def recognize(self, gray_or_rgb: np.ndarray, min_confidence: float = 0.30) -> list[OCRBox]:
        Output = self._pytesseract.Output
        config_str = f"--oem 3 --psm {self.psm}"
        try:
            data = self._pytesseract.image_to_data(
                gray_or_rgb,
                lang=self.language,
                config=config_str,
                output_type=Output.DICT,
                timeout=self.timeout_s,
            )
        except RuntimeError as exc:
            # pytesseract raises RuntimeError on timeout; a pathological page must never
            # hang the whole conversion.
            logger.warning("Tesseract did not finish within %.0fs (%s); skipping page.", self.timeout_s, exc)
            return []
        except Exception as exc:  # e.g. TesseractNotFoundError, missing language pack
            logger.warning("Tesseract OCR failed: %s", exc)
            return []

        boxes: list[OCRBox] = []
        n = len(data["text"])
        for i in range(n):
            raw_conf = data["conf"][i]
            try:
                conf_val = float(raw_conf)
            except (TypeError, ValueError):
                conf_val = -1.0
            if conf_val < 0:
                continue

            conf = conf_val / 100.0
            raw_text = data["text"][i]
            text = clean_ocr_text(raw_text)
            if not text:
                continue

            # Be slightly stricter on single non-alphanumeric symbols (often speck noise),
            # except common bullet/currency/percent symbols
            if len(text) == 1 and not text.isalnum() and text not in ("•", "·", "°", "-", "*", "%", "$"):
                if conf < max(0.55, min_confidence):
                    continue
            elif conf < min_confidence:
                continue

            x = float(data["left"][i])
            y = float(data["top"][i])
            w = float(data["width"][i])
            h = float(data["height"][i])
            if w <= 1 or h <= 1:
                continue

            line_key = (
                int(data["block_num"][i]),
                int(data["par_num"][i]),
                int(data["line_num"][i]),
            )
            boxes.append(
                OCRBox(
                    text=text,
                    x0=x,
                    y0=y,
                    x1=x + w,
                    y1=y + h,
                    confidence=conf,
                    line_id=line_key,
                )
            )
        return boxes


class RapidOCREngine(BaseOCREngine):
    """Cross-platform neural OCR backed by RapidOCR (PaddleOCR ONNX models).

    The bundled models are trained for English + Chinese; the ``language`` setting does not
    apply (a warning is emitted by :func:`create_ocr_engine` when it is set to anything else).
    """

    name = "rapidocr"

    def __init__(self, timeout_s: float = 60.0) -> None:
        from rapidocr_onnxruntime import RapidOCR

        self._engine = RapidOCR(intra_op_num_threads=2)
        self.timeout_s = timeout_s

    @staticmethod
    def is_available() -> bool:
        try:
            import rapidocr_onnxruntime  # noqa: F401

            return True
        except Exception:
            return False

    def recognize(self, gray_or_rgb: np.ndarray, min_confidence: float = 0.30) -> list[OCRBox]:
        if gray_or_rgb.ndim == 2:
            gray_ref = gray_or_rgb
            img = cv2.cvtColor(gray_or_rgb, cv2.COLOR_GRAY2BGR)
        else:
            gray_ref = cv2.cvtColor(gray_or_rgb, cv2.COLOR_BGR2GRAY)
            img = gray_or_rgb

        # Crop outer pure-white margins (keeping 32px cushion) so sparse pages retain high DPI
        ink_ys, ink_xs = np.where(gray_ref < 242)
        if ink_ys.size == 0:
            return []
        orig_h, orig_w = img.shape[:2]
        crop_x0 = max(0, int(ink_xs.min()) - 32)
        crop_y0 = max(0, int(ink_ys.min()) - 32)
        crop_x1 = min(orig_w, int(ink_xs.max()) + 33)
        crop_y1 = min(orig_h, int(ink_ys.max()) + 33)
        img = img[crop_y0:crop_y1, crop_x0:crop_x1]

        h, w = img.shape[:2]
        max_dim = max(h, w)
        scale = 1.0
        if max_dim > 1800:
            scale = 1800.0 / float(max_dim)
            img = cv2.resize(
                img,
                (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                interpolation=cv2.INTER_AREA,
            )
        inv_scale = 1.0 / scale

        try:
            result, _ = self._engine(img)
        except Exception as exc:  # pragma: no cover - engine specific failures
            logger.warning("RapidOCR failed on a page: %s", exc)
            return []
        if not result:
            return []

        boxes: list[OCRBox] = []
        for idx, item in enumerate(result):
            quad, raw_text, raw_score = item
            try:
                conf = float(raw_score)
            except (TypeError, ValueError):
                conf = 0.0
            if conf < min_confidence:
                continue

            text = clean_ocr_text(str(raw_text))
            if not text:
                continue

            xs = [float(pt[0]) * inv_scale + crop_x0 for pt in quad]
            ys = [float(pt[1]) * inv_scale + crop_y0 for pt in quad]
            x0, x1 = min(xs), max(xs)
            y0, y1 = min(ys), max(ys)
            if (x1 - x0) <= 1 or (y1 - y0) <= 1:
                continue

            # Split multi-word phrase box proportionally into word-level boxes so
            # table cell assignment and borderless column alignment have word precision
            words = text.split(" ")
            if len(words) <= 1:
                boxes.append(
                    OCRBox(
                        text=text,
                        x0=x0,
                        y0=y0,
                        x1=x1,
                        y1=y1,
                        confidence=conf,
                        line_id=(0, 0, idx),
                    )
                )
            else:
                total_chars = sum(len(w) for w in words) + (len(words) - 1)
                total_w = x1 - x0
                cursor_chars = 0
                for w_str in words:
                    if not w_str:
                        cursor_chars += 1
                        continue
                    wx0 = x0 + (cursor_chars / max(1, total_chars)) * total_w
                    wx1 = x0 + ((cursor_chars + len(w_str)) / max(1, total_chars)) * total_w
                    boxes.append(
                        OCRBox(
                            text=w_str,
                            x0=wx0,
                            y0=y0,
                            x1=wx1,
                            y1=y1,
                            confidence=conf,
                            line_id=(0, 0, idx),
                        )
                    )
                    cursor_chars += len(w_str) + 1

        return boxes


def create_ocr_engine(
    engine_type: OCREngineType = "auto",
    language: str = "eng",
    timeout_s: float = 60.0,
) -> BaseOCREngine:
    """Instantiate the requested OCR engine with automatic fallback."""
    if engine_type == "tesseract":
        if not TesseractOCREngine.is_available():
            raise RuntimeError(
                "Tesseract OCR binary not found on PATH. Install tesseract-ocr or use --ocr-engine rapidocr."
            )
        return TesseractOCREngine(language=language, timeout_s=timeout_s)

    if engine_type == "rapidocr":
        if not RapidOCREngine.is_available():
            raise RuntimeError(
                "rapidocr-onnxruntime is not installed. Run `pip install rapidocr-onnxruntime`."
            )
        if language and language != "eng":
            logger.warning(
                "RapidOCR ships English/Chinese models only; language=%r is ignored. "
                "Use --ocr-engine tesseract for other languages.",
                language,
            )
        return RapidOCREngine(timeout_s=timeout_s)

    # engine_type == "auto"
    if TesseractOCREngine.is_available():
        return TesseractOCREngine(language=language, timeout_s=timeout_s)
    if RapidOCREngine.is_available():
        if language and language != "eng":
            logger.warning(
                "RapidOCR ships English/Chinese models only; language=%r is ignored. "
                "Install tesseract-ocr for other languages.",
                language,
            )
        return RapidOCREngine(timeout_s=timeout_s)

    raise RuntimeError(
        "No OCR engine available. Install `rapidocr-onnxruntime` or system `tesseract-ocr`."
    )
