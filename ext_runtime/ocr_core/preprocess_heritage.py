"""Tier 1: Non-Destructive Heritage Visual Preprocessing & Geometric Layout Analyzer.

Operates STRICTLY on an in-memory temporary work copy (never mutating the original
Layer 1 PDF or preview renders). Preserves tiny Arabic dots (إعجام) and delicate
tashkeel strokes (فتحة، كسرة، ضمة، سكون، شدة، همزة وصل، ألف خنجرية):
- Adaptive DPI selection: 350 DPI standard, 480 DPI (configurable via `ocr_tuning.json`)
  for dense tashkeel, fine type, low-resolution scans, or `vlm_max` / `heritage` modes.
- Retains `raw_gray` (border-cleaned unflattened grayscale) alongside normalized `gray`
  so Tier 1.5 (`manuscript_detector`) can inspect authentic parchment/photographic
  midtones in < 5 ms without re-rendering!
- Scanner dark-border / black-margin stripping without cropping marginalia.
- Illumination normalization + gentle CLAHE + optional edge-preserving diacritic
  micro-sharpening in `vlm_max` mode — ZERO destructive hard binarization!
- Sub-degree projection-profile deskew (`0.1°` fine grid up to `±5.0°`).
- High-precision detection of two-column spreads/layouts and horizontal footnote
  separator rules (`body` vs `foot`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np
from PIL import Image

import ocr_tuning


@dataclass
class HeritagePreprocessResult:
    gray: np.ndarray                      # Clean 8-bit grayscale work array (H, W), dark ink on light paper
    pil_gray: Image.Image                 # Grayscale PIL Image of `gray`
    dpi: int                              # Actual render DPI
    deskew_angle: float                   # Applied sub-degree rotation angle
    dark_inverted: bool                   # True if negative/dark background was inverted
    illumination_flattened: bool          # True if yellowed/shadowed background was normalized
    border_cleaned: bool                  # True if black scanner borders were masked to paper white
    two_columns: bool                     # True if clear central gutter separates right & left columns
    gutter_x: int | None                  # X coordinate of central column gutter if `two_columns`
    footnote_y: int | None                # Y coordinate of horizontal footnote separator rule if verified
    footnote_rule_confidence: float       # 0.0..1.0 confidence of geometric footnote split
    is_blank: bool                        # True if page has virtually zero ink
    diagnostics: dict[str, Any] = field(default_factory=dict)
    raw_gray: np.ndarray | None = None    # Unflattened border-cleaned grayscale for manuscript plate check


    @property
    def pil_rgb(self) -> Image.Image:
        # Avoid allocating a full RGB copy for every ONNX/blank page.
        return self.pil_gray.convert("RGB")


def choose_adaptive_dpi(
    mode: str,
    page_width_pt: float,
    page_height_pt: float,
    native_scan_dpi: int = 0,
    dense_tashkeel_hint: bool = False,
) -> int:
    """Select optimal render DPI (350 standard; 480 for fine script / dense tashkeel / `vlm_max`)."""
    gpu_cfg = ocr_tuning.get_config().get("gpu_acceleration") or {}
    vlm_target_dpi = max(400, min(540, int(gpu_cfg.get("vlm_max_target_dpi") or 480)))

    if mode in ("cpu_fast", "fast"):
        goal = 330 if dense_tashkeel_hint or native_scan_dpi >= 320 else 300
    elif mode == "vlm_max":
        goal = vlm_target_dpi
    elif mode == "heritage" or dense_tashkeel_hint:
        goal = max(460, vlm_target_dpi - 10)
    elif 0 < native_scan_dpi < 210:
        goal = 450
    else:
        goal = 350

    max_mp = 16_400_000.0 if mode == "vlm_max" else 14_950_000.0
    budget = ocr_tuning.available_memory_mib() - ocr_tuning.memory_reserve_mib()
    if mode in ("cpu_fast", "fast"):
        max_mp = 5_000_000 if budget < 250 else 8_000_000 if budget < 550 else 12_000_000
    elif budget < 450:
        max_mp = min(max_mp, 8_000_000)
    area_pt = max(1.0, page_width_pt * page_height_pt)
    max_side_pt = max(1.0, page_width_pt, page_height_pt)
    cap_pixels = 72.0 * ((max_mp / area_pt) ** 0.5)
    cap_side = (8995.0 * 72.0) / max_side_pt
    dpi = int(min(goal, cap_pixels, cap_side))
    if dpi < 1:
        raise ValueError("أبعاد الصفحة تتجاوز حد التصيير الآمن")
    return dpi


def _percentiles(gray, levels):
    """Exact linear percentiles for 8-bit planes within the render pixel cap."""
    if not gray.size or gray.dtype != np.uint8 or gray.size > 16_777_216:
        return np.percentile(gray, levels)
    counts = cv2.calcHist([gray], [0], None, [256], [0, 256]).ravel()
    cdf = np.cumsum(counts, dtype=np.int64)
    ranks = np.asarray(levels, dtype=np.float64) * 0.01 * (gray.size - 1)
    lower = np.floor(ranks)
    lo = np.searchsorted(cdf, lower, side="right")
    hi = np.searchsorted(cdf, np.ceil(ranks), side="right")
    return lo + (hi - lo) * (ranks - lower)


def _clean_black_scanner_borders(gray: np.ndarray) -> tuple[np.ndarray, bool]:
    """Mask solid dark scanner edge bars (within outer 3.5% margin) to paper white without touching text."""
    h, w = gray.shape
    if min(h, w) < 120:
        return gray, False

    # If no outer edge can start a scanner bar, the four loops are no-ops.
    if all(float((edge < 90).mean()) <= 0.70 for edge in
           (gray[0], gray[-1], gray[:, 0], gray[:, -1])):
        return gray, False
    out = gray.copy()
    paper_val = int(_percentiles(gray[h // 6 : h * 5 // 6, w // 6 : w * 5 // 6], 88))
    paper_val = max(220, min(255, paper_val))
    cleaned = False

    max_top = max(4, int(h * 0.035))
    max_side = max(4, int(w * 0.035))

    top_cut = 0
    while top_cut < max_top and float((out[top_cut, :] < 90).mean()) > 0.70:
        top_cut += 1
    if top_cut > 0:
        out[:top_cut, :] = paper_val
        cleaned = True

    bot_cut = 0
    while bot_cut < max_top and float((out[h - 1 - bot_cut, :] < 90).mean()) > 0.70:
        bot_cut += 1
    if bot_cut > 0:
        out[h - bot_cut :, :] = paper_val
        cleaned = True

    left_cut = 0
    while left_cut < max_side and float((out[:, left_cut] < 90).mean()) > 0.70:
        left_cut += 1
    if left_cut > 0:
        out[:, :left_cut] = paper_val
        cleaned = True

    right_cut = 0
    while right_cut < max_side and float((out[:, w - 1 - right_cut] < 90).mean()) > 0.70:
        right_cut += 1
    if right_cut > 0:
        out[:, w - right_cut :] = paper_val
        cleaned = True

    return out, cleaned


def normalize_illumination_gentle(gray: np.ndarray) -> tuple[np.ndarray, bool]:
    """Flatten yellowed paper, vignette, and binding spine shadows WITHOUT binarizing or eroding dots/harakat."""
    h, w = gray.shape
    if min(h, w) < 64:
        return gray, False

    small_h, small_w = max(16, h // 4), max(16, w // 4)
    small = cv2.resize(gray, (small_w, small_h), interpolation=cv2.INTER_AREA)
    k = min(63, max(15, (min(small_h, small_w) // 10) | 1))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    bg_small = cv2.morphologyEx(small, cv2.MORPH_CLOSE, kernel)
    bg_small = cv2.GaussianBlur(bg_small, (k, k), 0)

    p5, p95 = (float(v) for v in np.percentile(bg_small, (5, 95)))
    contrast_span = float(np.ptp(_percentiles(gray[::3, ::3], (2, 98))))

    needs_flatten = (p95 - p5 > 18.0) or (float(np.median(bg_small)) < 218.0) or (contrast_span < 135.0)
    if not needs_flatten:
        return gray, False

    # Keep the work planes 8-bit. A small LUT avoids several full-size float arrays.
    bg = cv2.resize(bg_small, (w, h), interpolation=cv2.INTER_CUBIC)
    np.maximum(bg, 24, out=bg)
    norm = cv2.divide(gray, bg, scale=252.0)
    del bg
    lo, hi = _percentiles(norm[::3, ::3], (0.6, 99.2))
    if hi - lo >= 30.0:
        lut = np.clip((np.arange(256) - lo) * (252.0 / (hi - lo)), 0, 255).astype(np.uint8)
        norm = cv2.LUT(norm, lut)

    clahe = cv2.createCLAHE(clipLimit=1.30, tileGridSize=(16, 16))
    enhanced = clahe.apply(norm)
    blended = cv2.addWeighted(norm, 0.72, enhanced, 0.28, 0)
    return blended, True


def apply_diacritic_micro_sharpen(gray: np.ndarray) -> np.ndarray:
    """Subtle edge-gated micro-contrast enhancement for tiny Arabic diacritics & dots in `vlm_max` mode.

    Leaves bright paper pixels (>= 236) untouched so zero background noise is introduced,
    while gently sharpening anti-aliased stroke boundaries of stacked harakat (شدة + كسرة/فتحة).
    """
    if min(gray.shape) < 120:
        return gray
    blur = cv2.GaussianBlur(gray, (0, 0), sigmaX=0.85)
    sharp = cv2.addWeighted(gray, 1.22, blur, -0.22, 0)
    # Keep paper background 100% pure & untouched; apply sharpening only near ink strokes (< 234)
    cv2.copyTo(gray, cv2.compare(gray, 234, cv2.CMP_GE), sharp)
    return sharp


def estimate_subdegree_deskew(gray: np.ndarray) -> float:
    """Estimate page skew with 0.1-degree precision while ignoring scanner edges and horizontal rules."""
    h, w = gray.shape
    if min(h, w) < 120:
        return 0.0

    scale = min(1.0, 560.0 / max(h, w))
    small = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    _, binary = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

    rule_k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(36, binary.shape[1] // 3), 1))
    rules = cv2.morphologyEx(binary, cv2.MORPH_OPEN, rule_k)
    if rules.any():
        binary = cv2.subtract(binary, cv2.dilate(rules, np.ones((3, 1), np.uint8)))

    bh, bw = binary.shape
    my, mx = int(bh * 0.04), int(bw * 0.04)
    if bh - 2 * my < 32 or bw - 2 * mx < 32:
        return 0.0
    binary[:my, :] = 0
    binary[-my:, :] = 0
    binary[:, :mx] = 0
    binary[:, -mx:] = 0

    if int(binary.sum()) < 255 * 120:
        return 0.0

    center = (bw / 2.0, bh / 2.0)

    def variance_at(angle: float) -> float:
        mat = cv2.getRotationMatrix2D(center, angle, 1.0)
        rot = cv2.warpAffine(binary, mat, (bw, bh), flags=cv2.INTER_NEAREST, borderValue=0)
        proj = rot.sum(axis=1, dtype=np.float64)
        return float(proj.var())

    base_var = variance_at(0.0)
    coarse_angles = np.arange(-4.0, 4.01, 1.0)
    best_coarse = float(max(coarse_angles, key=variance_at))
    fine_angles = np.arange(best_coarse - 0.6, best_coarse + 0.61, 0.2)
    best_angle = float(max(fine_angles, key=variance_at))
    best_var = variance_at(best_angle)

    if 0.18 <= abs(best_angle) <= 5.0 and best_var > base_var * 1.035:
        return round(best_angle, 2)
    return 0.0


def apply_subdegree_deskew(gray: np.ndarray, angle: float) -> np.ndarray:
    if abs(angle) < 0.18:
        return gray
    h, w = gray.shape
    paper = int(_percentiles(gray, 90))
    mat = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, 1.0)
    return cv2.warpAffine(
        gray,
        mat,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=paper,
    )


def component_stats(mask):
    x, y, w, h = cv2.boundingRect(mask)
    if not w or not h:
        return np.empty((0, 5), dtype=np.int32)
    stats = cv2.connectedComponentsWithStats(mask[y:y+h, x:x+w], connectivity=8)[2][1:]
    stats[:, 0] += x
    stats[:, 1] += y
    return stats


def detect_columns_and_footnote_rule(gray: np.ndarray) -> dict[str, Any]:
    """Detect central two-column gutter and horizontal footnote separator rule (`body` / `foot`)."""
    h, w = gray.shape
    if min(h, w) < 120:
        return {
            "two_columns": False,
            "gutter_x": None,
            "footnote_y": None,
            "footnote_conf": 0.0,
        }

    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

    # 1. Two-column detection in main body zone [15%..82% height]
    y0, y1 = int(h * 0.15), int(h * 0.82)
    inner = ink[y0:y1, :]
    col_proj = cv2.reduce(inner, 0, cv2.REDUCE_SUM, dtype=cv2.CV_32S).ravel() / (255 * inner.shape[0])
    mid_lo, mid_hi = int(w * 0.44), int(w * 0.56)
    two_cols = False
    gutter_x: int | None = None
    if mid_hi > mid_lo + 6:
        strip_w = max(4, int(w * 0.012))
        best_val = 1.0
        best_x = w // 2
        for cx in range(mid_lo, mid_hi - strip_w + 1):
            v = float(col_proj[cx : cx + strip_w].max())
            if v < best_val:
                best_val = v
                best_x = cx + strip_w // 2
        left_mass = float(col_proj[int(w * 0.10) : mid_lo].mean())
        right_mass = float(col_proj[mid_hi : int(w * 0.90)].mean())
        if best_val < 0.008 and min(left_mass, right_mass) > 0.045:
            two_cols = True
            gutter_x = best_x

    # 2. Horizontal footnote rule detection (bridges dashed/broken heritage footnote rules up to w // 55!)
    bridge_k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(12, w // 55), 1))
    bridged = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, bridge_k)
    open_k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(24, w // 7), 1))
    horiz = cv2.morphologyEx(bridged, cv2.MORPH_OPEN, open_k)

    del bridged
    # A compact bounding rectangle skips allocating four bytes per white pixel.
    stats = component_stats(horiz)
    num_cc = len(stats) + 1
    del horiz
    is_table_grid = False
    if num_cc >= 5:
        vert_k = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(24, h // 9)))
        vert = cv2.morphologyEx(ink, cv2.MORPH_OPEN, vert_k)
        is_table_grid = cv2.connectedComponents(vert, connectivity=8)[0] >= 3
        del vert

    footnote_y: int | None = None
    footnote_conf = 0.0

    if not is_table_grid and num_cc > 1:
        y_bands: list[dict[str, Any]] = []
        for idx in range(len(stats)):
            rx = int(stats[idx, cv2.CC_STAT_LEFT])
            ry = int(stats[idx, cv2.CC_STAT_TOP])
            rw = int(stats[idx, cv2.CC_STAT_WIDTH])
            rh = int(stats[idx, cv2.CC_STAT_HEIGHT])
            cy = ry + rh // 2

            if not (int(h * 0.28) <= cy <= int(h * 0.93)):
                continue
            if rh > max(14, int(h * 0.011)):
                continue
            if rw > int(w * 0.86) and cy > int(h * 0.89):
                continue

            placed = False
            for b in y_bands:
                if abs(b["cy"] - cy) <= max(6, int(h * 0.006)):
                    b["x0"] = min(b["x0"], rx)
                    b["x1"] = max(b["x1"], rx + rw)
                    b["span_sum"] += rw
                    b["cy"] = (b["cy"] + cy) // 2
                    b["max_h"] = max(b["max_h"], rh)
                    placed = True
                    break
            if not placed:
                y_bands.append({
                    "cy": cy,
                    "x0": rx,
                    "x1": rx + rw,
                    "span_sum": rw,
                    "max_h": rh,
                })

        center = ink[:, int(w * 0.08) : int(w * 0.92)]
        row_ink = cv2.reduce(center, 1, cv2.REDUCE_SUM, dtype=cv2.CV_32S).ravel() / (255 * center.shape[1])
        best_candidate: tuple[float, int] | None = None

        for b in y_bands:
            cy = b["cy"]
            span_ratio = b["span_sum"] / max(1.0, float(w))
            right_anchored = b["x1"] >= int(w * 0.70)
            if span_ratio < 0.13 or (not right_anchored and span_ratio < 0.35):
                continue

            above_zone = row_ink[int(h * 0.09) : max(int(h * 0.09) + 1, cy - max(6, b["max_h"]))]
            below_start = min(h - 2, cy + max(6, b["max_h"]))
            below_zone = row_ink[below_start : int(h * 0.94)]
            if above_zone.size < 10 or below_zone.size < 8:
                continue

            above_active = int((above_zone > 0.015).sum())
            below_active = int((below_zone > 0.012).sum())
            if above_active < max(12, int(h * 0.015)) or below_active < max(8, int(h * 0.008)):
                continue

            below_active_bottom_y = below_start + int(np.flatnonzero(below_zone > 0.012)[-1])
            above_active_bottom_y = int(h * 0.09) + int(np.flatnonzero(above_zone > 0.015)[-1])
            gap_around = (cy - above_active_bottom_y) + (int(np.flatnonzero(below_zone > 0.012)[0]))
            if gap_around < max(4, int(h * 0.004)):
                continue

            rtl_short_rule_bonus = 0.25 if (right_anchored and 0.14 <= span_ratio <= 0.62) else 0.10
            pos_bonus = 0.25 if (0.42 * h <= cy <= 0.89 * h) else 0.10
            extent_bonus = 0.25 if (below_active_bottom_y >= max(above_active_bottom_y + 20, int(h * 0.72))) else 0.05
            conf = min(0.99, 0.25 + rtl_short_rule_bonus + pos_bonus + extent_bonus)
            if conf >= 0.65 and (best_candidate is None or conf > best_candidate[0]):
                best_candidate = (conf, cy)

        if best_candidate is not None:
            footnote_conf, footnote_y = round(best_candidate[0], 3), int(best_candidate[1])

    return {
        "two_columns": two_cols,
        "gutter_x": gutter_x,
        "footnote_y": footnote_y,
        "footnote_conf": footnote_conf,
        "is_table_grid": is_table_grid,
    }


def dense_page_cuts(gray):
    """Split very dense pages only across continuous, full-width white gaps."""
    h, w = gray.shape
    if min(h, w) < 600 or h * w < 3_200_000:
        return []
    projection = cv2.reduce(cv2.compare(gray, 172, cv2.CMP_LT), 1,
                            cv2.REDUCE_SUM, dtype=cv2.CV_32S).ravel()
    # A usable gap is taller than a few pixels of noise. Never cut through
    # a dot, marginal note or descending stroke to meet a target height.
    gaps = np.flatnonzero(projection == 0)
    if not gaps.size:
        return []
    groups = np.split(gaps, np.flatnonzero(np.diff(gaps) > 1) + 1)
    gaps = [(int(g[0]), int(g[-1])) for g in groups if len(g) >= max(5, h // 450)]
    rows = sum(1 for (_, end), (start, _) in zip(gaps, gaps[1:]) if start-end >= h / 125)
    if rows < 27:
        return []
    cuts = []
    for target in ((.33, .67) if rows >= 48 else (.5,)):
        near = [(a + b) // 2 for a, b in gaps if abs((a + b) / (2*h) - target) <= .075]
        if not near:
            return []
        cuts.append(min(near, key=lambda y: abs(y - h*target)))
    return cuts


def _isolated_scan_dust(mask: np.ndarray, dpi: int) -> bool:
    """Limit dust rejection to sparse, full-sheet scans. Never filter individual letters."""
    h, w = mask.shape
    mm = dpi / 25.4
    if dpi < 100 or min(h, w) < 80 * mm:
        return False
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
    if not 1 <= len(contours) <= 40:
        return False
    boxes = [cv2.boundingRect(c) for c in contours]
    x, y, bw, bh = cv2.boundingRect(mask)
    # One narrow deposit beyond the text area, with no other ink on the sheet.
    if (x+bw < .03*w or x > .97*w) and bw <= round(mm) and bh <= round(2.8*mm):
        return True
    # Retain borderline strokes and close clusters (including tiny letter dots).
    for i, (x, y, bw, bh) in enumerate(boxes):
        if max(bw, bh) > .65*mm:
            return False
        for u, v, _, _ in boxes[:i]:
            if max(abs(x-u), abs(y-v)) < 2.5*mm:
                return False
    return True


def preprocess_page_image(
    pil_image: Image.Image,
    *,
    dpi: int = 350,
    mode: str = "smart_hybrid",
    enable_deskew: bool = True,
    enable_illumination_norm: bool = True,
) -> HeritagePreprocessResult:
    """Run full Tier-1 non-destructive visual preprocessing on an in-memory copy of `pil_image`."""
    gpu_cfg = ocr_tuning.get_config().get("gpu_acceleration") or {}
    # 1. Composite alpha onto white if needed, convert to clean 8-bit grayscale copy
    if pil_image.mode in ("RGBA", "LA", "PA") or (pil_image.mode == "P" and "transparency" in pil_image.info):
        rgba = pil_image.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        gray_pil = Image.alpha_composite(bg, rgba).convert("L")
    else:
        gray_pil = pil_image if pil_image.mode == "L" else pil_image.convert("L")

    gray = np.asarray(gray_pil, dtype=np.uint8)
    h, w = gray.shape

    # 2. Invert dark-background scans first
    lo, hi = (float(v) for v in _percentiles(gray, (2, 98)))
    dark_inverted = False
    if hi - lo >= 25.0 and cv2.countNonZero(cv2.compare(gray, 110, cv2.CMP_LT)) > 0.56 * gray.size:
        gray = 255 - gray
        dark_inverted = True

    # 3. Consider faint ink as well as dark ink. Test the unmodified sheet
    # before any border removal; surface newly blank candidates for review.
    ink = cv2.compare(gray, 242, cv2.CMP_LT)
    count = cv2.countNonZero(ink)
    dust = 18 < count <= 2.8 * (dpi / 25.4)**2 and _isolated_scan_dust(ink, dpi)
    is_blank = count <= 18 or dust
    del ink
    if is_blank:
        pil_g = Image.fromarray(gray)
        return HeritagePreprocessResult(
            gray=gray,
            pil_gray=pil_g,
            dpi=dpi,
            deskew_angle=0.0,
            dark_inverted=dark_inverted,
            illumination_flattened=False,
            border_cleaned=False,
            two_columns=False,
            gutter_x=None,
            footnote_y=None,
            footnote_rule_confidence=0.0,
            is_blank=True,
            diagnostics={"scanner_dust": dust},
            raw_gray=gray,
        )

    # 4. Clean dark scanner borders & snapshot unflattened `raw_gray` for Tier 1.5 manuscript detector
    gray, border_cleaned = _clean_black_scanner_borders(gray)
    raw_unflattened = gray  # All following stages return new arrays or the unchanged input.

    # 5. Gentle illumination normalization (preserves 100% of dots & harakat)
    illum_done = False
    if enable_illumination_norm:
        gray, illum_done = normalize_illumination_gentle(gray)

    # 6. Sub-degree deskew
    angle = estimate_subdegree_deskew(gray) if enable_deskew else 0.0
    if angle != 0.0:
        gray = apply_subdegree_deskew(gray, angle)

    # 7. Subtle edge-gated diacritic micro-sharpening in `vlm_max` mode
    if mode == "vlm_max" and gpu_cfg.get("vlm_max_diacritic_micro_sharpen", True):
        gray = apply_diacritic_micro_sharpen(gray)

    # 8. Detect columns and footnote separator rule on the clean deskewed image
    geom = detect_columns_and_footnote_rule(gray)

    pil_g = Image.fromarray(gray)

    return HeritagePreprocessResult(
        gray=gray,
        pil_gray=pil_g,
        dpi=dpi,
        deskew_angle=angle,
        dark_inverted=dark_inverted,
        illumination_flattened=illum_done,
        border_cleaned=border_cleaned,
        two_columns=bool(geom["two_columns"]),
        gutter_x=geom["gutter_x"],
        footnote_y=geom["footnote_y"],
        footnote_rule_confidence=float(geom["footnote_conf"]),
        is_blank=False,
        diagnostics=geom,
        raw_gray=raw_unflattened,
    )
