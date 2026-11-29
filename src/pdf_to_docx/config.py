"""Configuration options for PDF-to-DOCX conversion."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

OCRMode = Literal["auto", "always", "never"]
OCREngineType = Literal["auto", "tesseract", "rapidocr"]


@dataclass
class ConversionConfig:
    """Controls how PDF pages (both digital and image-based) are converted to DOCX.

    Attributes:
        ocr_mode:
            - "auto": Inspects each page individually; uses native vector/span extraction
              for digital pages and switches automatically to high-DPI OCR + layout
              reconstruction for image-only, scanned, or garbled pages.
            - "always": Forces high-DPI rendering + OCR layout reconstruction on every page.
            - "never": Uses only native PDF text/table extraction without OCR.
        ocr_engine:
            - "auto": Uses Tesseract OCR when available on PATH, with automatic fallback
              to RapidOCR (ONNX Runtime, pure-pip cross-platform).
            - "tesseract": Explicitly use Tesseract OCR.
            - "rapidocr": Explicitly use RapidOCR (ONNX Runtime).
        dpi: Rendering resolution (dots per inch) for scanned/image pages. 300 DPI is ideal
            for clean document OCR and table grid detection.
        language: Tesseract language code(s), e.g. "eng" or "eng+fra".
        deskew: Automatically detect and straighten skewed/tilted page scans before OCR.
        normalize_illumination: Remove gray scan shadows and uneven lighting before OCR.
        detect_tables: Reconstruct both ruled (grid-bordered) and aligned borderless tables
            as native editable Word tables.
        preserve_figures: Extract genuine embedded diagrams/photos and place them inline,
            while converting full-page document scans into editable text rather than flat pictures.
        page_breaks: Insert Word page breaks between source PDF pages.
        default_font: Clean base font family used when source font cannot be mapped
            (e.g., on scanned pages).
        default_font_size_pt: Base body font size in points for normalized OCR paragraphs.
        min_ocr_confidence: Minimum confidence [0.0, 1.0] to retain an OCR token.
        pages: Optional 1-based list of page numbers to convert (None = all pages).
        password: Optional password for encrypted PDFs.
    """

    ocr_mode: OCRMode = "auto"
    ocr_engine: OCREngineType = "auto"
    dpi: int = 300
    language: str = "eng"
    deskew: bool = True
    normalize_illumination: bool = True
    detect_tables: bool = True
    preserve_figures: bool = True
    page_breaks: bool = True
    default_font: str = "Calibri"
    default_font_size_pt: float = 11.0
    min_ocr_confidence: float = 0.30
    pages: list[int] | None = None
    password: str | None = None

    def __post_init__(self) -> None:
        if self.ocr_mode not in ("auto", "always", "never"):
            raise ValueError(f"Invalid ocr_mode={self.ocr_mode!r}; expected 'auto', 'always', or 'never'.")
        if self.ocr_engine not in ("auto", "tesseract", "rapidocr"):
            raise ValueError(
                f"Invalid ocr_engine={self.ocr_engine!r}; expected 'auto', 'tesseract', or 'rapidocr'."
            )
        if not (72 <= self.dpi <= 600):
            raise ValueError(f"dpi must be between 72 and 600, got {self.dpi}.")
        if not (0.0 <= self.min_ocr_confidence <= 1.0):
            raise ValueError(
                f"min_ocr_confidence must be in [0.0, 1.0], got {self.min_ocr_confidence}."
            )
