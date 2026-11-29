"""Layout analysis, reading-order reconstruction, and paragraph/heading/list assembly."""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass

from .models import (
    BBox,
    Block,
    HeadingBlock,
    ImageBlock,
    ListBlock,
    ListItem,
    PageIR,
    ParagraphBlock,
    TableBlock,
    TextAlignment,
    TextLine,
    TextSpan,
)
from .ocr import OCRBox
from .table_detector import split_lines_and_borderless_tables

_X_HEIGHT_ONLY_RE = re.compile(r"^[acemnorsuvwxz\.,;:\-\'\"\s]+$")

_BULLET_PREFIX_RE = re.compile(r"^([•●○▪▫■□‣⁃·⋅°¢\*]|[\-–—](?=\s))\s+(.*)$")
_ORDERED_PREFIX_RE = re.compile(
    r"^((?:\d{1,3}|[a-zA-Z]|[ivxIVX]{1,4})[\.\)]|\((?:\d{1,3}|[a-zA-Z])\))\s+(.*)$"
)
_NUMBERED_HEADING_RE = re.compile(r"^(?:section\s+|chapter\s+)?\d+(?:\.\d+){0,2}\s+[A-Z]", re.IGNORECASE)

_KEEP_HYPHEN_PREFIXES = {
    "self",
    "non",
    "pre",
    "post",
    "anti",
    "co",
    "re",
    "sub",
    "inter",
    "intra",
    "multi",
    "cross",
    "well",
    "high",
    "low",
    "open",
    "full",
    "real",
    "end",
    "user",
    "long",
    "short",
    "state",
    "data",
    "cloud",
    "zero",
    "two",
    "three",
    "four",
    "five",
}


def estimate_line_visual_height(spans: list[TextSpan]) -> float:
    """Estimate cap/ascender-normalized visual height of a line in points."""
    if not spans:
        return 11.0
    heights: list[float] = []
    for sp in spans:
        txt = sp.text.strip()
        if not txt:
            continue
        h = sp.bbox.height
        if _X_HEIGHT_ONLY_RE.match(txt):
            h *= 1.32
        heights.append(h)
    if not heights:
        return 11.0
    heights.sort()
    idx = min(len(heights) - 1, int(0.75 * len(heights)))
    return heights[idx]


def ocr_boxes_to_lines(
    boxes: list[OCRBox],
    px_to_pt: float,
    page_width_pt: float,
    default_font: str = "Calibri",
    default_font_size_pt: float = 11.0,
) -> list[TextLine]:
    """Convert pixel-space OCR word boxes into ordered PDF-point TextLines, respecting columns."""
    if not boxes:
        return []

    spans: list[TextSpan] = []
    for b in boxes:
        txt = b.text.strip()
        if not txt:
            continue
        bbox_pt = BBox(
            b.x0 * px_to_pt,
            b.y0 * px_to_pt,
            b.x1 * px_to_pt,
            b.y1 * px_to_pt,
        )
        spans.append(
            TextSpan(
                text=txt,
                bbox=bbox_pt,
                font_name=default_font,
                font_size=None,
                bold=False,
                italic=False,
                confidence=b.confidence,
            )
        )

    if not spans:
        return []

    # Step 1: Group nearby words on the same horizontal baseline into local phrase segments
    segments = _group_spans_into_phrase_segments(spans)

    # Step 2: Order segments (handles 1-column + full-width headers + 2-column body layouts)
    ordered_column_groups = _partition_columns(segments, page_width_pt)

    # Step 3: Within each column group, assemble co-linear segments into TextLines
    all_lines: list[TextLine] = []
    for seg_group in ordered_column_groups:
        col_lines = _group_segments_into_lines(seg_group)
        all_lines.extend(col_lines)

    # Step 4: Normalize OCR font sizes cleanly against page median body height
    _assign_ocr_font_sizes(all_lines, default_font_size_pt=default_font_size_pt)
    return all_lines


def _group_spans_into_phrase_segments(spans: list[TextSpan]) -> list[list[TextSpan]]:
    """Group horizontally adjacent words on the same baseline (gap <= 1.9 * height)."""
    sorted_spans = sorted(spans, key=lambda s: (s.bbox.cy, s.bbox.x0))
    row_clusters: list[list[TextSpan]] = []

    for sp in sorted_spans:
        placed = False
        for cluster in reversed(row_clusters[-8:]):
            c_cy = sum(x.bbox.cy for x in cluster) / len(cluster)
            c_h = max(4.0, sum(x.bbox.height for x in cluster) / len(cluster))
            min_h = max(4.0, min(c_h, sp.bbox.height))
            if abs(sp.bbox.cy - c_cy) <= 0.48 * min_h:
                cluster.append(sp)
                placed = True
                break
        if not placed:
            row_clusters.append([sp])

    segments: list[list[TextSpan]] = []
    for cluster in row_clusters:
        cluster.sort(key=lambda s: s.bbox.x0)
        curr_seg = [cluster[0]]
        for sp in cluster[1:]:
            prev = curr_seg[-1]
            gap = sp.bbox.x0 - prev.bbox.x1
            avg_h = max(6.0, 0.5 * (prev.bbox.height + sp.bbox.height))
            if gap <= 1.9 * avg_h:
                curr_seg.append(sp)
            else:
                segments.append(curr_seg)
                curr_seg = [sp]
        segments.append(curr_seg)

    segments.sort(key=lambda sg: (min(s.bbox.y0 for s in sg), sg[0].bbox.x0))
    return segments


