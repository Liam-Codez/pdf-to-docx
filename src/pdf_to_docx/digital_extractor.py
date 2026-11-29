"""Native digital PDF page classifier and styled span/table/image extractor."""

from __future__ import annotations

import logging
import re
import unicodedata

import pymupdf

from .config import ConversionConfig
from .layout import build_page_blocks, order_lines_reading_order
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

logger = logging.getLogger(__name__)

_SUBSET_PREFIX_RE = re.compile(r"^[A-Z]{6}\+")
_CID_RE = re.compile(r"\(cid:\d+\)")

#: Minimum fraction of a page that must carry real text before a page is treated as digital
#: even when it is dominated by a large image (covers, posters, brochures).
_MIN_DIGITAL_TEXT_AREA_RATIO = 0.004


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


def _unrotated_page_size(page: pymupdf.Page) -> tuple[float, float]:
    """Return the page size in the coordinate system PyMuPDF uses for text and images.

    ``page.rect`` is the *rotated* (as-displayed) rectangle, while ``get_text`` and
    ``get_image_info`` report coordinates in the unrotated page space. Using the rotated
    size would place every element wrongly on ``/Rotate 90``/``270`` pages, so the output
    page is normalized to the unrotated orientation (the document is effectively
    "de-rotated", which is what you want when editing it in Word).
    """
    rect = page.rect
    if int(page.rotation) % 180 == 0:
        return float(rect.width), float(rect.height)
    return float(rect.height), float(rect.width)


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

    # Measure how much of the page carries a real text layer. A designed digital page
    # (cover, brochure, poster) has a large image but its text is still spread over the page,
    # whereas a scan only carries a small digital stamp/watermark.
    text_area = 0.0
    for block in page.get_text("blocks"):
        bb = BBox(*[float(v) for v in block[:4]])
        text_area += bb.intersection_area(page_bbox)
    text_area_ratio = text_area / page_area

    if alpha_count < 8:
        return bool(img_infos) and total_img_cov > 0.03

    if text_area_ratio >= _MIN_DIGITAL_TEXT_AREA_RATIO:
        return False

    # Almost no real text area: treat as a scan if a raster dominates the page.
    return max_single_img_cov >= 0.45 or total_img_cov >= 0.55


def extract_digital_page(
    doc: pymupdf.Document,
    page: pymupdf.Page,
    page_number: int,
    config: ConversionConfig,
) -> PageIR:
    """Extract tables, embedded figures, and rich styled text from a native digital PDF page."""
    width_pt, height_pt = _unrotated_page_size(page)

    tables: list[TableBlock] = []
    if config.detect_tables:
        tables = _extract_digital_tables(page, config)

    images: list[ImageBlock] = []
    if config.preserve_figures:
        images = _extract_digital_images(doc, page, tables)

    lines = _extract_digital_lines(page, tables, config, width_pt)
    lines = order_lines_reading_order(lines, width_pt)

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
        text_lines=lines,
    )


def _horizontal_rules(page: pymupdf.Page) -> list[tuple[float, float, float]]:
    """Collect horizontal vector rules as ``(y, x0, x1)`` tuples."""
    rules: list[tuple[float, float, float]] = []
    try:
        drawings = page.get_drawings()
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Could not read page drawings: %s", exc)
        return rules
    for drawing in drawings:
        for item in drawing.get("items", []):
            if item[0] == "l":
                p1, p2 = item[1], item[2]
                if abs(p1.y - p2.y) <= 0.6:
                    rules.append((0.5 * (p1.y + p2.y), min(p1.x, p2.x), max(p1.x, p2.x)))
            elif item[0] == "re":
                r = item[1]
                rules.append((r.y0, r.x0, r.x1))
                rules.append((r.y1, r.x0, r.x1))
    return rules


def _rule_covers(rules: list[tuple[float, float, float]], y: float, x0: float, x1: float) -> bool:
    width = max(0.5, x1 - x0)
    for ry, rx0, rx1 in rules:
        if abs(ry - y) > 1.5:
            continue
        overlap = min(rx1, x1) - max(rx0, x0)
        if overlap >= 0.9 * width:
            return True
    return False


