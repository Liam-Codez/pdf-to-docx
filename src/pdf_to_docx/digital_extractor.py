"""Native digital PDF page classifier and styled span/table/image extractor."""

from __future__ import annotations

import re
import unicodedata

import pymupdf

from .config import ConversionConfig
from .layout import build_page_blocks
from .models import (
    BBox,
     ImageBlock,
    PageIR,
    TableBlock,
    TableCellData,
    TextAlignment,
    TextLine,
    TextSpan,
)

_SUBSET_PREFIX_RE = re.compile(r"^[A-Z]{6}\+")
_CID_RE = re.compile(r"\(cid:\d+\)")


def map_pdf_font_to_word(raw_font: str | None, default_font: str = "Calibri") -> str:
    """Strip PDF subset tags (e.g. 'BCDEEE+Arial-BoldMT') and map to clean Office font families."""
    if not raw_font:
        return default_font
    clean = _SUBSET_PREFIX_RE.sub("", raw_font).strip()
    low = clean.lower()

    if any(k in low for k in ("courier", "consolas", "menlo", "monaco", "mono", "typewriter")):
        return "Consolas"
    if "georgia" in low:
        return "Georgia"
    if "cambria" in low:
        return "Cambria"
    if "garamond" in low:
        return "Garamond"
    if any(k in low for k in ("times", "minion", "palatino", "book", "serif", "roman")):
        return "Times New Roman"
    if "verdana" in low:
        return "Verdana"
    if "tahoma" in low:
        return "Tahoma"
    if any(k in low for k in ("arial", "helvetica", "nimbus", "liberation sans")):
        return "Arial"
    if any(k in low for k in ("calibri", "segoe", "roboto", "inter", "open sans", "lato", "aptos")):
        return "Calibri"
    return default_font


def int_color_to_rgb(color_int: int | None) -> tuple[int, int, int] | None:
    if color_int is None:
        return None
    r = (color_int >> 16) & 0xFF
    g = (color_int >> 8) & 0xFF
    b = color_int & 0xFF
    # Near-black colors stay None so Word uses crisp automatic dark text
    if r < 35 and g < 35 and b < 35:
        return None
    return (r, g, b)


def is_page_scanned(page: pymupdf.Page) -> bool:
    """Determine whether a PDF page is image-based/scanned (or font-corrupted) and requires OCR."""
    rect = page.rect
    page_area = max(1.0, float(rect.width * rect.height))
    page_bbox = BBox(float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1))

    raw_text = page.get_text("text").strip()
    alpha_count = sum(1 for ch in raw_text if ch.isalnum())

    # Detect unmapped CID glyphs or replacement characters (garbled embedded font)
    cid_matches = len(_CID_RE.findall(raw_text))
    repl_count = raw_text.count("\ufffd")
    if len(raw_text) >= 10 and (repl_count + cid_matches * 5) / max(1, len(raw_text)) > 0.12:
        return True

    img_infos = page.get_image_info(xrefs=True)
    max_single_img_cov = 0.0
    total_img_cov = 0.0
    for info in img_infos:
        ib = BBox(*[float(v) for v in info["bbox"]])
        cov = ib.intersection_area(page_bbox) / page_area
        max_single_img_cov = max(max_single_img_cov, cov)
        total_img_cov += cov

    # Pure image/scanned page: virtually no digital text and contains raster image(s)
    if alpha_count < 15 and (len(img_infos) >= 1 or total_img_cov > 0.05):
        return True

    # Full-page raster scan with only a tiny digital stamp/watermark/footer
    if max_single_img_cov >= 0.62 and alpha_count < 45:
        return True

    return False


