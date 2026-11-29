"""Image preprocessing pipeline for scanned and camera-captured PDF pages."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass
class PreprocessedPage:
    """Holds both color (deskewed) and OCR-ready grayscale images."""

    color_rgb: np.ndarray
    ocr_gray: np.ndarray
    skew_angle_deg: float


def trim_scanner_border_artifacts(gray: np.ndarray) -> np.ndarray:
    """Whiten thin dark scanner-lid strips touching the outer edges of a scan."""
    h, w = gray.shape[:2]
    if h < 100 or w < 100:
        return gray

    cleaned = gray.copy()
    _, inv = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(inv, connectivity=8)

    margin_x = max(4, int(0.012 * w))
    margin_y = max(4, int(0.012 * h))

    for lbl in range(1, num_labels):
        x, y, cw, ch, area = stats[lbl]
        touches_left = x <= 2 and (x + cw) <= margin_x * 2 and ch > 0.15 * h
        touches_right = (x + cw) >= (w - 3) and x >= (w - margin_x * 2) and ch > 0.15 * h
        touches_top = y <= 2 and (y + ch) <= margin_y * 2 and cw > 0.15 * w
        touches_bottom = (y + ch) >= (h - 3) and y >= (h - margin_y * 2) and cw > 0.15 * w

        if (touches_left or touches_right or touches_top or touches_bottom) and area < 0.08 * (w * h):
            cleaned[labels == lbl] = 255

    return cleaned


def detect_skew_angle(gray: np.ndarray, max_angle_deg: float = 15.0) -> float:
    """Estimate clockwise skew angle (in degrees) via coarse-to-fine projection profile variance.

    Passing the returned angle directly to ``cv2.getRotationMatrix2D`` straightens the image.
    """
    h, w = gray.shape[:2]
    if h < 80 or w < 80:
        return 0.0

    # Downsample to ~900px max dimension for fast (<12ms), sub-0.1-degree accurate search
    max_dim = max(h, w)
    if max_dim > 900:
        scale = 900.0 / max_dim
        work = cv2.resize(gray, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    else:
        work = gray

    wh, ww = work.shape[:2]
    _, binary_inv = cv2.threshold(work, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # Trim 3% outer margin so dark scan borders do not bias horizontal row sums
    mx, my = max(2, int(0.03 * ww)), max(2, int(0.03 * wh))
    interior = (binary_inv[my : wh - my, mx : ww - mx] > 0).astype(np.uint8)
    ih, iw = interior.shape[:2]
    if int(np.count_nonzero(interior)) < 50:
        return 0.0

    center = (iw / 2.0, ih / 2.0)

    def score_angle(deg: float) -> float:
        rotated: np.ndarray
        if abs(deg) < 1e-5:
            rotated = interior
        else:
            mat = cv2.getRotationMatrix2D(center, deg, 1.0)
            rotated = cv2.warpAffine(
                interior, mat, (iw, ih), flags=cv2.INTER_NEAREST, borderValue=0
            )
        row_sums = np.sum(rotated, axis=1, dtype=np.float64)
        diffs = np.diff(row_sums)
        return float(np.dot(diffs, diffs))

    # Stage 1: Coarse 1.0-degree sweep
    coarse_angles = np.arange(-max_angle_deg, max_angle_deg + 0.01, 1.0)
    best_a = float(max(coarse_angles, key=score_angle))

    # Stage 2: Medium 0.2-degree sweep around coarse peak
    med_angles = np.arange(
        max(-max_angle_deg, best_a - 1.0),
        min(max_angle_deg, best_a + 1.0) + 0.01,
        0.2,
    )
    best_a = float(max(med_angles, key=score_angle))

    # Stage 3: Fine 0.05-degree sweep around medium peak
    fine_angles = np.arange(
        max(-max_angle_deg, best_a - 0.2),
        min(max_angle_deg, best_a + 0.2) + 0.005,
        0.05,
    )
    best_a = float(max(fine_angles, key=score_angle))

    if abs(best_a) < 0.20:
        return 0.0
    return round(best_a, 3)


def rotate_image(image: np.ndarray, angle_deg: float) -> np.ndarray:
    """Rotate RGB or grayscale image by ``angle_deg`` counter-clockwise with white fill."""
    if abs(angle_deg) < 1e-4:
        return image
    h, w = image.shape[:2]
    center = (w / 2.0, h / 2.0)
    mat = cv2.getRotationMatrix2D(center, angle_deg, 1.0)
    border_val = (255, 255, 255) if image.ndim == 3 else 255
    return cv2.warpAffine(
        image,
        mat,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=border_val,
    )


def normalize_background_illumination(gray: np.ndarray) -> np.ndarray:
    """Remove uneven paper shading / camera shadows while preserving crisp dark strokes."""
    h, w = gray.shape[:2]
    # Estimate smooth paper background via morphological dilation + large blur
    ksize = max(15, (min(h, w) // 40) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksize, ksize))
    bg = cv2.dilate(gray, kernel)
    blur_k = max(31, (min(h, w) // 20) | 1)
    bg = cv2.GaussianBlur(bg, (blur_k, blur_k), 0)
    bg = np.clip(bg, 1, 255)

    normalized = cv2.divide(gray, bg, scale=255)
    # Gentle contrast stretch so dark text stays crisp dark and paper stays clean white
    p_low = float(np.percentile(normalized, 2))
    p_high = float(np.percentile(normalized, 90))
    if p_high - p_low > 30:
        # Map paper background (above p_high) cleanly to 255
        scale = 255.0 / max(1.0, p_high - min(p_low, 40.0))
        shifted = np.clip((normalized.astype(np.float32) - min(p_low, 25.0)) * scale, 0, 255)
        normalized = shifted.astype(np.uint8)
    return normalized


def preprocess_scanned_page(
    color_rgb: np.ndarray,
    deskew: bool = True,
    normalize_illumination: bool = True,
) -> PreprocessedPage:
    """Prepare a rendered page image for table detection, OCR, and figure cropping."""
    gray = cv2.cvtColor(color_rgb, cv2.COLOR_RGB2GRAY)
    gray = trim_scanner_border_artifacts(gray)

    skew_angle = detect_skew_angle(gray) if deskew else 0.0
    if abs(skew_angle) >= 0.20:
        color_out = rotate_image(color_rgb, skew_angle)
        gray = rotate_image(gray, skew_angle)
    else:
        color_out = color_rgb
        skew_angle = 0.0

    if normalize_illumination:
        ocr_gray = normalize_background_illumination(gray)
    else:
        ocr_gray = gray

    return PreprocessedPage(
        color_rgb=color_out,
        ocr_gray=ocr_gray,
        skew_angle_deg=skew_angle,
    )


def extract_non_text_figures(
    color_rgb: np.ndarray,
    ocr_gray: np.ndarray,
    occupied_px_boxes: list[tuple[int, int, int, int]],
) -> list[tuple[tuple[int, int, int, int], bytes]]:
    """Detect genuine non-text embedded photos/diagrams on a scanned page.

    Masks out all recognized OCR text boxes and tables first, then identifies
    substantial remaining visual regions (excluding full-page backgrounds or thin lines).
    """
    h, w = ocr_gray.shape[:2]
    page_area = float(h * w)
    if page_area <= 0:
        return []

    _, inv = cv2.threshold(ocr_gray, 220, 255, cv2.THRESH_BINARY_INV)

    # Mask out all text and table regions with padding
    pad = max(8, min(h, w) // 120)
    for x0, y0, x1, y1 in occupied_px_boxes:
        mx0 = max(0, x0 - pad)
        my0 = max(0, y0 - pad)
        mx1 = min(w, x1 + pad)
        my1 = min(h, y1 + pad)
        inv[my0:my1, mx0:mx1] = 0

    # Group nearby strokes of diagrams/photos
    close_k = max(15, min(h, w) // 60)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (close_k, close_k))
    grouped = cv2.morphologyEx(inv, cv2.MORPH_CLOSE, kernel)

    contours, _ = cv2.findContours(grouped, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    figures: list[tuple[tuple[int, int, int, int], bytes]] = []

    for cnt in contours:
        x, y, cw, ch = cv2.boundingRect(cnt)
        box_area = float(cw * ch)
        # Must be a meaningful illustration/photo (between 2.5% and 55% of page)
        if box_area < 0.025 * page_area or box_area > 0.55 * page_area:
            continue
        if cw < 0.12 * w or ch < 0.06 * h:
            continue
        aspect = cw / max(1.0, float(ch))
        if aspect < 0.18 or aspect > 6.0:
            continue

        # Check ink/texture density so empty frames or stray speckles are ignored
        roi_inv = inv[y : y + ch, x : x + cw]
        ink_ratio = float(np.count_nonzero(roi_inv)) / box_area
        if ink_ratio < 0.04:
            continue

        crop_rgb = color_rgb[y : y + ch, x : x + cw]
        crop_bgr = cv2.cvtColor(crop_rgb, cv2.COLOR_RGB2BGR)
        ok, encoded = cv2.imencode(".png", crop_bgr)
        if ok:
            figures.append(((x, y, x + cw, y + ch), encoded.tobytes()))

    figures.sort(key=lambda item: (item[0][1], item[0][0]))
    return figures