def _extract_digital_tables(page: pymupdf.Page, config: ConversionConfig) -> list[TableBlock]:
    """Extract ruled/vector tables using PyMuPDF's TableFinder, cleaning sliver border columns."""
    try:
        finder = page.find_tables()
    except Exception as exc:  # pragma: no cover - PyMuPDF version dependent
        logger.warning("Table detection failed on page %s: %s", page.number + 1, exc)
        return []

    rules = _horizontal_rules(page)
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

        def cell_value(row_idx: int, col_idx: int, grid: list[list[str]] = raw_grid) -> str:
            row = grid[row_idx]
            if col_idx >= len(row):
                return ""
            return row[col_idx] or ""

        skipped: dict[tuple[int, int], int] = {}
        non_empty_count = 0
        cells_data: list[TableCellData] = []
        for new_r, orig_r in enumerate(valid_rows):
            is_header = new_r == 0 and len(valid_rows) >= 2
            c_ptr = 0
            while c_ptr < len(valid_cols):
                if (new_r, c_ptr) in skipped:
                    c_ptr += skipped[(new_r, c_ptr)]
                    continue

                orig_c = valid_cols[c_ptr]
                raw_val = cell_value(orig_r, orig_c)

                # Detect horizontal merged cells (None in subsequent columns on same row)
                span = 1
                while c_ptr + span < len(valid_cols):
                    next_orig_c = valid_cols[c_ptr + span]
                    next_val = raw_grid[orig_r][next_orig_c] if next_orig_c < len(raw_grid[orig_r]) else None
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

                clean_val = _clean_cell_string(raw_val)

                # Detect vertical merges: no horizontal rule on the row boundary and exactly one
                # of the two rows carries the text (a vertically spanned cell stores its content
                # in a single row, either the first or the last one).
                row_span = 1
                if rules and span <= len(valid_cols) - c_ptr:
                    cell_x0 = col_x0s[valid_cols[c_ptr]]
                    cell_x1 = col_x1s[valid_cols[c_ptr + span - 1]]
                    while new_r + row_span < len(valid_rows):
                        lower_orig = valid_rows[new_r + row_span]
                        boundary_y = float(tab.rows[lower_orig].bbox[1])
                        if _rule_covers(rules, boundary_y, cell_x0, cell_x1):
                            break
                        lower_text = _clean_cell_string(
                            " ".join(
                                cell_value(lower_orig, valid_cols[c_ptr + k]) for k in range(span)
                            )
                        )
                        if clean_val and lower_text:
                            break
                        if lower_text and not clean_val:
                            clean_val = lower_text
                        skipped[(new_r + row_span, c_ptr)] = span
                        row_span += 1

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
                        row_span=row_span,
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
                has_borders=bool(rules),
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
            png_bytes = _extract_png_with_alpha(doc, xref)
        except Exception as exc:  # pragma: no cover - corrupt/unusual image streams
            logger.warning(
                "Skipping image xref=%s on page %s: %s", xref, page.number + 1, exc
            )
            continue
        if not png_bytes:
            continue

        placed = clipped
        images.append(
            ImageBlock(
                bbox=placed,
                image_bytes=png_bytes,
                width_pt=placed.width,
                height_pt=placed.height,
                ext="png",
                alignment=TextAlignment.CENTER,
            )
        )

    images.sort(key=lambda im: (im.bbox.y0, im.bbox.x0))
    return images


def _extract_png_with_alpha(doc: pymupdf.Document, xref: int) -> bytes:
    """Extract an image as PNG, preserving its soft mask (transparency).

    ``pymupdf.Pixmap(doc, xref)`` returns the raw image without its ``/SMask``, which turns
    transparent logos and icons into solid black rectangles. Applying the mask keeps them
    looking like they do in the PDF.
    """
    pix = pymupdf.Pixmap(doc, xref)
    try:
        smask_xref = doc.xref_get_key(xref, "SMask")
        if smask_xref[0] == "xref":
            mask = pymupdf.Pixmap(doc, int(smask_xref[1].split()[0]))
            if mask.n != 1:
                mask = pymupdf.Pixmap(pymupdf.csGRAY, mask)
            pix = pymupdf.Pixmap(pix, mask)
    except Exception:  # pragma: no cover - malformed mask
        logger.debug("Could not apply soft mask for xref=%s", xref)
    if pix.n - pix.alpha > 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    return pix.tobytes("png")