def _partition_columns(
    segments: list[list[TextSpan]],
    page_width_pt: float,
) -> list[list[list[TextSpan]]]:
    """Detect two-column prose bands and emit reading-order groups."""
    if len(segments) < 10 or page_width_pt <= 100:
        return [segments]

    seg_boxes = [BBox.union_all([s.bbox for s in sg]) for sg in segments]

    # Test candidate vertical gutter X positions across the middle of the page
    best_gutter_x: float | None = None
    best_score = 0

    for frac in [i / 100.0 for i in range(40, 61, 2)]:
        gx = frac * page_width_pt
        crossing = 0
        left_prose = 0
        right_prose = 0
        for box, sg in zip(seg_boxes, segments, strict=False):
            if box.x0 < gx - 6.0 and box.x1 > gx + 6.0:
                # Ignore full-width top/bottom titles when checking body columns
                if box.width < 0.68 * page_width_pt:
                    crossing += 1
            elif box.x1 <= gx + 6.0 and box.width >= 0.20 * page_width_pt and len(sg) >= 3:
                left_prose += 1
            elif box.x0 >= gx - 6.0 and box.width >= 0.20 * page_width_pt and len(sg) >= 3:
                right_prose += 1

        if crossing == 0 and left_prose >= 5 and right_prose >= 5:
            score = min(left_prose, right_prose)
            if score > best_score:
                best_score = score
                best_gutter_x = gx

    if best_gutter_x is None:
        return [segments]

    # Partition into full-width bands vs two-column bands in vertical order
    groups: list[list[list[TextSpan]]] = []
    col_left: list[list[TextSpan]] = []
    col_right: list[list[TextSpan]] = []

    def flush_cols() -> None:
        if col_left:
            groups.append(list(col_left))
            col_left.clear()
        if col_right:
            groups.append(list(col_right))
            col_right.clear()

    for box, sg in zip(seg_boxes, segments, strict=False):
        if box.x0 < best_gutter_x - 6.0 and box.x1 > best_gutter_x + 6.0:
            flush_cols()
            groups.append([sg])
        elif box.cx <= best_gutter_x:
            col_left.append(sg)
        else:
            col_right.append(sg)

    flush_cols()
    return groups


def _group_segments_into_lines(segments: list[list[TextSpan]]) -> list[TextLine]:
    """Merge co-linear segments within a single column/region into TextLines."""
    if not segments:
        return []
    seg_with_box = [(BBox.union_all([s.bbox for s in sg]), sg) for sg in segments]
    seg_with_box.sort(key=lambda item: (item[0].cy, item[0].x0))

    line_groups: list[list[tuple[BBox, list[TextSpan]]]] = []
    for box, sg in seg_with_box:
        placed = False
        for grp in reversed(line_groups[-6:]):
            g_cy = sum(b.cy for b, _ in grp) / len(grp)
            g_h = max(5.0, sum(b.height for b, _ in grp) / len(grp))
            min_h = max(5.0, min(g_h, box.height))
            # Check vertical alignment and no horizontal overlap
            horiz_overlap = any(
                min(b.x1, box.x1) - max(b.x0, box.x0) > 0.25 * min(b.width, box.width)
                for b, _ in grp
            )
            if abs(box.cy - g_cy) <= 0.45 * min_h and not horiz_overlap:
                grp.append((box, sg))
                placed = True
                break
        if not placed:
            line_groups.append([(box, sg)])

    lines: list[TextLine] = []
    for grp in line_groups:
        grp.sort(key=lambda item: item[0].x0)
        line_spans: list[TextSpan] = []
        for _, sg in grp:
            line_spans.extend(sg)
        line_spans.sort(key=lambda s: s.bbox.x0)
        lines.append(TextLine(spans=line_spans, bbox=BBox.union_all([s.bbox for s in line_spans])))

    lines.sort(key=lambda ln: (ln.bbox.y0, ln.bbox.x0))
    return lines


def _assign_ocr_font_sizes(lines: list[TextLine], default_font_size_pt: float = 11.0) -> None:
    """Calibrate OCR visual line heights to clean typographic point sizes."""
    if not lines:
        return

    vis_heights = [estimate_line_visual_height(ln.spans) for ln in lines]
    # Body height is estimated from lines with >= 20 characters (falls back to all lines)
    body_candidates = [
        h for ln, h in zip(lines, vis_heights, strict=True) if len(ln.text) >= 20
    ]
    if not body_candidates:
        body_candidates = vis_heights
    median_h = statistics.median(body_candidates)
    if median_h <= 1.0:
        median_h = 10.0

    for ln, vh in zip(lines, vis_heights, strict=True):
        ratio = vh / median_h
        if ratio >= 1.65:
            snapped = round(default_font_size_pt * min(2.0, ratio) * 2.0) / 2.0
            is_bold = True
        elif ratio >= 1.32:
            snapped = round(default_font_size_pt * ratio * 2.0) / 2.0
            is_bold = True
        elif ratio >= 1.17 and len(ln.text) <= 90:
            snapped = round(default_font_size_pt * 1.18 * 2.0) / 2.0
            is_bold = True
        elif ratio <= 0.78:
            snapped = max(8.5, round(default_font_size_pt * 0.85 * 2.0) / 2.0)
            is_bold = False
        else:
            snapped = default_font_size_pt
            is_bold = False

        for sp in ln.spans:
            sp.font_size = snapped
            if is_bold:
                sp.bold = True


