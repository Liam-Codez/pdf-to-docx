"""Configuration options for PDF-to-DOCX conversion."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

OCRMode = Literal["auto", "always", "never"]
OCREngineType = Literal["auto", "tesseract", "rapidocr"]
LayoutMode = Literal["exact", "flow"]

OCR_MODES: tuple[str, ...] = ("auto", "always", "never")
OCR_ENGINES: tuple[str, ...] = ("auto", "tesseract", "rapidocr")
LAYOUT_MODES: tuple[str, ...] = ("exact", "flow")


@dataclass
class ConversionConfig:
    """Controls how PDF pages (both digital and image-based) are converted to DOCX.

    Attributes:
        layout_mode:
            - "exact": Page-faithful layout. Every PDF page becomes a Word section with the
              original page size and zero margins; each visual text line is placed at its
              original page coordinates, images are anchored at their original position and
              size, and tables are emitted as floating Word tables at their original
              coordinates. Use this when the Word file must *look like* the PDF.
            - "flow": Reflowable, structure-first layout. Wrapped lines are merged into
              flowing paragraphs, headings/lists use native Word styles and images are
              placed inline in reading order. Use this when the Word file must be *easy to edit*.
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
        max_render_pixels: Safety cap on the number of pixels rendered for a single page.
            Oversized pages are rendered at a reduced effective DPI instead of exhausting
            memory (protects servers and the web UI from hostile or unusual PDFs).
        ocr_timeout_s: Per-OCR-call timeout in seconds. A page that exceeds it is skipped
            with a warning instead of hanging the whole conversion.
        language: Tesseract language code(s), e.g. "eng" or "eng+fra". Ignored (with a
            warning) by the RapidOCR engine, whose bundled models are English/Chinese.
        deskew: Automatically detect and straighten skewed/tilted page scans before OCR.
        normalize_illumination: Remove gray scan shadows and uneven lighting before OCR.
        detect_tables: Reconstruct both ruled (grid-bordered) and aligned borderless tables
            as native editable Word tables.
        preserve_figures: Extract genuine embedded diagrams/photos and place them inline,
            while converting full-page document scans into editable text rather than flat pictures.
        detect_page_furniture: Detect text that repeats in the top/bottom band of every page
            (running headers, footers, page numbers) and stop it from being duplicated as body
            text on every page.
        emit_headers_footers: When keeping page furniture in Word, write it into real Word
            headers/footers (with a live PAGE field for page numbers) instead of body text.
        page_breaks: Insert Word page breaks between source PDF pages (flow mode).
        default_font: Clean base font family used when source font cannot be mapped
            (e.g., on scanned pages).
        default_font_size_pt: Base body font size in points for normalized OCR paragraphs.
        min_ocr_confidence: Minimum confidence [0.0, 1.0] to retain an OCR token.
        pages: Optional 1-based list of page numbers to convert (None = all pages).
        password: Optional password for encrypted PDFs.
    """

    layout_mode: LayoutMode = "exact"
    ocr_mode: OCRMode = "auto"
    ocr_engine: OCREngineType = "auto"
    dpi: int = 300
    max_render_pixels: int = 40_000_000
    ocr_timeout_s: float = 60.0
    language: str = "eng"
    deskew: bool = True
    normalize_illumination: bool = True
    detect_tables: bool = True
    preserve_figures: bool = True
    detect_page_furniture: bool = True
    emit_headers_footers: bool = True
    page_breaks: bool = True
    default_font: str = "Calibri"
    default_font_size_pt: float = 11.0
    min_ocr_confidence: float = 0.30
    pages: list[int] | None = None
    password: str | None = None

    def __post_init__(self) -> None:
        if self.layout_mode not in LAYOUT_MODES:
            raise ValueError(
                f"Invalid layout_mode={self.layout_mode!r}; expected 'exact' or 'flow'."
            )
        if self.ocr_mode not in OCR_MODES:
            raise ValueError(f"Invalid ocr_mode={self.ocr_mode!r}; expected 'auto', 'always', or 'never'.")
        if self.ocr_engine not in OCR_ENGINES:
            raise ValueError(
                f"Invalid ocr_engine={self.ocr_engine!r}; expected 'auto', 'tesseract', or 'rapidocr'."
            )
        if not (72 <= self.dpi <= 600):
            raise ValueError(f"dpi must be between 72 and 600, got {self.dpi}.")
        if self.max_render_pixels < 1_000_000:
            raise ValueError(
                f"max_render_pixels must be >= 1,000,000, got {self.max_render_pixels}."
            )
        if self.ocr_timeout_s <= 0:
            raise ValueError(f"ocr_timeout_s must be positive, got {self.ocr_timeout_s}.")
        if not (0.0 <= self.min_ocr_confidence <= 1.0):
            raise ValueError(
                f"min_ocr_confidence must be in [0.0, 1.0], got {self.min_ocr_confidence}."
            )
        if self.pages is not None:
            if not self.pages:
                raise ValueError("pages must be None (all pages) or a non-empty list of page numbers.")
            if any(not isinstance(p, int) or p < 1 for p in self.pages):
                raise ValueError("pages must contain 1-based positive integers.")

    def effective_dpi(self, width_pt: float, height_pt: float) -> int:
        """Return the DPI to render with, capped so the bitmap stays within ``max_render_pixels``.

        A 200x200 inch poster at 300 DPI would otherwise allocate ~1.2 GB; unusual but valid
        PDFs should degrade in resolution rather than crash the process.
        """
        width_in = max(1.0, width_pt / 72.0)
        height_in = max(1.0, height_pt / 72.0)
        max_pixels = float(self.max_render_pixels)
        max_dpi = (max_pixels / (width_in * height_in)) ** 0.5
        return int(max(72, min(self.dpi, max_dpi)))
