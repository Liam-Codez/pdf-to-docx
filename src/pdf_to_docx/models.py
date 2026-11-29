"""Intermediate document representation (IR) shared by digital and OCR pipelines."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class TextAlignment(str, Enum):
    LEFT = "left"
    CENTER = "center"
    RIGHT = "right"
    JUSTIFY = "justify"


@dataclass(frozen=True)
class BBox:
    """Axis-aligned bounding box in PDF points (1 pt = 1/72 inch)."""

    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def height(self) -> float:
        return max(0.0, self.y1 - self.y0)

    @property
    def cx(self) -> float:
        return 0.5 * (self.x0 + self.x1)

    @property
    def cy(self) -> float:
        return 0.5 * (self.y0 + self.y1)

    @property
    def area(self) -> float:
        return self.width * self.height

    def expanded(self, pad: float) -> BBox:
        return BBox(self.x0 - pad, self.y0 - pad, self.x1 + pad, self.y1 + pad)

    def contains_point(self, x: float, y: float) -> bool:
        return self.x0 <= x <= self.x1 and self.y0 <= y <= self.y1

    def intersection_area(self, other: BBox) -> float:
        ix0 = max(self.x0, other.x0)
        iy0 = max(self.y0, other.y0)
        ix1 = min(self.x1, other.x1)
        iy1 = min(self.y1, other.y1)
        if ix1 <= ix0 or iy1 <= iy0:
            return 0.0
        return (ix1 - ix0) * (iy1 - iy0)

    def overlap_ratio(self, other: BBox) -> float:
        """Fraction of `self` covered by `other`."""
        if self.area <= 0.0:
            return 0.0
        return self.intersection_area(other) / self.area

    @staticmethod
    def union_all(boxes: list[BBox]) -> BBox:
        if not boxes:
            return BBox(0.0, 0.0, 0.0, 0.0)
        return BBox(
            min(b.x0 for b in boxes),
            min(b.y0 for b in boxes),
            max(b.x1 for b in boxes),
            max(b.y1 for b in boxes),
        )


@dataclass
class TextSpan:
    """A styled text fragment on a line."""

    text: str
    bbox: BBox
    font_name: str | None = None
    font_size: float | None = None
    bold: bool = False
    italic: bool = False
    underline: bool = False
    color_rgb: tuple[int, int, int] | None = None
    confidence: float = 1.0


@dataclass
class TextLine:
    """A single visual horizontal line of text."""

    spans: list[TextSpan]
    bbox: BBox

    @property
    def text(self) -> str:
        if not self.spans:
            return ""
        parts: list[str] = []
        for idx, span in enumerate(self.spans):
            chunk = span.text
            if not chunk:
                continue
            if idx > 0 and parts:
                prev = parts[-1]
                prev_span = self.spans[idx - 1]
                gap = span.bbox.x0 - prev_span.bbox.x1
                avg_h = max(6.0, 0.5 * (prev_span.bbox.height + span.bbox.height))
                needs_space = (
                    not prev.endswith((" ", "-", "/", "(", "["))
                    and not chunk.startswith((" ", ",", ".", ";", ":", "!", "?", ")", "]"))
                    and gap > 0.12 * avg_h
                )
                if needs_space:
                    parts.append(" ")
            parts.append(chunk)
        return "".join(parts).strip()

    @property
    def dominant_font_size(self) -> float:
        weighted = [
            (s.font_size, max(1, len(s.text.strip())))
            for s in self.spans
            if s.font_size is not None and s.font_size > 0
        ]
        if weighted:
            total_w = sum(w for _, w in weighted)
            return sum(sz * w for sz, w in weighted) / total_w
        return max(8.0, self.bbox.height)

    @property
    def is_bold(self) -> bool:
        total_chars = sum(len(s.text.strip()) for s in self.spans)
        if total_chars == 0:
            return False
        bold_chars = sum(len(s.text.strip()) for s in self.spans if s.bold)
        return bold_chars >= 0.6 * total_chars


@dataclass
class HeadingBlock:
    bbox: BBox
    level: int  # 1, 2, or 3
    spans: list[TextSpan]
    alignment: TextAlignment = TextAlignment.LEFT
    space_before: float = 10.0
    space_after: float = 4.0

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.spans).strip()


@dataclass
class ParagraphBlock:
    bbox: BBox
    spans: list[TextSpan]
    alignment: TextAlignment = TextAlignment.LEFT
    left_indent: float = 0.0
    first_line_indent: float = 0.0
    space_before: float = 0.0
    space_after: float = 6.0
    line_spacing: float = 1.15

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.spans).strip()


@dataclass
class ListItem:
    spans: list[TextSpan]
    ordered: bool = False
    level: int = 0
    marker: str = ""

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.spans).strip()


@dataclass
class ListBlock:
    bbox: BBox
    items: list[ListItem]
    ordered: bool = False


@dataclass
class TableCellData:
    row: int
    col: int
    row_span: int = 1
    col_span: int = 1
    spans: list[TextSpan] = field(default_factory=list)
    is_header: bool = False
    alignment: TextAlignment = TextAlignment.LEFT

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.spans).strip()


@dataclass
class TableBlock:
    bbox: BBox
    num_rows: int
    num_cols: int
    col_widths: list[float]
    cells: list[TableCellData]
    has_borders: bool = True


@dataclass
class ImageBlock:
    bbox: BBox
    image_bytes: bytes
    width_pt: float
    height_pt: float
    ext: str = "png"
    alignment: TextAlignment = TextAlignment.CENTER


Block = HeadingBlock | ParagraphBlock | ListBlock | TableBlock | ImageBlock


@dataclass
class PageIR:
    page_number: int
    width_pt: float
    height_pt: float
    margin_left: float = 54.0
    margin_right: float = 54.0
    margin_top: float = 54.0
    margin_bottom: float = 54.0
    is_scanned: bool = False
    blocks: list[Block] = field(default_factory=list)
    #: Raw visual lines in PDF point space. Used by the page-faithful ("exact") writer and
    #: by cross-page page-furniture (header/footer) detection.
    text_lines: list[TextLine] = field(default_factory=list)
    ocr_confidence: float | None = None
    skew_angle_deg: float = 0.0


@dataclass
class ConversionResult:
    """Summary metrics returned after converting a PDF to DOCX."""

    input_path: str
    output_path: str
    total_pages: int
    digital_pages: int
    scanned_pages: int
    tables_extracted: int
    images_preserved: int
    paragraphs_created: int
    headings_created: int
    lists_created: int
    average_ocr_confidence: float | None = None
    ocr_engine_used: str | None = None
    layout_mode: str = "exact"
    #: Non-fatal problems encountered during conversion (skipped pages, missing OCR text,
    #: out-of-range page numbers, ...). An empty list means a clean conversion.
    warnings: list[str] = field(default_factory=list)
    #: Human-readable list of running headers/footers that were removed from the body.
    page_furniture: list[str] = field(default_factory=list)