def build_page_blocks(
    lines: list[TextLine],
    tables: list[TableBlock],
    images: list[ImageBlock],
    page_width_pt: float,
    page_height_pt: float,
    detect_borderless_tables: bool = True,
    default_font: str = "Calibri",
    default_font_size_pt: float = 11.0,
) -> tuple[list[Block], tuple[float, float, float, float]]:
    """Assemble visual lines, ruled tables, and figures into clean flowing Word blocks.

    Returns ``(ordered_blocks, (margin_left, margin_right, margin_top, margin_bottom))``.
    """
    # Filter out any residual lines overlapping ruled tables
    expanded_tables = [t.bbox.expanded(2.5) for t in tables]
    clean_lines = [
        ln
        for ln in lines
        if ln.text and not any(ln.bbox.overlap_ratio(tb) >= 0.45 for tb in expanded_tables)
    ]

    margins = _estimate_page_margins(clean_lines, tables, images, page_width_pt, page_height_pt)
    margin_left, margin_right, _, _ = margins
    content_left = margin_left
    content_right = page_width_pt - margin_right
    content_width = max(100.0, content_right - content_left)

    # Compute median body font size and visual line height
    if clean_lines:
        body_sizes = [ln.dominant_font_size for ln in clean_lines if len(ln.text) >= 20]
        if not body_sizes:
            body_sizes = [ln.dominant_font_size for ln in clean_lines]
        median_font_size = statistics.median(body_sizes)

        body_heights = [ln.bbox.height for ln in clean_lines if len(ln.text) >= 20]
        if not body_heights:
            body_heights = [ln.bbox.height for ln in clean_lines]
        median_line_h = max(8.0, statistics.median(body_heights))
    else:
        median_font_size = default_font_size_pt
        median_line_h = default_font_size_pt

    # Interleave tables/figures into the reading-ordered line sequence. A global sort by
    # (y, x) would re-scramble multi-column pages, so the line order is preserved and any
    # obstacle (table/figure) above the next line is emitted at that point.
    fixed_obstacles: list[Block] = [*tables, *images]
    fixed_obstacles.sort(key=lambda b: (b.bbox.cy, b.bbox.x0))

    all_blocks: list[Block] = []
    run_buf: list[TextLine] = []
    obs_idx = 0

    def emit_run() -> None:
        if not run_buf:
            return
        if detect_borderless_tables and len(run_buf) >= 3:
            mixed = split_lines_and_borderless_tables(
                list(run_buf),
                median_height=median_line_h,
                default_font=default_font,
                default_font_size_pt=max(9.5, default_font_size_pt - 0.5),
            )
        else:
            mixed = list(run_buf)

        sub_run: list[TextLine] = []
        for item in mixed:
            if isinstance(item, TableBlock):
                if sub_run:
                    all_blocks.extend(
                        _lines_to_semantic_blocks(
                            sub_run,
                            median_font_size=median_font_size,
                            median_line_h=median_line_h,
                            content_left=content_left,
                            content_right=content_right,
                            content_width=content_width,
                            default_font=default_font,
                            default_font_size_pt=default_font_size_pt,
                        )
                    )
                    sub_run = []
                all_blocks.append(item)
            else:
                sub_run.append(item)
        if sub_run:
            all_blocks.extend(
                _lines_to_semantic_blocks(
                    sub_run,
                    median_font_size=median_font_size,
                    median_line_h=median_line_h,
                    content_left=content_left,
                    content_right=content_right,
                    content_width=content_width,
                    default_font=default_font,
                    default_font_size_pt=default_font_size_pt,
                )
            )
        run_buf.clear()

    for ln in clean_lines:
        while obs_idx < len(fixed_obstacles) and fixed_obstacles[obs_idx].bbox.cy <= ln.bbox.y0 + 2.0:
            emit_run()
            all_blocks.append(fixed_obstacles[obs_idx])
            obs_idx += 1
        run_buf.append(ln)
    emit_run()
    while obs_idx < len(fixed_obstacles):
        all_blocks.append(fixed_obstacles[obs_idx])
        obs_idx += 1

    return all_blocks, margins


def _slice_lines_around_obstacles(
    lines: list[TextLine],
    obstacles: list[Block],
) -> list[list[TextLine]]:
    if not lines:
        return []
    if not obstacles:
        return [lines]

    slices: list[list[TextLine]] = []
    curr: list[TextLine] = []

    for prev_idx, ln in enumerate(lines):
        if prev_idx > 0 and curr:
            prev_y1 = curr[-1].bbox.y1
            curr_y0 = ln.bbox.y0
            interrupted = any(
                obs.bbox.cy >= prev_y1 - 2.0 and obs.bbox.cy <= curr_y0 + 2.0
                for obs in obstacles
            )
            if interrupted:
                slices.append(curr)
                curr = []
        curr.append(ln)

    if curr:
        slices.append(curr)
    return slices