def extract_digital_page(
    doc: pymupdf.Document,
    page: pymupdf.Page,
    page_number: int,
    config: ConversionConfig,
) -> PageIR:
    """Extract tables, embedded figures, and rich styled text from a native digital PDF page."""
    rect = page.rect
    width_pt = float(rect.width)
    height_pt = float(rect.height)

    tables: list[TableBlock] = []
    if config.detect_tables:
        tables = _extract_digital_tables(page, config)

    images: list[ImageBlock] = []
    if config.preserve_figures:
        images = _extract_digital_images(doc, page, tables)

    lines = _extract_digital_lines(page, tables, config)

    blocks, margins = build_page_blocks(
        lines=lines,
        tables=tables,
        images=images,
        page_width_pt=width_pt,
        page_height_pt=height_pt,
        detect_borderless_tables=config.detect_tables,
        default_font=config.default_font,
        default_font_size_pt=config.default_font_size_pt,
    )

    return PageIR(
        page_number=page_number,
        width_pt=width_pt,
        height_pt=height_pt,
        margin_left=margins[0],
        margin_right=margins[1],
        margin_top=margins[2],
        margin_bottom=margins[3],
        is_scanned=False,
        blocks=blocks,
    )


def _extract_digital_tables(page: pymupdf.Page, config: ConversionConfig) -> list[TableBlock]:
    """Extract ruled/vector tables using PyMuPDF's TableFinder, cleaning sliver border columns."""
    try:
        finder = page.find_tables()
    except Exception:
        return []

    results: list[TableBlock] = []
    for tab in finder.tables:
        raw_grid = tab.extract()
        if not raw_grid or len(raw_grid) < 1:
            continue

        num_raw_rows = len(raw_grid)
        num_raw_cols = max((len(r) for r in raw_grid), default=0)
        if num_raw_cols < 2:
            continue

        # Measure column X bounds from tab.rows
        col_x0s: list[float] = []
        col_x1s: list[float] = []
        for c in range(num_raw_cols):
            c_boxes = [
                row_obj.cells[c]
                for row_obj in tab.rows
                if c < len(row_obj.cells) and row_obj.cells[c] is not None
            ]
            if c_boxes:
                col_x0s.append(min(float(b[0]) for b in c_boxes))
                col_x1s.append(max(float(b[2]) for b in c_boxes))
            else:
                col_x0s.append(0.0)
                col_x1s.append(0.0)

        # Filter out phantom < 8pt empty sliver columns produced along thick border strokes
        valid_cols: list[int] = []
        for c in range(num_raw_cols):
            col_w = col_x1s[c] - col_x0s[c]
            all_empty = all(
                not (raw_grid[r][c] or "").strip()
                for r in range(num_raw_rows)
                if c < len(raw_grid[r])
            )
            if col_w < 8.5 and all_empty:
                continue
            valid_cols.append(c)

        if len(valid_cols) < 2:
            continue

        # Filter out completely empty sliver rows
        valid_rows: list[int] = []
        for r in range(num_raw_rows):
            row_bbox = tab.rows[r].bbox
            row_h = float(row_bbox[3] - row_bbox[1])
            all_empty = all(
                not (raw_grid[r][c] or "").strip()
                for c in valid_cols
                if c < len(raw_grid[r])
            )
            if row_h < 6.0 and all_empty:
                continue
            valid_rows.append(r)

        if len(valid_rows) < 1:
            continue

        non_empty_count = 0
        cells_data: list[TableCellData] = []
        for new_r, orig_r in enumerate(valid_rows):
            is_header = new_r == 0 and len(valid_rows) >= 2
            c_ptr = 0
            while c_ptr < len(valid_cols):
                orig_c = valid_cols[c_ptr]
                raw_val = raw_grid[orig_r][orig_c] if orig_c < len(raw_grid[orig_r]) else ""

                # Detect horizontal merged cells (None in subsequent columns on same row)
                span = 1
                while c_ptr + span < len(valid_cols):
                    next_orig_c = valid_cols[c_ptr + span]
                    next_val = (
                        raw_grid[orig_r][next_orig_c]
                        if next_orig_c < len(raw_grid[orig_r])
                        else ""
                    )
                    next_cell_rect = (
                        tab.rows[orig_r].cells[next_orig_c]
                        if next_orig_c < len(tab.rows[orig_r].cells)
                        else None
                    )
                    curr_cell_rect = (
                        tab.rows[orig_r].cells[orig_c]
                        if orig_c < len(tab.rows[orig_r].cells)
                        else None
                    )
                    if next_val is None and (next_cell_rect is None or next_cell_rect == curr_cell_rect):
                        span += 1
                    else:
                        break

                clean_val = _clean_cell_string(raw_val or "")
                if clean_val:
                    non_empty_count += 1

                cell_rect = (
                    tab.rows[orig_r].cells[orig_c]
                    if orig_c < len(tab.rows[orig_r].cells) and tab.rows[orig_r].cells[orig_c]
                    else tab.bbox
                )
                cb = BBox(*[float(v) for v in cell_rect])
                spans = (
                    [
                        TextSpan(
                            text=clean_val,
                            bbox=cb,
                            font_name=config.default_font,
                            font_size=max(9.5, config.default_font_size_pt - 0.5),
                            bold=is_header,
                        )
                    ]
                    if clean_val
                    else []
                )
                align = (
                    TextAlignment.RIGHT
                    if (c_ptr > 0 and _is_numeric_cell(clean_val))
                    else TextAlignment.LEFT
                )
                cells_data.append(
                    TableCellData(
                        row=new_r,
                        col=c_ptr,
                        row_span=1,
                        col_span=span,
                        spans=spans,
                        is_header=is_header,
                        alignment=align,
                    )
                )
                c_ptr += span

        if non_empty_count < 2:
            continue

        col_widths = [max(20.0, col_x1s[c] - col_x0s[c]) for c in valid_cols]
        tb = BBox(*[float(v) for v in tab.bbox])
        results.append(
            TableBlock(
                bbox=tb,
                num_rows=len(valid_rows),
                num_cols=len(valid_cols),
                col_widths=col_widths,
                cells=cells_data,
                has_borders=True,
            )
        )

    results.sort(key=lambda t: (t.bbox.y0, t.bbox.x0))
    return results


