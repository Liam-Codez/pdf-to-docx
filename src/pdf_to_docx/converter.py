"""End-to-end PDF-to-DOCX orchestrator supporting digital, scanned, and hybrid PDFs."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import numpy as np
import pymupdf

from .config import ConversionConfig
from .digital_extractor import extract_digital_page, is_page_scanned
from .docx_writer import write_docx_document
from .layout import build_page_blocks, ocr_boxes_to_lines
from .models import (
    BBox,
    ConversionResult,
    HeadingBlock,
    ImageBlock,
    ListBlock,
    PageIR,
    ParagraphBlock,
    TableBlock,
    TextAlignment,
)
from .ocr import BaseOCREngine, RapidOCREngine, create_ocr_engine
from .preprocess import extract_non_text_figures, preprocess_scanned_page
from .table_detector import detect_ruled_tables_in_image

ProgressCallback = Callable[[int, int, int, bool], None]


class PDFToDocxConverter:
    """Converts native digital, image-based/scanned, and mixed PDFs to editable DOCX."""

    def __init__(self, config: ConversionConfig | None = None) -> None:
        self.config = config or ConversionConfig()
        self._ocr_engine: BaseOCREngine | None = None
        self._fallback_rapid_engine: BaseOCREngine | None = None

    def _get_ocr_engine(self) -> BaseOCREngine:
        if self._ocr_engine is None:
            self._ocr_engine = create_ocr_engine(
                engine_type=self.config.ocr_engine,
                language=self.config.language,
            )
        return self._ocr_engine

    def _get_rapid_fallback(self) -> BaseOCREngine | None:
        if self._fallback_rapid_engine is None and RapidOCREngine.is_available():
            self._fallback_rapid_engine = RapidOCREngine()
        return self._fallback_rapid_engine

    def convert(
        self,
        input_pdf: str | Path,
        output_docx: str | Path | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> ConversionResult:
        input_path = Path(input_pdf).expanduser().resolve()
        if not input_path.exists():
            raise FileNotFoundError(f"Input PDF not found: {input_path}")

        if output_docx is None:
            out_path = input_path.with_suffix(".docx")
        else:
            out_path = Path(output_docx).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)

        doc = pymupdf.open(str(input_path))
        try:
            if doc.needs_pass:
                if not self.config.password or not doc.authenticate(self.config.password):
                    raise PermissionError(
                        f"PDF '{input_path.name}' is password-protected; supply a valid password."
                    )

            total_doc_pages = len(doc)
            if self.config.pages is not None:
                selected_indices = [
                    p - 1 for p in self.config.pages if 1 <= p <= total_doc_pages
                ]
            else:
                selected_indices = list(range(total_doc_pages))

            pages_ir: list[PageIR] = []
            digital_count = 0
            scanned_count = 0
            page_confidences: list[float] = []

            for step_idx, page_idx in enumerate(selected_indices, start=1):
                page = doc[page_idx]
                page_num = page_idx + 1

                if self.config.ocr_mode == "always":
                    use_ocr = True
                elif self.config.ocr_mode == "never":
                    use_ocr = False
                else:
                    use_ocr = is_page_scanned(page)

                if progress_callback is not None:
                    progress_callback(step_idx, len(selected_indices), page_num, use_ocr)

                if use_ocr:
                    page_ir = self._extract_scanned_page(page, page_num)
                    scanned_count += 1
                    if page_ir.ocr_confidence is not None:
                        page_confidences.append(page_ir.ocr_confidence)
                else:
                    page_ir = extract_digital_page(doc, page, page_num, self.config)
                    digital_count += 1

                pages_ir.append(page_ir)
        finally:
            doc.close()

        write_docx_document(pages_ir, str(out_path), self.config)

        # Aggregate conversion statistics
        tables_extracted = 0
        images_preserved = 0
        paragraphs_created = 0
        headings_created = 0
        lists_created = 0

        for p_ir in pages_ir:
            for blk in p_ir.blocks:
                if isinstance(blk, TableBlock):
                    tables_extracted += 1
                elif isinstance(blk, ImageBlock):
                    images_preserved += 1
                elif isinstance(blk, ParagraphBlock):
                    paragraphs_created += 1
                elif isinstance(blk, HeadingBlock):
                    headings_created += 1
                elif isinstance(blk, ListBlock):
                    lists_created += 1

        avg_conf = (
            round(sum(page_confidences) / len(page_confidences), 4)
            if page_confidences
            else None
        )
        engine_used = self._ocr_engine.name if self._ocr_engine is not None else None

        return ConversionResult(
            input_path=str(input_path),
            output_path=str(out_path),
            total_pages=len(pages_ir),
            digital_pages=digital_count,
            scanned_pages=scanned_count,
            tables_extracted=tables_extracted,
            images_preserved=images_preserved,
            paragraphs_created=paragraphs_created,
            headings_created=headings_created,
            lists_created=lists_created,
            average_ocr_confidence=avg_conf,
            ocr_engine_used=engine_used,
        )

    def _extract_scanned_page(self, page: pymupdf.Page, page_number: int) -> PageIR:
        rect = page.rect
        width_pt = float(rect.width)
        height_pt = float(rect.height)
        px_to_pt = 72.0 / float(self.config.dpi)

        pix = page.get_pixmap(dpi=self.config.dpi, alpha=False)
        color_rgb = (
            np.frombuffer(pix.samples, dtype=np.uint8)
            .reshape(pix.height, pix.width, 3)
            .copy()
        )

        prep = preprocess_scanned_page(
            color_rgb=color_rgb,
            deskew=self.config.deskew,
            normalize_illumination=self.config.normalize_illumination,
        )

        engine = self._get_ocr_engine()
        all_confs: list[float] = []

        # 1. Detect ruled/grid tables first and mask them out of the body OCR image
        tables: list[TableBlock] = []
        table_px_rects: list[tuple[int, int, int, int]] = []
        occupied_px_boxes: list[tuple[int, int, int, int]] = []

        if self.config.detect_tables:
            detected_tables = detect_ruled_tables_in_image(
                ocr_gray=prep.ocr_gray,
                ocr_engine=engine,
                px_to_pt=px_to_pt,
                default_font=self.config.default_font,
                default_font_size_pt=max(9.5, self.config.default_font_size_pt - 0.5),
                min_confidence=max(0.20, self.config.min_ocr_confidence - 0.05),
            )
            for dt in detected_tables:
                tables.append(dt.table_block)
                table_px_rects.append(dt.px_bbox)
                occupied_px_boxes.append(dt.px_bbox)
                all_confs.extend(dt.confidences)

        # 2. Run OCR on full preprocessed page and exclude words inside ruled tables
        raw_boxes = engine.recognize(prep.ocr_gray, min_confidence=self.config.min_ocr_confidence)

        # If primary engine was Tesseract in 'auto' mode and found nothing on a stylized image,
        # attempt neural RapidOCR fallback automatically
        if (
            not raw_boxes
            and not tables
            and self.config.ocr_engine == "auto"
            and engine.name != "rapidocr"
        ):
            rapid_fb = self._get_rapid_fallback()
            if rapid_fb is not None:
                raw_boxes = rapid_fb.recognize(
                    prep.ocr_gray, min_confidence=self.config.min_ocr_confidence
                )

        body_boxes = [
            b
            for b in raw_boxes
            if not any(
                (tx0 - 4) <= 0.5 * (b.x0 + b.x1) <= (tx1 + 4)
                and (ty0 - 4) <= 0.5 * (b.y0 + b.y1) <= (ty1 + 4)
                for tx0, ty0, tx1, ty1 in table_px_rects
            )
        ]

        for b in body_boxes:
            all_confs.append(b.confidence)
            occupied_px_boxes.append((int(b.x0), int(b.y0), int(b.x1), int(b.y1)))

        # 3. Preserve genuine non-text embedded figures/diagrams (never full-page background scans)
        images: list[ImageBlock] = []
        if self.config.preserve_figures:
            figures = extract_non_text_figures(
                color_rgb=prep.color_rgb,
                ocr_gray=prep.ocr_gray,
                occupied_px_boxes=occupied_px_boxes,
            )
            for (fx0, fy0, fx1, fy1), png_bytes in figures:
                fb = BBox(
                    fx0 * px_to_pt,
                    fy0 * px_to_pt,
                    fx1 * px_to_pt,
                    fy1 * px_to_pt,
                )
                images.append(
                    ImageBlock(
                        bbox=fb,
                        image_bytes=png_bytes,
                        width_pt=fb.width,
                        height_pt=fb.height,
                        ext="png",
                        alignment=TextAlignment.CENTER,
                    )
                )

        # 4. Reconstruct reading order, headings, lists, borderless tables, and flowing paragraphs
        lines = ocr_boxes_to_lines(
            boxes=body_boxes,
            px_to_pt=px_to_pt,
            page_width_pt=width_pt,
            default_font=self.config.default_font,
            default_font_size_pt=self.config.default_font_size_pt,
        )

        blocks, margins = build_page_blocks(
            lines=lines,
            tables=tables,
            images=images,
            page_width_pt=width_pt,
            page_height_pt=height_pt,
            detect_borderless_tables=self.config.detect_tables,
            default_font=self.config.default_font,
            default_font_size_pt=self.config.default_font_size_pt,
        )

        avg_conf = (sum(all_confs) / len(all_confs)) if all_confs else None

        return PageIR(
            page_number=page_number,
            width_pt=width_pt,
            height_pt=height_pt,
            margin_left=margins[0],
            margin_right=margins[1],
            margin_top=margins[2],
            margin_bottom=margins[3],
            is_scanned=True,
            blocks=blocks,
            ocr_confidence=avg_conf,
            skew_angle_deg=prep.skew_angle_deg,
        )


def convert_pdf_to_docx(
    input_pdf: str | Path,
    output_docx: str | Path | None = None,
    config: ConversionConfig | None = None,
    progress_callback: ProgressCallback | None = None,
) -> ConversionResult:
    """Convenience function to convert a PDF file (digital or image-based) into an editable DOCX."""
    converter = PDFToDocxConverter(config=config)
    return converter.convert(
        input_pdf=input_pdf,
        output_docx=output_docx,
        progress_callback=progress_callback,
    )