def _estimate_page_margins(
    lines: list[TextLine],
    tables: list[TableBlock],
    images: list[ImageBlock],
    page_width_pt: float,
    page_height_pt: float,
) -> tuple[float, float, float, float]:
    boxes: list[BBox] = [ln.bbox for ln in lines] + [t.bbox for t in tables] + [im.bbox for im in images]
    if not boxes:
        return (54.0, 54.0, 54.0, 54.0)

    min_x0 = min(b.x0 for b in boxes)
    max_x1 = max(b.x1 for b in boxes)
    min_y0 = min(b.y0 for b in boxes)
    max_y1 = max(b.y1 for b in boxes)

    # Clamp margins to comfortable editable bounds [36pt (0.5"), 80pt (1.1")]
    m_left = min(80.0, max(36.0, min_x0))
    m_right = min(80.0, max(36.0, page_width_pt - max_x1))
    m_top = min(80.0, max(36.0, min_y0))
    m_bottom = min(80.0, max(36.0, page_height_pt - max_y1))
    return (m_left, m_right, m_top, m_bottom)


def _classify_heading_level(
    line: TextLine,
    prev_gap: float | None,
    next_gap: float | None,
    median_font_size: float,
    median_line_h: float,
) -> int | None:
    """Return heading level (1, 2, or 3) if the line is a semantic heading, else None."""
    txt = line.text.strip()
    if not txt or len(txt) > 130:
        return None
    # List items are not headings
    if _BULLET_PREFIX_RE.match(txt):
        return None
    if _ORDERED_PREFIX_RE.match(txt) and not _NUMBERED_HEADING_RE.match(txt):
        return None

    size_ratio = line.dominant_font_size / max(6.0, median_font_size)
    ends_like_sentence = txt.endswith((".", ",", ";")) and not txt.endswith("...")

    if size_ratio >= 1.55 and not ends_like_sentence:
        return 1
    if size_ratio >= 1.26 and not ends_like_sentence:
        return 2
    if size_ratio >= 1.14 and len(txt) <= 90 and not ends_like_sentence:
        return 3

    # Standalone bold section heading at body size (e.g. "1. Executive Summary" or "BACKGROUND")
    has_vertical_separation = (prev_gap is None or prev_gap >= 0.45 * median_line_h) and (
        next_gap is None or next_gap >= 0.25 * median_line_h
    )
    alpha_chars = [ch for ch in txt if ch.isalpha()]
    is_all_caps = len(alpha_chars) >= 4 and all(ch.isupper() for ch in alpha_chars)

    if (
        has_vertical_separation
        and len(txt) <= 75
        and not ends_like_sentence
        and (line.is_bold or is_all_caps)
        and (_NUMBERED_HEADING_RE.match(txt) or is_all_caps or len(txt.split()) <= 8)
    ):
        if ":" in txt and not txt.endswith(":"):
            # Key-value line like "Author: Jane Doe" is a paragraph, not a heading
            return None
        return 3

    return None


def _parse_list_marker(line: TextLine) -> tuple[bool, str, list[TextSpan]] | None:
    """If ``line`` begins with a bullet or ordered list prefix, return (ordered, marker, stripped_spans)."""
    full_txt = line.text
    m_bullet = _BULLET_PREFIX_RE.match(full_txt)
    if m_bullet:
        marker = m_bullet.group(1)
        return (False, marker, _strip_prefix_from_spans(line.spans, marker))

    m_ord = _ORDERED_PREFIX_RE.match(full_txt)
    if m_ord and not _NUMBERED_HEADING_RE.match(full_txt) and line.dominant_font_size <= 14.5:
        marker = m_ord.group(1)
        return (True, marker, _strip_prefix_from_spans(line.spans, marker))

    return None


def _strip_prefix_from_spans(spans: list[TextSpan], marker: str) -> list[TextSpan]:
    """Strip the leading list marker token from the first span(s) while preserving run formatting."""
    remaining_to_strip = marker
    out: list[TextSpan] = []
    stripping = True

    for sp in spans:
        t = sp.text
        if stripping:
            t_lstrip = t.lstrip()
            if remaining_to_strip and t_lstrip.startswith(remaining_to_strip):
                after = t_lstrip[len(remaining_to_strip) :].lstrip()
                remaining_to_strip = ""
                stripping = False
                if after:
                    out.append(
                        TextSpan(
                            text=after,
                            bbox=sp.bbox,
                            font_name=sp.font_name,
                            font_size=sp.font_size,
                            bold=sp.bold,
                            italic=sp.italic,
                            underline=sp.underline,
                            color_rgb=sp.color_rgb,
                            confidence=sp.confidence,
                        )
                    )
            elif remaining_to_strip.startswith(t_lstrip) and t_lstrip:
                remaining_to_strip = remaining_to_strip[len(t_lstrip) :]
                if not remaining_to_strip:
                    stripping = False
            else:
                stripping = False
                out.append(sp)
        else:
            out.append(sp)

    return out