def _detect_span_gutter(spans: list[TextSpan], page_width_pt: float) -> float | None:
    """Find a vertical gutter separating two text columns, if one exists.

    PyMuPDF often reports the text of two parallel columns as a *single* line, so the gutter
    has to be recovered from span geometry before the line can be split.
    """
    if len(spans) < 12 or page_width_pt <= 100:
        return None

    best: float | None = None
    best_score = 0
    for step in range(30, 71):
        gx = (step / 100.0) * page_width_pt
        left = right = crossing = 0
        for sp in spans:
            if sp.bbox.x0 < gx - 2.0 and sp.bbox.x1 > gx + 2.0:
                crossing += 1
            elif sp.bbox.x1 <= gx + 2.0:
                left += 1
            else:
                right += 1
        if left < 5 or right < 5:
            continue
        if crossing > max(2, int(0.05 * len(spans))):
            continue
        score = min(left, right)
        if score > best_score:
            best_score = score
            best = gx
    return best


def _split_lines_at_gutter(lines: list[TextLine], gutter: float) -> list[TextLine]:
    """Split lines whose spans fall on both sides of ``gutter`` into one line per column."""
    out: list[TextLine] = []
    for line in lines:
        left_spans: list[TextSpan] = []
        right_spans: list[TextSpan] = []
        for sp in line.spans:
            if sp.bbox.x0 < gutter - 2.0 and sp.bbox.x1 > gutter + 2.0:
                # A single span crossing the gutter is genuine full-width content (e.g. a title)
                left_spans = []
                right_spans = []
                break
            if sp.bbox.cx <= gutter:
                left_spans.append(sp)
            else:
                right_spans.append(sp)
        if not left_spans or not right_spans:
            out.append(line)
            continue
        for group in (left_spans, right_spans):
            out.append(
                TextLine(
                    spans=group,
                    bbox=BBox.union_all([s.bbox for s in group]),
                )
            )
    return out


def _extract_digital_lines(
    page: pymupdf.Page,
    tables: list[TableBlock],
    config: ConversionConfig,
    page_width_pt: float = 0.0,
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

    gutter: float | None = None
    if page_width_pt > 0:
        gutter = _detect_span_gutter([sp for ln in raw_lines for sp in ln.spans], page_width_pt)
        if gutter is not None:
            raw_lines = _split_lines_at_gutter(raw_lines, gutter)

    # Merge co-linear horizontal fragments emitted as separate line dicts (e.g. a bold word
    # followed by a normal word at the same baseline). Fragments must be genuinely adjacent:
    # merging distant segments would fuse parallel columns into a single line.
    raw_lines.sort(key=lambda ln: (ln.bbox.cy, ln.bbox.x0))
    merged_lines: list[TextLine] = []
    for ln in raw_lines:
        if merged_lines:
            prev = merged_lines[-1]
            min_h = max(5.0, min(prev.bbox.height, ln.bbox.height))
            gap = ln.bbox.x0 - prev.bbox.x1
            separated_by_gutter = (
                gutter is not None and prev.bbox.x1 <= gutter + 1.0 and ln.bbox.x0 >= gutter - 1.0
            )
            if (
                abs(ln.bbox.cy - prev.bbox.cy) <= 0.40 * min_h
                and gap <= max(1.5, 0.75 * min_h)
                and not separated_by_gutter
            ):
                combined = sorted([*prev.spans, *ln.spans], key=lambda s: s.bbox.x0)
                merged_lines[-1] = TextLine(
                    spans=combined,
                    bbox=BBox.union_all([s.bbox for s in combined]),
                )
                continue
        merged_lines.append(ln)

    merged_lines.sort(key=lambda ln: (ln.bbox.y0, ln.bbox.x0))
    return merged_lines
