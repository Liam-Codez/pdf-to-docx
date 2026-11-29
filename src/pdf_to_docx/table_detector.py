"""Table detection and reconstruction for both scanned images and borderless column layouts."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import cv2
import numpy as np

from .models import BBox, TableBlock, TableCellData, TextAlignment, TextLine, TextSpan
from .ocr import BaseOCREngine, OCRBox, TesseractOCREngine

logger = logging.getLogger(__name__)


@dataclass
class DetectedImageTable:
    """A ruled table detected in pixel coordinates together with its reconstructed TableBlock."""

    px_bbox: tuple[int, int, int, int]
    table_block: TableBlock
    confidences: list[float]


def _cluster_1d(coords: np.ndarray, tol: int = 8) -> list[int]:
    """Cluster sorted 1D pixel indices separated by <= tol into cluster centers."""
    if coords.size == 0:
        return []
    sorted_vals = np.sort(coords)
    clusters: list[list[int]] = [[int(sorted_vals[0])]]
    for val in sorted_vals[1:]:
        ival = int(val)
        if ival - clusters[-1][-1] <= tol:
            clusters[-1].append(ival)
        else:
            clusters.append([ival])
    return [int(round(sum(c) / len(c))) for c in clusters]


def _filter_min_gap(positions: list[int], min_gap: int) -> list[int]:
    if len(positions) <= 1:
        return positions
    filtered = [positions[0]]
    for p in positions[1:]:
        if p - filtered[-1] >= min_gap:
            filtered.append(p)
    return filtered


def detect_ruled_tables_in_image(
    ocr_gray: np.ndarray,
    ocr_engine: BaseOCREngine,
    px_to_pt: float,
    default_font: str = "Calibri",
    default_font_size_pt: float = 10.5,
    min_confidence: float = 0.25,
) -> list[DetectedImageTable]:
    """Detect grid-bordered tables in a deskewed grayscale page image and OCR their cells."""
    h, w = ocr_gray.shape[:2]
    if h < 120 or w < 120:
        return []

    # Adaptive + Otsu hybrid binarization so faint gray grid lines are captured
    _, otsu_inv = cv2.threshold(ocr_gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    adapt_inv = cv2.adaptiveThreshold(
        ocr_gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 10
    )
    bin_inv = cv2.bitwise_or(otsu_inv, adapt_inv)

    h_len = max(35, w // 22)
    v_len = max(28, h // 36)
    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (h_len, 1))
    v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, v_len))

    h_lines = cv2.morphologyEx(bin_inv, cv2.MORPH_OPEN, h_kernel, iterations=1)
    v_lines = cv2.morphologyEx(bin_inv, cv2.MORPH_OPEN, v_kernel, iterations=1)

    # Bridge tiny 2-3px corner gaps so lines intersect cleanly
    h_dil = cv2.dilate(h_lines, cv2.getStructuringElement(cv2.MORPH_RECT, (7, 3)), iterations=1)
    v_dil = cv2.dilate(v_lines, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 7)), iterations=1)

    grid = cv2.bitwise_or(h_dil, v_dil)
    joints = cv2.bitwise_and(h_dil, v_dil)

    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(grid, connectivity=8)
    detected_tables: list[DetectedImageTable] = []

    # Prepare optional cell-level Tesseract engine (psm 6 = uniform block of text)
    cell_tess: TesseractOCREngine | None = None
    if isinstance(ocr_engine, TesseractOCREngine):
        cell_tess = TesseractOCREngine(language=ocr_engine.language, psm=6)

    for lbl in range(1, num_labels):
        tx, ty, tw, th, _ = stats[lbl]
        if tw < int(0.16 * w) or th < int(0.03 * h):
            continue
        # Reject full-page decorative border frames with near-100% coverage unless multi-cell
        comp_mask = (labels == lbl).astype(np.uint8) * 255
        comp_joints = cv2.bitwise_and(joints, comp_mask)
        n_joint_labels, _, _, _ = cv2.connectedComponentsWithStats(comp_joints, connectivity=8)
        num_joints = n_joint_labels - 1
        if num_joints < 6:
            continue

        # Extract row Y and col X ruling coordinates within [tx:tx+tw, ty:ty+th]
        sub_h = cv2.bitwise_and(h_dil[ty : ty + th, tx : tx + tw], comp_mask[ty : ty + th, tx : tx + tw])
        sub_v = cv2.bitwise_and(v_dil[ty : ty + th, tx : tx + tw], comp_mask[ty : ty + th, tx : tx + tw])

        h_proj = np.sum(sub_h > 0, axis=1)
        v_proj = np.sum(sub_v > 0, axis=0)

        row_candidates = np.where(h_proj >= max(25, int(0.22 * tw)))[0]
        col_candidates = np.where(v_proj >= max(20, int(0.22 * th)))[0]

        row_ys = _filter_min_gap(_cluster_1d(row_candidates, tol=8), min_gap=14)
        col_xs = _filter_min_gap(_cluster_1d(col_candidates, tol=8), min_gap=18)

        # Ensure outer table boundaries are included if open-sided
        if row_ys and row_ys[0] > 16:
            row_ys.insert(0, 0)
        if row_ys and (th - 1 - row_ys[-1]) > 16:
            row_ys.append(th - 1)
        if col_xs and col_xs[0] > 20:
            col_xs.insert(0, 0)
        if col_xs and (tw - 1 - col_xs[-1]) > 20:
            col_xs.append(tw - 1)

        num_rows = len(row_ys) - 1
        num_cols = len(col_xs) - 1
        if num_rows < 1 or num_cols < 2 or (num_rows == 1 and num_cols < 2):
            continue
        if num_rows == 1 and th > 0.5 * h:
            continue

        # Create a clean copy of the table crop with ONLY grid boundary lines erased
        pad = 6
        cx0 = max(0, tx - pad)
        cy0 = max(0, ty - pad)
        cx1 = min(w, tx + tw + pad)
        cy1 = min(h, ty + th + pad)
        off_x = tx - cx0
        off_y = ty - cy0

        clean_crop = ocr_gray[cy0:cy1, cx0:cx1].copy()
        for ry in row_ys:
            y_erase_0 = max(0, off_y + ry - 3)
            y_erase_1 = min(clean_crop.shape[0], off_y + ry + 4)
            clean_crop[y_erase_0:y_erase_1, :] = 255
        for cx_line in col_xs:
            x_erase_0 = max(0, off_x + cx_line - 3)
            x_erase_1 = min(clean_crop.shape[1], off_x + cx_line + 4)
            clean_crop[:, x_erase_0:x_erase_1] = 255

        # Detect horizontal merges per row (missing vertical separator between adjacent cols)
        merged_owner: dict[tuple[int, int], tuple[int, int]] = {}
        cell_col_span: dict[tuple[int, int], int] = {}
        for r in range(num_rows):
            ry0, ry1 = row_ys[r], row_ys[r + 1]
            seg_h = max(1, ry1 - ry0)
            c = 0
            while c < num_cols:
                span = 1
                while c + span < num_cols:
                    sep_x = col_xs[c + span]
                    vx0 = max(0, sep_x - 3)
                    vx1 = min(tw, sep_x + 4)
                    v_strip = sub_v[ry0:ry1, vx0:vx1]
                    has_v_line = (np.count_nonzero(np.max(v_strip, axis=1)) / seg_h) >= 0.35
                    if has_v_line:
                        break
                    span += 1
                cell_col_span[(r, c)] = span
                for k in range(span):
                    merged_owner[(r, c + k)] = (r, c)
                c += span

        # Detect vertical merges: no horizontal rule on the row boundary *and* no ink in the
        # cell below, which is how vertically spanned cells appear in a rendered scan.
        cell_row_span: dict[tuple[int, int], int] = {}
        covered_cells: set[tuple[int, int]] = set()
        for (r, c), span in sorted(cell_col_span.items()):
            if (r, c) in covered_cells:
                continue
            row_span = 1
            while r + row_span < num_rows:
                boundary_y = row_ys[r + row_span]
                if _has_horizontal_rule(sub_h, boundary_y, col_xs[c], col_xs[c + span]):
                    break
                lower_has_ink = _cell_has_ink(
                    clean_crop,
                    off_y + row_ys[r + row_span] + 3,
                    off_y + row_ys[r + row_span + 1] - 3,
                    off_x + col_xs[c] + 3,
                    off_x + col_xs[c + span] - 3,
                )
                if lower_has_ink:
                    break
                covered_cells.add((r + row_span, c))
                row_span += 1
            cell_row_span[(r, c)] = row_span

        # Pass 1: Whole-table OCR on line-erased crop
        crop_boxes = ocr_engine.recognize(clean_crop, min_confidence=min_confidence)
        cell_boxes: dict[tuple[int, int], list[OCRBox]] = {}

        for box in crop_boxes:
            bx_rel = 0.5 * (box.x0 + box.x1) - off_x
            by_rel = 0.5 * (box.y0 + box.y1) - off_y
            r_idx = _find_interval(row_ys, by_rel)
            c_idx = _find_interval(col_xs, bx_rel)
            if r_idx is None or c_idx is None:
                continue
            owner = merged_owner.get((r_idx, c_idx), (r_idx, c_idx))
            cell_boxes.setdefault(owner, []).append(box)

        # Pass 2: Targeted recovery for any non-empty cell missed by full-crop segmentation
        fallback_engine = cell_tess if cell_tess is not None else ocr_engine
        for (r, c), span in cell_col_span.items():
            if cell_boxes.get((r, c)):
                continue
            ry0 = off_y + row_ys[r] + 3
            ry1 = off_y + row_ys[r + 1] - 3
            rx0 = off_x + col_xs[c] + 3
            rx1 = off_x + col_xs[c + span] - 3
            if ry1 - ry0 < 8 or rx1 - rx0 < 8:
                continue
            cell_img = clean_crop[ry0:ry1, rx0:rx1]
            # Check if there is actual dark text ink inside the cell
            ink_mask = cell_img < 190
            ink_count = int(np.count_nonzero(ink_mask))
            if ink_count < 18:
                continue
            padded = cv2.copyMakeBorder(cell_img, 12, 12, 12, 12, cv2.BORDER_CONSTANT, value=255)
            recovered = fallback_engine.recognize(padded, min_confidence=min_confidence)
            for rb in recovered:
                shifted = OCRBox(
                    text=rb.text,
                    x0=rb.x0 - 12 + rx0,
                    y0=rb.y0 - 12 + ry0,
                    x1=rb.x1 - 12 + rx0,
                    y1=rb.y1 - 12 + ry0,
                    confidence=rb.confidence,
                    line_id=rb.line_id,
                )
                cell_boxes.setdefault((r, c), []).append(shifted)

        non_empty_cells = sum(1 for boxes in cell_boxes.values() if boxes)
        if non_empty_cells < 2:
            continue

        # Build TableBlock in PDF points
        all_confs: list[float] = []
        cells_data: list[TableCellData] = []

        for (r, c), span in sorted(cell_col_span.items()):
            if (r, c) in covered_cells:
                continue
            row_span = cell_row_span.get((r, c), 1)
            boxes_in_cell = cell_boxes.get((r, c), [])
            cell_text, avg_conf = _assemble_cell_text(boxes_in_cell)
            if boxes_in_cell:
                all_confs.append(avg_conf)

            cell_x0_pt = (tx + col_xs[c]) * px_to_pt
            cell_y0_pt = (ty + row_ys[r]) * px_to_pt
            cell_x1_pt = (tx + col_xs[c + span]) * px_to_pt
            cell_y1_pt = (ty + row_ys[r + row_span]) * px_to_pt
            cell_bbox = BBox(cell_x0_pt, cell_y0_pt, cell_x1_pt, cell_y1_pt)

            is_header = r == 0 and num_rows >= 2
            # Detect alignment inside cell
            align = TextAlignment.LEFT
            if boxes_in_cell:
                text_x0 = min(b.x0 for b in boxes_in_cell) - off_x
                text_x1 = max(b.x1 for b in boxes_in_cell) - off_x
                left_pad = text_x0 - col_xs[c]
                right_pad = col_xs[c + span] - text_x1
                cell_w = col_xs[c + span] - col_xs[c]
                if left_pad > 0.15 * cell_w and right_pad < 0.12 * cell_w and _looks_numeric(cell_text):
                    align = TextAlignment.RIGHT
                elif (
                    left_pad > 0.12 * cell_w
                    and right_pad > 0.12 * cell_w
                    and abs(left_pad - right_pad) < 0.12 * cell_w
                ):
                    align = TextAlignment.CENTER

            spans = (
                [
                    TextSpan(
                        text=cell_text,
                        bbox=cell_bbox,
                        font_name=default_font,
                        font_size=default_font_size_pt,
                        bold=is_header,
                        confidence=avg_conf,
                    )
                ]
                if cell_text
                else []
            )
            cells_data.append(
                TableCellData(
                    row=r,
                    col=c,
                    row_span=row_span,
                    col_span=span,
                    spans=spans,
                    is_header=is_header,
                    alignment=align,
                )
            )

        col_widths_pt = [
            max(18.0, (col_xs[j + 1] - col_xs[j]) * px_to_pt) for j in range(num_cols)
        ]
        table_bbox_pt = BBox(
            tx * px_to_pt,
            ty * px_to_pt,
            (tx + tw) * px_to_pt,
            (ty + th) * px_to_pt,
        )
        detected_tables.append(
            DetectedImageTable(
                px_bbox=(tx, ty, tx + tw, ty + th),
                table_block=TableBlock(
                    bbox=table_bbox_pt,
                    num_rows=num_rows,
                    num_cols=num_cols,
                    col_widths=col_widths_pt,
                    cells=cells_data,
                    has_borders=True,
                ),
                confidences=all_confs,
            )
        )

    detected_tables.sort(key=lambda t: (t.px_bbox[1], t.px_bbox[0]))
    return detected_tables


def _has_horizontal_rule(sub_h: np.ndarray, boundary_y: int, x0: int, x1: int) -> bool:
    """Return True if a horizontal grid line spans [x0, x1) at ``boundary_y``."""
    band = sub_h[max(0, boundary_y - 2) : boundary_y + 3, max(0, x0) : max(1, x1)]
    if band.size == 0:
        return True
    coverage = float(np.count_nonzero(np.max(band, axis=0))) / max(1, band.shape[1])
    return coverage >= 0.5


def _cell_has_ink(crop: np.ndarray, y0: int, y1: int, x0: int, x1: int, min_ink: int = 18) -> bool:
    """Return True if the requested crop region contains enough dark pixels to be text."""
    region = crop[max(0, y0) : max(0, y1), max(0, x0) : max(0, x1)]
    if region.size == 0:
        return False
    return int(np.count_nonzero(region < 190)) >= min_ink


def _find_interval(bounds: list[int], val: float) -> int | None:
    for idx in range(len(bounds) - 1):
        if bounds[idx] - 4 <= val <= bounds[idx + 1] + 4:
            return idx
    return None


def _looks_numeric(text: str) -> bool:
    stripped = text.strip().replace(",", "").replace("$", "").replace("%", "").replace("-", "").replace(".", "")
    return len(stripped) > 0 and stripped.isdigit()


def _assemble_cell_text(boxes: list[OCRBox]) -> tuple[str, float]:
    """Sort OCR words inside a table cell into lines and join cleanly."""
    if not boxes:
        return "", 1.0

    # Cluster into visual lines by vertical center
    sorted_by_y = sorted(boxes, key=lambda b: (0.5 * (b.y0 + b.y1), b.x0))
    lines: list[list[OCRBox]] = [[sorted_by_y[0]]]
    for b in sorted_by_y[1:]:
        prev_line = lines[-1]
        prev_cy = sum(0.5 * (x.y0 + x.y1) for x in prev_line) / len(prev_line)
        prev_h = max(8.0, sum((x.y1 - x.y0) for x in prev_line) / len(prev_line))
        curr_cy = 0.5 * (b.y0 + b.y1)
        if abs(curr_cy - prev_cy) <= 0.55 * prev_h:
            prev_line.append(b)
        else:
            lines.append([b])

    line_strs: list[str] = []
    for ln in lines:
        ln.sort(key=lambda b: b.x0)
        line_strs.append(" ".join(b.text for b in ln if b.text))

    avg_conf = sum(b.confidence for b in boxes) / len(boxes)
    return " ".join(line_strs).strip(), avg_conf


def split_lines_and_borderless_tables(
    lines: list[TextLine],
    median_height: float,
    default_font: str = "Calibri",
    default_font_size_pt: float = 10.5,
) -> list[TextLine | TableBlock]:
    """Identify whitespace-aligned borderless tables within a sequence of TextLines.

    Returns an ordered list mixing remaining ``TextLine`` items and detected ``TableBlock``s.
    """
    if len(lines) < 3:
        return list(lines)

    gap_threshold = max(18.0, 2.4 * median_height)

    # Split each line into horizontal phrase segments separated by wide gaps
    segmented: list[list[tuple[BBox, list[TextSpan]]]] = []
    for ln in lines:
        spans = sorted(ln.spans, key=lambda s: s.bbox.x0)
        if not spans:
            segmented.append([])
            continue
        segs: list[list[TextSpan]] = [[spans[0]]]
        for sp in spans[1:]:
            gap = sp.bbox.x0 - segs[-1][-1].bbox.x1
            if gap >= gap_threshold:
                segs.append([sp])
            else:
                segs[-1].append(sp)
        segmented.append([(BBox.union_all([s.bbox for s in sg]), sg) for sg in segs])

    out: list[TextLine | TableBlock] = []
    n = len(lines)
    i = 0

    while i < n:
        if len(segmented[i]) < 2 or len(segmented[i]) > 7:
            out.append(lines[i])
            i += 1
            continue

        # Candidate borderless table run starting at i
        j = i + 1
        while j < n:
            v_gap = lines[j].bbox.y0 - lines[j - 1].bbox.y1
            if v_gap > 2.2 * median_height:
                break
            if 2 <= len(segmented[j]) <= 7:
                j += 1
            else:
                break

        run_len = j - i
        if run_len >= 3:
            tbl = _try_build_borderless_table(
                lines[i:j],
                segmented[i:j],
                default_font=default_font,
                default_font_size_pt=default_font_size_pt,
            )
            if tbl is not None:
                out.append(tbl)
                i = j
                continue

        out.append(lines[i])
        i += 1

    return out


def _try_build_borderless_table(
    run_lines: list[TextLine],
    run_segs: list[list[tuple[BBox, list[TextSpan]]]],
    default_font: str,
    default_font_size_pt: float,
) -> TableBlock | None:
    """Validate column X-alignment across candidate rows and construct a borderless TableBlock."""
    # Collect all segment X-intervals and merge overlapping intervals into columns
    intervals: list[list[float]] = []
    for row in run_segs:
        for seg_box, _ in row:
            intervals.append([seg_box.x0, seg_box.x1])

    intervals.sort(key=lambda iv: iv[0])
    merged_cols: list[list[float]] = [intervals[0][:]]
    for x0, x1 in intervals[1:]:
        prev_x0, prev_x1 = merged_cols[-1]
        overlap = min(prev_x1, x1) - max(prev_x0, x0)
        min_w = max(1.0, min(prev_x1 - prev_x0, x1 - x0))
        if overlap > -6.0 and (overlap >= 0.15 * min_w or abs(x0 - prev_x0) <= 10.0):
            merged_cols[-1][0] = min(prev_x0, x0)
            merged_cols[-1][1] = max(prev_x1, x1)
        else:
            merged_cols.append([x0, x1])

    num_cols = len(merged_cols)
    if num_cols < 2 or num_cols > 7:
        return None

    # Verify each row's segments map cleanly without 2 segments colliding into the same column
    collisions = 0
    grid_cells: list[list[list[TextSpan]]] = [
        [[] for _ in range(num_cols)] for _ in range(len(run_lines))
    ]
    for r_idx, row in enumerate(run_segs):
        used_cols: set[int] = set()
        for seg_box, spans in row:
            best_c = min(
                range(num_cols),
                key=lambda c: _interval_distance(seg_box.x0, seg_box.x1, merged_cols[c][0], merged_cols[c][1]),
            )
            if best_c in used_cols:
                collisions += 1
            used_cols.add(best_c)
            if grid_cells[r_idx][best_c]:
                # Add space span separator
                sep = TextSpan(text=" ", bbox=seg_box, font_name=default_font, font_size=default_font_size_pt)
                grid_cells[r_idx][best_c].append(sep)
            grid_cells[r_idx][best_c].extend(spans)

    if collisions > max(1, len(run_lines) // 4):
        return None

    cells_data: list[TableCellData] = []
    for r_idx in range(len(run_lines)):
        is_hdr = r_idx == 0 and run_lines[0].is_bold
        for c_idx in range(num_cols):
            raw_spans = grid_cells[r_idx][c_idx]
            joined = _join_line_spans_cleanly(raw_spans, default_font, default_font_size_pt, force_bold=is_hdr)
            cell_txt = "".join(s.text for s in joined).strip()
            align = TextAlignment.RIGHT if (c_idx > 0 and _looks_numeric(cell_txt)) else TextAlignment.LEFT
            cells_data.append(
                TableCellData(
                    row=r_idx,
                    col=c_idx,
                    spans=joined,
                    is_header=is_hdr,
                    alignment=align,
                )
            )

    table_bbox = BBox.union_all([ln.bbox for ln in run_lines])
    col_widths: list[float] = []
    for c_idx in range(num_cols):
        left_edge = merged_cols[c_idx][0]
        right_edge = (
            merged_cols[c_idx + 1][0] if c_idx + 1 < num_cols else max(merged_cols[c_idx][1], table_bbox.x1)
        )
        col_widths.append(max(24.0, right_edge - left_edge))

    return TableBlock(
        bbox=table_bbox,
        num_rows=len(run_lines),
        num_cols=num_cols,
        col_widths=col_widths,
        cells=cells_data,
        has_borders=False,
    )


def _interval_distance(a0: float, a1: float, b0: float, b1: float) -> float:
    if a1 >= b0 and b1 >= a0:
        return 0.0
    return min(abs(a0 - b1), abs(b0 - a1))


def _join_line_spans_cleanly(
    spans: list[TextSpan],
    default_font: str,
    default_font_size_pt: float,
    force_bold: bool = False,
) -> list[TextSpan]:
    if not spans:
        return []
    out: list[TextSpan] = []
    for idx, sp in enumerate(spans):
        txt = sp.text
        if not txt:
            continue
        if idx > 0 and out:
            prev_sp = spans[idx - 1]
            gap = sp.bbox.x0 - prev_sp.bbox.x1
            avg_h = max(6.0, 0.5 * (prev_sp.bbox.height + sp.bbox.height))
            if (
                not out[-1].text.endswith((" ", "-"))
                and not txt.startswith((" ", ",", ".", ";", ":", ")", "]"))
                and gap > 0.12 * avg_h
            ):
                txt = " " + txt
        out.append(
            TextSpan(
                text=txt,
                bbox=sp.bbox,
                font_name=sp.font_name or default_font,
                font_size=sp.font_size or default_font_size_pt,
                bold=sp.bold or force_bold,
                italic=sp.italic,
                underline=sp.underline,
                color_rgb=sp.color_rgb,
                confidence=sp.confidence,
            )
        )
    return out