def _detect_alignment(
    lines: list[TextLine],
    content_left: float,
    content_right: float,
    content_width: float,
) -> TextAlignment:
    if not lines:
        return TextAlignment.LEFT

    left_gaps = [max(0.0, ln.bbox.x0 - content_left) for ln in lines]
    right_gaps = [max(0.0, content_right - ln.bbox.x1) for ln in lines]

    avg_left = sum(left_gaps) / len(left_gaps)
    avg_right = sum(right_gaps) / len(right_gaps)

    # Centered block: symmetric substantial margins on both left and right
    if (
        avg_left > 0.08 * content_width
        and avg_right > 0.08 * content_width
        and all(
            abs(lg - rg) <= 0.09 * content_width
            for lg, rg in zip(left_gaps, right_gaps, strict=True)
        )
    ):
        return TextAlignment.CENTER

    # Right-aligned block (e.g. dates, sender addresses)
    if avg_left > 0.35 * content_width and avg_right < 0.08 * content_width:
        return TextAlignment.RIGHT

    # Justified multi-line paragraph: all non-final lines reach right margin cleanly
    if len(lines) >= 3:
        non_last_right = right_gaps[:-1]
        if max(non_last_right) < 12.0 and max(left_gaps) < 28.0:
            return TextAlignment.JUSTIFY

    return TextAlignment.LEFT


def _merge_multiline_spans(
    lines_of_spans: list[list[TextSpan]],
    default_font: str,
    default_font_size_pt: float,
) -> list[TextSpan]:
    """Join visual lines into a single flowing paragraph's runs, de-hyphenating wrapped words."""
    normalized_lines: list[list[TextSpan]] = []
    for sp_list in lines_of_spans:
        line_runs = _normalize_intraline_spaces(sp_list, default_font, default_font_size_pt)
        if line_runs:
            normalized_lines.append(line_runs)

    if not normalized_lines:
        return []

    combined: list[TextSpan] = list(normalized_lines[0])

    for next_runs in normalized_lines[1:]:
        prev_last = combined[-1]
        next_first = next_runs[0]

        prev_txt = prev_last.text.rstrip()
        next_txt = next_first.text.lstrip()

        joined_without_space = False
        if prev_txt.endswith("-") and len(prev_txt) >= 3 and next_txt and next_txt[0].islower():
            # Extract word prefix before trailing hyphen
            word_match = re.search(r"([A-Za-z]+)-$", prev_txt)
            if word_match:
                prefix = word_match.group(1).lower()
                if prefix in _KEEP_HYPHEN_PREFIXES:
                    # Keep hyphen ("self-" + "contained" -> "self-contained"), no space
                    prev_last.text = prev_txt
                    next_first.text = next_txt
                    joined_without_space = True
                elif len(prefix) >= 2:
                    # Strip soft line-wrap hyphen ("docu-" + "ment" -> "document")
                    prev_last.text = prev_txt[:-1]
                    next_first.text = next_txt
                    joined_without_space = True

        if not joined_without_space:
            prev_last.text = prev_txt
            next_first.text = " " + next_txt

        combined.extend(next_runs)

    return _coalesce_identical_runs(combined)


def _normalize_intraline_spaces(
    spans: list[TextSpan],
    default_font: str,
    default_font_size_pt: float,
) -> list[TextSpan]:
    out: list[TextSpan] = []
    for idx, sp in enumerate(spans):
        txt = sp.text
        if not txt:
            continue
        if idx > 0 and out:
            prev_sp = spans[idx - 1]
            gap = sp.bbox.x0 - prev_sp.bbox.x1
            avg_h = max(6.0, 0.5 * (prev_sp.bbox.height + sp.bbox.height))
            is_ocr_word = prev_sp.confidence < 0.9999 or sp.confidence < 0.9999
            needs_space = (
                not out[-1].text.endswith((" ", "-", "/", "(", "["))
                and not txt.startswith((" ", ",", ".", ";", ":", "!", "?", ")", "]"))
                and (is_ocr_word or gap > 0.06 * avg_h)
            )
            if needs_space:
                txt = " " + txt
        out.append(
            TextSpan(
                text=txt,
                bbox=sp.bbox,
                font_name=sp.font_name or default_font,
                font_size=sp.font_size or default_font_size_pt,
                bold=sp.bold,
                italic=sp.italic,
                underline=sp.underline,
                color_rgb=sp.color_rgb,
                confidence=sp.confidence,
            )
        )
    return out


def _coalesce_identical_runs(spans: list[TextSpan]) -> list[TextSpan]:
    """Merge consecutive runs with identical typography into clean, compact Word runs."""
    if not spans:
        return []
    merged: list[TextSpan] = [spans[0]]
    for sp in spans[1:]:
        prev = merged[-1]
        same_style = (
            prev.font_name == sp.font_name
            and prev.font_size == sp.font_size
            and prev.bold == sp.bold
            and prev.italic == sp.italic
            and prev.underline == sp.underline
            and prev.color_rgb == sp.color_rgb
        )
        if same_style:
            merged[-1] = TextSpan(
                text=prev.text + sp.text,
                bbox=BBox.union_all([prev.bbox, sp.bbox]),
                font_name=prev.font_name,
                font_size=prev.font_size,
                bold=prev.bold,
                italic=prev.italic,
                underline=prev.underline,
                color_rgb=prev.color_rgb,
                confidence=min(prev.confidence, sp.confidence),
            )
        else:
            merged.append(sp)
    return merged