def _clean_cell_string(val: str) -> str:
    txt = unicodedata.normalize("NFKC", val)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.splitlines()]
    lines = [ln for ln in lines if ln]
    return " ".join(lines)


def _is_numeric_cell(txt: str) -> bool:
    s = txt.strip().replace(",", "").replace("$", "").replace("%", "").replace("-", "").replace(".", "")
    return len(s) > 0 and s.isdigit()


def _extract_digital_images(
    doc: pymupdf.Document,
    page: pymupdf.Page,
    tables: list[TableBlock],
) -> list[ImageBlock]:
    rect = page.rect
    page_area = max(1.0, float(rect.width * rect.height))
    page_bbox = BBox(float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1))
    table_boxes = [t.bbox.expanded(2.0) for t in tables]

    images: list[ImageBlock] = []
    seen_xref_rects: set[tuple[int, int, int, int, int]] = set()

    for info in page.get_image_info(xrefs=True):
        xref = int(info.get("xref", 0))
        if xref <= 0:
            continue
        ib = BBox(*[float(v) for v in info["bbox"]])
        clipped = BBox(
            max(page_bbox.x0, ib.x0),
            max(page_bbox.y0, ib.y0),
            min(page_bbox.x1, ib.x1),
            min(page_bbox.y1, ib.y1),
        )
        if clipped.width < 18.0 or clipped.height < 18.0:
            continue
        # Skip full-page decorative backgrounds behind digital text
        if clipped.area > 0.78 * page_area:
            continue
        if any(clipped.overlap_ratio(tb) > 0.5 for tb in table_boxes):
            continue

        dedup_key = (
            xref,
            int(round(clipped.x0)),
            int(round(clipped.y0)),
            int(round(clipped.x1)),
            int(round(clipped.y1)),
        )
        if dedup_key in seen_xref_rects:
            continue
        seen_xref_rects.add(dedup_key)

        try:
            pix = pymupdf.Pixmap(doc, xref)
            if pix.n - pix.alpha > 3:
                pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
            png_bytes = pix.tobytes("png")
        except Exception:
            continue

        images.append(
            ImageBlock(
                bbox=clipped,
                image_bytes=png_bytes,
                width_pt=clipped.width,
                height_pt=clipped.height,
                ext="png",
                alignment=TextAlignment.CENTER,
            )
        )

    images.sort(key=lambda im: (im.bbox.y0, im.bbox.x0))
    return images