def _lines_to_semantic_blocks(
    lines: list[TextLine],
    median_font_size: float,
    median_line_h: float,
    content_left: float,
    content_right: float,
    content_width: float,
    default_font: str,
    default_font_size_pt: float,
) -> list[Block]:
    """Group sequential TextLines into HeadingBlock, ListBlock, and flowing ParagraphBlock objects."""
    if not lines:
        return []

    # Column-aware right edge. In a multi-column page every column legitimately stops far
    # short of the page margin, so "this line ended early => new paragraph" must be measured
    # against the right edge of the line's own column, grouped by its left edge.
    buckets: dict[int, list[float]] = {}
    for ln in lines:
        buckets.setdefault(int(round(ln.bbox.x0 / 6.0)), []).append(ln.bbox.x1)
    column_right: dict[int, float] = {}
    for key, x1s in buckets.items():
        if len(x1s) >= 2:
            x1s = sorted(x1s)
            column_right[key] = x1s[min(len(x1s) - 1, int(0.8 * (len(x1s) - 1)))]

    def _column_right(line: TextLine) -> float:
        return column_right.get(int(round(line.bbox.x0 / 6.0)), content_right)

    blocks: list[Block] = []
    n = len(lines)
    i = 0

    while i < n:
        ln = lines[i]
        prev_gap = (ln.bbox.y0 - lines[i - 1].bbox.y1) if i > 0 else None
        next_gap = (lines[i + 1].bbox.y0 - ln.bbox.y1) if (i + 1) < n else None

        # 1. Check Heading (including multi-line large titles!)
        h_level = _classify_heading_level(ln, prev_gap, next_gap, median_font_size, median_line_h)
        if h_level is not None:
            h_lines = [ln]
            j = i + 1
            while j < n:
                nxt = lines[j]
                v_gap = nxt.bbox.y0 - h_lines[-1].bbox.y1
                nxt_next_gap = (lines[j + 1].bbox.y0 - nxt.bbox.y1) if (j + 1) < n else None
                nxt_lvl = _classify_heading_level(
                    nxt, v_gap, nxt_next_gap, median_font_size, median_line_h
                )
                if (
                    nxt_lvl == h_level
                    and v_gap <= 0.75 * h_lines[-1].bbox.height
                    and abs(nxt.dominant_font_size - ln.dominant_font_size) <= 1.5
                ):
                    h_lines.append(nxt)
                    j += 1
                else:
                    break

            align = _detect_alignment(h_lines, content_left, content_right, content_width)
            merged_spans = _merge_multiline_spans(
                [hl.spans for hl in h_lines], default_font, default_font_size_pt
            )
            blocks.append(
                HeadingBlock(
                    bbox=BBox.union_all([hl.bbox for hl in h_lines]),
                    level=h_level,
                    spans=merged_spans,
                    alignment=align,
                    space_before=12.0 if h_level == 1 else (10.0 if h_level == 2 else 8.0),
                    space_after=4.0,
                )
            )
            i = j
            continue

        # 2. Check Bullet or Ordered List
        parsed_list = _parse_list_marker(ln)
        if parsed_list is not None:
            is_ordered, first_marker, first_spans = parsed_list
            list_items: list[ListItem] = []
            list_boxes: list[BBox] = []

            j = i
            while j < n:
                curr_ln = lines[j]
                marker_info = _parse_list_marker(curr_ln)
                if marker_info is None:
                    # Recover bullet item on scanned pages when OCR misses a tiny round '•' dot
                    # but the line starts at the exact indented bullet-text X position
                    if (
                        not is_ordered
                        and list_items
                        and list_items[-1].spans
                        and (curr_ln.bbox.x0 - content_left) >= 12.0
                        and abs(curr_ln.bbox.x0 - list_items[-1].spans[0].bbox.x0) <= 6.5
                        and curr_ln.text
                        and curr_ln.text[0].isupper()
                    ):
                        item_ordered, marker_str, stripped_spans = False, "•", curr_ln.spans
                    else:
                        break
                else:
                    item_ordered, marker_str, stripped_spans = marker_info
                if item_ordered != is_ordered and list_items:
                    break

                item_lines_spans: list[list[TextSpan]] = [stripped_spans]
                item_boxes: list[BBox] = [curr_ln.bbox]
                indent_level = 1 if (curr_ln.bbox.x0 - content_left) > 36.0 else 0

                # Absorb wrapped continuation lines belonging to this bullet item
                k = j + 1
                while k < n:
                    # Previous line in this bullet item must have reached near its column's right
                    # edge for the next line to be a wrapped continuation
                    if item_boxes[-1].x1 < _column_right(curr_ln) - 5.2 * median_line_h:
                        break
                    cont_ln = lines[k]
                    v_gap = cont_ln.bbox.y0 - item_boxes[-1].y1
                    if v_gap > 0.90 * median_line_h:
                        break
                    if _parse_list_marker(cont_ln) is not None:
                        break
                    cont_next_gap = (lines[k + 1].bbox.y0 - cont_ln.bbox.y1) if (k + 1) < n else None
                    if (
                        _classify_heading_level(
                            cont_ln, v_gap, cont_next_gap, median_font_size, median_line_h
                        )
                        is not None
                    ):
                        break
                    # Continuation line should be indented at least near bullet marker or text
                    if cont_ln.bbox.x0 < curr_ln.bbox.x0 - 8.0:
                        break
                    item_lines_spans.append(cont_ln.spans)
                    item_boxes.append(cont_ln.bbox)
                    k += 1

                merged_item_spans = _merge_multiline_spans(
                    item_lines_spans, default_font, default_font_size_pt
                )
                list_items.append(
                    ListItem(
                        spans=merged_item_spans,
                        ordered=is_ordered,
                        level=indent_level,
                        marker=marker_str,
                    )
                )
                list_boxes.extend(item_boxes)

                # Check if next line continues the same list
                if k < n and (lines[k].bbox.y0 - item_boxes[-1].y1) <= 1.8 * median_line_h:
                    j = k
                else:
                    j = k
                    break

            blocks.append(
                ListBlock(
                    bbox=BBox.union_all(list_boxes),
                    items=list_items,
                    ordered=is_ordered,
                )
            )
            i = j
            continue

        # 3. Flowing Paragraph — merge wrapped visual lines cleanly
        para_lines = [ln]
        j = i + 1
        while j < n:
            nxt = lines[j]
            prev_ln = para_lines[-1]
            v_gap = nxt.bbox.y0 - prev_ln.bbox.y1
            nxt_next_gap = (lines[j + 1].bbox.y0 - nxt.bbox.y1) if (j + 1) < n else None

            if _classify_heading_level(nxt, v_gap, nxt_next_gap, median_font_size, median_line_h) is not None:
                break
            if _parse_list_marker(nxt) is not None:
                break

            # Check vertical paragraph break threshold using both box gap and center-to-center stride
            cy_stride = nxt.bbox.cy - prev_ln.bbox.cy
            max_merge_gap = max(1.10 * median_line_h, 0.95 * prev_ln.bbox.height)
            if v_gap > max_merge_gap or cy_stride > 1.95 * median_line_h:
                break

            # Font size jump starts a new paragraph
            if abs(nxt.dominant_font_size - prev_ln.dominant_font_size) > 1.8:
                break

            # If previous line stopped well short of its column's right edge, the paragraph ended
            para_right_edge = max(_column_right(prev_ln) - 24.0, max(pl.bbox.x1 for pl in para_lines))
            if prev_ln.bbox.x1 < para_right_edge - 4.8 * median_line_h:
                break

            # First-line paragraph indent on `nxt` relative to `prev_ln` starts a new paragraph
            if len(para_lines) >= 1 and (nxt.bbox.x0 - prev_ln.bbox.x0) > 1.4 * median_line_h:
                # Except when centered!
                both_centered = (
                    _detect_alignment([prev_ln, nxt], content_left, content_right, content_width)
                    == TextAlignment.CENTER
                )
                if not both_centered:
                    break

            # Key-value standalone lines ("Date: ...", "Subject: ...") should not merge together
            if re.match(r"^[A-Z][A-Za-z0-9 /]{1,18}:\s+", nxt.text) and len(prev_ln.text) < 75:
                break

            para_lines.append(nxt)
            j += 1

        align = _detect_alignment(para_lines, content_left, content_right, content_width)
        left_indent = 0.0
        first_line_indent = 0.0
        if align in (TextAlignment.LEFT, TextAlignment.JUSTIFY):
            if len(para_lines) >= 2:
                body_x0 = min(pl.bbox.x0 for pl in para_lines[1:])
                if body_x0 - content_left >= 18.0:
                    left_indent = min(144.0, body_x0 - content_left)
                fl_diff = para_lines[0].bbox.x0 - body_x0
                if 10.0 <= fl_diff <= 48.0:
                    first_line_indent = fl_diff
            else:
                if 18.0 <= (para_lines[0].bbox.x0 - content_left) <= 108.0:
                    left_indent = para_lines[0].bbox.x0 - content_left

        merged_spans = _merge_multiline_spans(
            [pl.spans for pl in para_lines], default_font, default_font_size_pt
        )
        blocks.append(
            ParagraphBlock(
                bbox=BBox.union_all([pl.bbox for pl in para_lines]),
                spans=merged_spans,
                alignment=align,
                left_indent=left_indent,
                first_line_indent=first_line_indent,
                space_before=0.0,
                space_after=6.0,
                line_spacing=1.15,
            )
        )
        i = j

    return blocks


# ---------------------------------------------------------------------------
# Reading order for native digital pages (multi-column layouts)
# ---------------------------------------------------------------------------


def order_lines_reading_order(lines: list[TextLine], page_width_pt: float) -> list[TextLine]:
    """Order digital ``TextLine`` objects in human reading order.

    Native PDFs interleave the text of parallel columns on the same baseline, so simply
    sorting by ``(y, x)`` produces "left half of line 1, right half of line 1, left half of
    line 2, ...". This detects a vertical gutter and returns every column top-to-bottom
    before moving to the next column, while keeping full-width bands (titles, banners) in
    place.
    """
    if len(lines) < 6 or page_width_pt <= 100:
        return sorted(lines, key=lambda ln: (ln.bbox.y0, ln.bbox.x0))

    max_body_width = 0.78 * page_width_pt
    body = [ln for ln in lines if ln.bbox.width <= max_body_width]

    def count_sides(gx: float) -> tuple[int, int, int]:
        crossing = left = right = 0
        for ln in body:
            if ln.bbox.x0 < gx - 3.0 and ln.bbox.x1 > gx + 3.0:
                crossing += 1
            elif ln.bbox.x1 <= gx + 3.0:
                left += 1
            elif ln.bbox.x0 >= gx - 3.0:
                right += 1
        return crossing, left, right

    best_gutter: float | None = None
    best_score = 0.0
    for step in range(40, 61):
        gx = (step / 100.0) * page_width_pt
        crossing, left, right = count_sides(gx)
        if crossing > 0 or left < 4 or right < 4:
            continue
        score = float(min(left, right))
        if score > best_score:
            best_score = score
            best_gutter = gx

    if best_gutter is None:
        return sorted(lines, key=lambda ln: (ln.bbox.y0, ln.bbox.x0))

    ordered: list[TextLine] = []
    col_left: list[TextLine] = []
    col_right: list[TextLine] = []

    def flush() -> None:
        if col_left:
            ordered.extend(sorted(col_left, key=lambda ln: (ln.bbox.y0, ln.bbox.x0)))
            col_left.clear()
        if col_right:
            ordered.extend(sorted(col_right, key=lambda ln: (ln.bbox.y0, ln.bbox.x0)))
            col_right.clear()

    for ln in sorted(lines, key=lambda ln: (ln.bbox.y0, ln.bbox.x0)):
        spans_gutter = ln.bbox.x0 < best_gutter - 3.0 and ln.bbox.x1 > best_gutter + 3.0
        if spans_gutter:
            flush()
            ordered.append(ln)
        elif ln.bbox.cx <= best_gutter:
            col_left.append(ln)
        else:
            col_right.append(ln)
    flush()

    # Keep any line whose ordering was lost (defensive) at the end.
    if len(ordered) != len(lines):
        seen = {id(ln) for ln in ordered}
        ordered.extend(ln for ln in lines if id(ln) not in seen)
    return ordered