def _extract_digital_lines(
    page: pymupdf.Page,
    tables: list[TableBlock],
    config: ConversionConfig,
) -> list[TextLine]:
    table_boxes = [t.bbox.expanded(2.0) for t in tables]
    text_dict = page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)

    raw_lines: list[TextLine] = []
    for block in text_dict.get("blocks", []):
        if block.get("type") != 0:
            continue
        for ln in block.get("lines", []):
            # Skip vertical / 90-degree watermark text lines only if strongly vertical;
            # horizontal lines have dir ~= (1, 0)
            direction = ln.get("dir", (1.0, 0.0))
            if abs(float(direction[0])) < 0.5:
                continue

            spans_out: list[TextSpan] = []
            for sp in ln.get("spans", []):
                raw_txt = sp.get("text", "")
                txt = unicodedata.normalize("NFKC", raw_txt).replace("\xad", "")
                if not txt.strip():
                    continue
                sb = BBox(*[float(v) for v in sp["bbox"]])
                if any(sb.overlap_ratio(tb) >= 0.50 for tb in table_boxes):
                    continue

                flags = int(sp.get("flags", 0))
                raw_font = str(sp.get("font", ""))
                font_low = raw_font.lower()
                is_bold = bool(flags & 16) or any(
                    w in font_low for w in ("bold", "semibold", "demibold", "black", "heavy")
                )
                is_italic = bool(flags & 2) or any(w in font_low for w in ("italic", "oblique"))
                size_pt = round(float(sp.get("size", config.default_font_size_pt)) * 2.0) / 2.0

                spans_out.append(
                    TextSpan(
                        text=txt,
                        bbox=sb,
                        font_name=map_pdf_font_to_word(raw_font, config.default_font),
                        font_size=max(6.5, size_pt),
                        bold=is_bold,
                        italic=is_italic,
                        underline=False,
                        color_rgb=int_color_to_rgb(sp.get("color")),
                        confidence=1.0,
                    )
                )

            if spans_out:
                spans_out.sort(key=lambda s: s.bbox.x0)
                raw_lines.append(
                    TextLine(
                        spans=spans_out,
                        bbox=BBox.union_all([s.bbox for s in spans_out]),
                    )
                )

    # Merge co-linear horizontal lines within the same column (some PDFs emit two separate
    # line dicts at identical Y for bold + normal fragments)
    raw_lines.sort(key=lambda l: (l.bbox.cy, l.bbox.x0))
    merged_lines: list[TextLine] = []
    for ln in raw_lines:
        if merged_lines:
            prev = merged_lines[-1]
            min_h = max(5.0, min(prev.bbox.height, ln.bbox.height))
            horiz_overlap = min(prev.bbox.x1, ln.bbox.x1) - max(prev.bbox.x0, ln.bbox.x0)
            if abs(ln.bbox.cy - prev.bbox.cy) <= 0.40 * min_h and horiz_overlap < 2.0:
                combined = sorted([*prev.spans, *ln.spans], key=lambda s: s.bbox.x0)
                merged_lines[-1] = TextLine(
                    spans=combined,
                    bbox=BBox.union_all([s.bbox for s in combined]),
                )
                continue
        merged_lines.append(ln)

    merged_lines.sort(key=lambda l: (l.bbox.y0, l.bbox.x0))
    return merged_lines