# ---------------------------------------------------------------------------
# Running headers / footers / page numbers
# ---------------------------------------------------------------------------

_HEADER_BAND = 0.12
_FOOTER_BAND = 0.12


@dataclass
class RunningFurniture:
    """A header/footer line that repeats across pages."""

    band: str  # "header" or "footer"
    key: str  # normalized text used for matching
    text: str  # representative original text
    is_page_number: bool = False


def normalize_furniture_text(text: str) -> str:
    """Normalize a candidate header/footer line for cross-page matching."""
    import unicodedata

    norm = unicodedata.normalize("NFKC", text).strip().lower()
    norm = re.sub(r"\d+", "#", norm)
    norm = re.sub(r"[\s\u00a0]+", " ", norm)
    return norm.strip(" .-–—_|:")


def _is_page_number_key(key: str) -> bool:
    if not key:
        return False
    stripped = re.sub(r"[\s#.,:;|/\-–—()\[\]]", "", key)
    if stripped == "":
        return True
    return bool(re.fullmatch(r"(page|p|pg|seite|página|pagina)?\s*#?(\s*(of|/|von|de)\s*#?)?", key))


def _band_of(line: TextLine, page_height_pt: float) -> str | None:
    if page_height_pt <= 0:
        return None
    if line.bbox.y1 <= _HEADER_BAND * page_height_pt:
        return "header"
    if line.bbox.y0 >= (1.0 - _FOOTER_BAND) * page_height_pt:
        return "footer"
    return None


def detect_running_furniture(pages: list[PageIR]) -> list[RunningFurniture]:
    """Find text that repeats in the top/bottom band of (nearly) every page.

    A single-page document cannot have running furniture, so detection requires at least
    two pages and a line must appear on at least half of them.
    """
    if len(pages) < 2:
        return []

    counts: dict[tuple[str, str], set[int]] = {}
    samples: dict[tuple[str, str], str] = {}
    for page in pages:
        for line in page.text_lines:
            band = _band_of(line, page.height_pt)
            if band is None:
                continue
            key = normalize_furniture_text(line.text)
            if not key:
                continue
            counts.setdefault((band, key), set()).add(page.page_number)
            samples.setdefault((band, key), line.text)

    threshold = max(2, int(0.5 * len(pages) + 0.5))
    furniture: list[RunningFurniture] = []
    for (band, key), page_numbers in counts.items():
        if len(page_numbers) < threshold:
            continue
        furniture.append(
            RunningFurniture(
                band=band,
                key=key,
                text=samples[(band, key)],
                is_page_number=_is_page_number_key(key),
            )
        )
    furniture.sort(key=lambda f: (f.band, f.key))
    return furniture


def strip_running_furniture(page: PageIR, furniture: list[RunningFurniture]) -> int:
    """Remove furniture lines (and blocks made only of them) from ``page``.

    Returns the number of lines removed.
    """
    if not furniture:
        return 0
    keys = {(f.band, f.key) for f in furniture}
    keep: list[TextLine] = []
    removed: list[TextLine] = []
    for line in page.text_lines:
        band = _band_of(line, page.height_pt)
        key = normalize_furniture_text(line.text) if band is not None else ""
        if band is not None and (band, key) in keys:
            removed.append(line)
        else:
            keep.append(line)

    if not removed:
        return 0

    page.text_lines = keep
    removed_boxes = [ln.bbox.expanded(1.0) for ln in removed]

    def is_furniture_block(block: Block) -> bool:
        text = getattr(block, "text", "")
        if not text:
            return False
        if block.bbox.intersection_area(BBox.union_all(removed_boxes)) <= 0.0:
            return False
        return any(
            block.bbox.overlap_ratio(box) >= 0.7 for box in removed_boxes
        )

    page.blocks = [b for b in page.blocks if not is_furniture_block(b)]
    return len(removed)
