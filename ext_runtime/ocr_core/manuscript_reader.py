# -*- coding: utf-8 -*-
"""Tier 3.5: Paleographic Old Arabic Manuscript Reader & Angled Marginalia Transcriber.

Designed for Shamela Mutawwara 3.2 to convert unclear historical Arabic manuscripts
(including microfilm/parchment scans with water blotches, wormholes, faint ink, bleed-through,
tapering colophons, and 20°-65° angled marginalia / hawashi) into clean, loop-free Arabic text.

Key Innovations:
1. Peripheral Printed Frame Separation: Detects when a manuscript folio is inset on a printed
   edition page (e.g., running header above + documentary caption below), reading printed
   captions cleanly while isolating the interior manuscript folio.
2. Distance-Transform Blotch & Microfilm-Bar Neutralization: Suppresses thick solid-black
   microfilm borders and moisture/ink blotches (`distanceTransform >= 18 px`) while leaving
   100% of reed-pen (`قلم القصب`) strokes and dots (`<= 11 px` half-width) untouched.
3. Angled Marginalia (`الحواشي المائلة`) Isolation & Auto-Deskew: Uses `layout.onnx` (`marginalia`)
   + oriented connected-component clusters in folio margins to extract angled hawashi, rotate
   them horizontal via projection-variance + Waraqa orientation scoring, mask them from the
   main `matn`, and transcribe them into structured margin notes.
4. Full-Resolution Valley-Cut Band Tiling (4-5 lines/band at < 1.3 MP): Prevents Nuqta's 2.4 MP
   whole-page downscaling from blurring tiny manuscript strokes and eliminates 3,584-token
   generation loops by bounding each parallel GPU VLM band to an adaptive token budget.
"""
from __future__ import annotations

import math
import statistics
import threading
import unicodedata
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image
from rapidfuzz.distance import Levenshtein as Lev

import manuscript_detector
import ocr_arbitrate
import preprocess_heritage

_BASE = Path(__file__).resolve().parent
_TURATH_MODELS = _BASE / "models" / "turath"
_LAYOUT_LOCK = threading.Lock()
_LAYOUT_DETECTOR = None


def _get_layout_detector():
    """Lazy thread-safe loader for 20-class turath `layout.onnx` (`matn`, `sharh`, `marginalia`, ...)."""
    global _LAYOUT_DETECTOR
    layout_path = _TURATH_MODELS / "layout.onnx"
    if not layout_path.is_file():
        return None
    with _LAYOUT_LOCK:
        if _LAYOUT_DETECTOR is None:
            try:
                from waraqa.book.layout_detector import LayoutDetector
                _LAYOUT_DETECTOR = LayoutDetector(layout_path, threshold=0.28, threads=2)
            except Exception:
                _LAYOUT_DETECTOR = False
        return _LAYOUT_DETECTOR if _LAYOUT_DETECTOR is not False else None


def is_manuscript_for_reading(
    *,
    pdf_path: str | Path | None,
    page_no: int,
    raw_gray: np.ndarray,
    norm_gray: np.ndarray,
    layer_text: str = "",
    pdf_images_count: int = 0,
    uncovered_image: bool = False,
    precomputed_waraqa_lines: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Detect whether a page is a handwritten Arabic manuscript that should use `manuscript_reader`.

    Unlike `manuscript_detector.detect_manuscript_page` (which returns False when `manuscript_filter.enabled`
    is False so pages aren't skipped), this probe forces `skip_enabled_override=True` purely to *identify*
    handwritten manuscript pages (including `reason == 'handwritten_content'`) for specialized reading!
    """
    verdict = manuscript_detector.detect_manuscript_page(
        pdf_path=pdf_path,
        page_no=page_no,
        raw_gray=raw_gray,
        norm_gray=norm_gray,
        layer_text=layer_text,
        pdf_images_count=pdf_images_count,
        uncovered_image=uncovered_image,
        precomputed_waraqa_lines=precomputed_waraqa_lines,
        skip_enabled_override=True,
        reading_probe=True,
    )
    is_ms = bool(
        verdict.get("is_manuscript")
        or verdict.get("reason") in ("handwritten_content", "handwritten_manuscript_folio", "captioned_manuscript_plate")
    )
    return {
        "is_handwritten_manuscript": is_ms,
        "detector_verdict": verdict,
    }


def _separate_printed_margins_and_folio_box(
    raw_gray: np.ndarray,
    norm_gray: np.ndarray,
    reader,
) -> tuple[list[str], tuple[int, int, int, int], list[str]]:
    """Isolate top printed header & bottom printed plate caption from the interior manuscript folio ROI."""
    import turath

    h, w = norm_gray.shape
    rh, rw = raw_gray.shape
    sx, sy = rw / max(1.0, float(w)), rh / max(1.0, float(h))

    boxes = turath.detect_lines(reader, norm_gray)
    boxes_sorted = sorted(boxes, key=lambda b: (b[1] + b[3]) / 2.0)

    top_printed_boxes: list[tuple[int, int, int, int]] = []
    bot_printed_boxes: list[tuple[int, int, int, int]] = []

    # Probe top 3 and bottom 4 candidate peripheral lines (plus layout.onnx page_header/caption regions!)
    det = _get_layout_detector()
    layout_captions: list[tuple[float, float, float, float]] = []
    layout_headers: list[tuple[float, float, float, float]] = []
    if det is not None:
        try:
            for r in det.detect(Image.fromarray(norm_gray).convert("RGB")):
                if r.label == "caption" and r.score >= 0.60 and r.box[1] >= h * 0.74:
                    layout_captions.append(r.box)
                elif r.label == "page_header" and r.score >= 0.60 and r.box[3] <= h * 0.16:
                    layout_headers.append(r.box)
        except Exception:
            pass

    probe_indices: list[int] = []
    for idx in range(len(boxes_sorted)):
        b = boxes_sorted[idx]
        cx, cy = (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0
        in_lh = any(lb[0] - 12 <= cx <= lb[2] + 12 and lb[1] - 12 <= cy <= lb[3] + 12 for lb in layout_headers)
        in_lc = any(lb[0] - 12 <= cx <= lb[2] + 12 and lb[1] - 12 <= cy <= lb[3] + 12 for lb in layout_captions)
        if (idx < 3 and cy <= h * 0.14) or in_lh:
            probe_indices.append(idx)
        elif (idx >= max(0, len(boxes_sorted) - 4) and cy >= h * 0.78) or in_lc:
            probe_indices.append(idx)

    top_headers: list[str] = []
    bot_captions: list[str] = []
    folio_y0 = 0
    folio_y1 = h

    if probe_indices:
        crops = []
        valid_meta = []
        for idx in probe_indices:
            x0, y0, x1, y1 = (max(0, int(v)) for v in boxes_sorted[idx])
            x1, y1 = min(w, x1), min(h, y1)
            if x1 - x0 >= 10 and y1 - y0 >= 8:
                crops.append(norm_gray[y0:y1, x0:x1])
                valid_meta.append((idx, (x0, y0, x1, y1)))
        if crops:
            reader.dims = []
            recs = reader.recognize(crops, crop=False, split=False)
            for (idx, (x0, y0, x1, y1)), rec in zip(valid_meta, recs):
                txt = ocr_arbitrate.canonicalize_arabic_marks((rec.text or "").strip())
                conf = float(rec.confidence) * 100.0
                if not txt:
                    continue
                rx0, ry0 = max(0, int(x0 * sx)), max(0, int(y0 * sy))
                rx1, ry1 = min(rw, max(rx0 + 1, int(x1 * sx))), min(rh, max(ry0 + 1, int(y1 * sy)))
                patch = raw_gray[ry0:ry1, rx0:rx1]
                mid_ratio = float(((patch >= 138) & (patch <= 239)).mean()) if patch.size else 0.0
                cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
                in_lc = any(lb[0] - 16 <= cx <= lb[2] + 16 and lb[1] - 16 <= cy <= lb[3] + 16 for lb in layout_captions)
                is_cap_phrase = manuscript_detector._has_plate_caption_phrase(txt)
                is_clean_printed = (
                    (conf >= 85.0 and mid_ratio < 0.14 and len(txt) <= 95)
                    or ((in_lc or is_cap_phrase) and conf >= 76.0 and len(txt) <= 95)
                )
                if is_clean_printed:
                    if cy <= h * 0.15:
                        top_headers.append(txt)
                        top_printed_boxes.append((x0, y0, x1, y1))
                        folio_y0 = max(folio_y0, min(h - 32, y1 + 8))
                    elif cy >= h * 0.76 or in_lc or is_cap_phrase:
                        bot_captions.append(txt)
                        bot_printed_boxes.append((x0, y0, x1, y1))
                        folio_y1 = min(folio_y1, max(folio_y0 + 64, y0 - 8))

    # Tighten horizontal bounds of `folio_roi` around actual interior ink/plate
    sub = norm_gray[folio_y0:folio_y1, :]
    ink_sub = sub < 215
    if ink_sub.any():
        cols = np.flatnonzero(ink_sub.mean(axis=0) > 0.004)
        rows = np.flatnonzero(ink_sub.mean(axis=1) > 0.004)
        if len(cols) >= 2 and len(rows) >= 2:
            pad_x = max(12, int(w * 0.015))
            pad_y = max(10, int(h * 0.010))
            fx0 = max(0, int(cols[0]) - pad_x)
            fx1 = min(w, int(cols[-1]) + 1 + pad_x)
            fy0 = max(folio_y0, folio_y0 + int(rows[0]) - pad_y)
            fy1 = min(folio_y1, folio_y0 + int(rows[-1]) + 1 + pad_y)
            if fx1 - fx0 >= int(w * 0.28) and fy1 - fy0 >= int(h * 0.20):
                return top_headers, (fx0, fy0, fx1, fy1), bot_captions

    return top_headers, (0, folio_y0, w, folio_y1), bot_captions


def enhance_manuscript_folio(folio_gray: np.ndarray) -> np.ndarray:
    """Neutralize thick solid-black microfilm blotches/bars & restore faint manuscript stroke contrast."""
    h, w = folio_gray.shape
    if min(h, w) < 48:
        return folio_gray

    work = folio_gray.copy()
    paper_tone = int(np.clip(np.percentile(work, 82), 215, 250))

    # 1. Strip thin/thick vertical or horizontal solid black microfilm frame bars near outer 7% edges
    dark = (work < 85).astype(np.uint8) * 255
    edge_w = max(8, int(w * 0.075))
    edge_h = max(8, int(h * 0.055))

    # Vertical microfilm edge bars (e.g., right black bar on p. 122)
    v_kern = cv2.getStructuringElement(cv2.MORPH_RECT, (3, max(45, h // 5)))
    v_bars = cv2.morphologyEx(dark, cv2.MORPH_OPEN, v_kern)
    if v_bars.any():
        v_mask = np.zeros_like(dark)
        v_mask[:, :edge_w] = v_bars[:, :edge_w]
        v_mask[:, w - edge_w :] = v_bars[:, w - edge_w :]
        if v_mask.any():
            v_mask = cv2.dilate(v_mask, np.ones((5, 5), np.uint8), iterations=1)
            work[v_mask > 0] = paper_tone

    # 2. Distance-Transform Solid Blotch Core Suppression:
    # Reed-pen strokes even at 500 DPI have half-width <= 12 px, whereas huge solid black water/ink
    # blotches (like top-left & bottom-left of p. 121 and bottom-left of p. 122) have interior cores >= 19 px!
    dark_strict = (work < 72).astype(np.uint8)
    dist = cv2.distanceTransform(dark_strict, cv2.DIST_L2, 5)
    min_blotch_radius = max(17.0, min(28.0, min(h, w) * 0.012))
    blotch_seeds = (dist >= min_blotch_radius).astype(np.uint8)
    if blotch_seeds.any():
        # Expand blotch core back out to its dark connected ring (`work < 128`) while leaving nearby strokes untouched!
        rad_px = max(11, int(round(min_blotch_radius * 1.12)))
        kern = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * rad_px + 1, 2 * rad_px + 1))
        blotch_mask = cv2.dilate(blotch_seeds * 255, kern, iterations=1)
        work[(blotch_mask > 0) & (work < 132)] = paper_tone

    # 3. Gentle Background Illumination Flattening + CLAHE + Edge-Gated Stroke Micro-Sharpening
    bg_k = min(75, max(21, (min(h, w) // 14) | 1))
    small = cv2.resize(work, (max(32, w // 3), max(32, h // 3)), interpolation=cv2.INTER_AREA)
    sk = max(9, (bg_k // 3) | 1)
    bg_s = cv2.morphologyEx(small, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (sk, sk)))
    bg_s = cv2.GaussianBlur(bg_s, (sk, sk), 0)
    bg = cv2.resize(bg_s, (w, h), interpolation=cv2.INTER_CUBIC)
    np.maximum(bg, 32, out=bg)
    norm = cv2.divide(work, bg, scale=248.0)

    lo, hi = np.percentile(norm[::2, ::2], (1.0, 98.5))
    if hi - lo >= 28.0:
        norm = np.clip((norm.astype(np.float32) - lo) * (248.0 / (hi - lo)), 0, 255).astype(np.uint8)

    clahe = cv2.createCLAHE(clipLimit=1.65, tileGridSize=(16, 16))
    enh = clahe.apply(norm)
    blended = cv2.addWeighted(norm, 0.68, enh, 0.32, 0)

    # Edge-gated unsharp mask on ink strokes (< 228) only — keeps background 100% noise-free!
    blur = cv2.GaussianBlur(blended, (0, 0), sigmaX=0.95)
    sharp = cv2.addWeighted(blended, 1.32, blur, -0.32, 0)
    cv2.copyTo(blended, cv2.compare(blended, 228, cv2.CMP_GE), sharp)
    return sharp


def _deskew_marginalia_crop(crop_gray: np.ndarray, reader) -> tuple[np.ndarray, float]:
    """Find the rotation angle in [-65°..+65°] (plus 180° flip check) that makes angled marginalia horizontal."""
    h, w = crop_gray.shape
    if min(h, w) < 28:
        return crop_gray, 0.0

    _, binary = cv2.threshold(crop_gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    if int(binary.sum()) < 255 * 40:
        return crop_gray, 0.0

    diag = int(math.ceil(math.hypot(h, w))) + 8
    pad_y = (diag - h) // 2
    pad_x = (diag - w) // 2
    padded_bin = cv2.copyMakeBorder(binary, pad_y, pad_y, pad_x, pad_x, cv2.BORDER_CONSTANT, value=0)
    ph, pw = padded_bin.shape
    center = (pw / 2.0, ph / 2.0)

    def proj_score(ang: float) -> float:
        M = cv2.getRotationMatrix2D(center, ang, 1.0)
        rot = cv2.warpAffine(padded_bin, M, (pw, ph), flags=cv2.INTER_NEAREST, borderValue=0)
        proj = rot.sum(axis=1, dtype=np.float64)
        return float(proj.var())

    coarse = [a for a in range(-64, 65, 4) if abs(a) >= 14]
    if not coarse:
        return crop_gray, 0.0
    base_v = proj_score(0.0)
    best_c = max(coarse, key=proj_score)
    fine = [best_c + d for d in (-3.0, -2.0, -1.0, 0.0, 1.0, 2.0, 3.0)]
    best_ang = float(max(fine, key=proj_score))
    best_v = proj_score(best_ang)
    if best_v < base_v * 1.18:
        return crop_gray, 0.0

    paper = int(np.percentile(crop_gray, 88))
    padded_g = cv2.copyMakeBorder(crop_gray, pad_y, pad_y, pad_x, pad_x, cv2.BORDER_CONSTANT, value=paper)
    M = cv2.getRotationMatrix2D(center, best_ang, 1.0)
    rot_g = cv2.warpAffine(padded_g, M, (pw, ph), flags=cv2.INTER_CUBIC, borderValue=paper)

    # Trim excess paper border around rotated marginalia
    ink = rot_g < 220
    if ink.any():
        rs = np.flatnonzero(ink.any(axis=1))
        cs = np.flatnonzero(ink.any(axis=0))
        rot_g = rot_g[max(0, int(rs[0]) - 10) : min(ph, int(rs[-1]) + 11), max(0, int(cs[0]) - 12) : min(pw, int(cs[-1]) + 13)]

    # Check upright (0°) vs upside-down (180°) via fast Waraqa confidence probe
    try:
        rot_180 = cv2.rotate(rot_g, cv2.ROTATE_180)
        r0, r180 = reader.recognize([rot_g, rot_180], crop=True, split=True)
        s0 = len((r0.text or "").strip()) * float(r0.confidence)
        s180 = len((r180.text or "").strip()) * float(r180.confidence)
        if s180 > max(4.0, s0 * 1.25):
            return rot_180, round(best_ang + 180.0, 1)
    except Exception:
        pass

    return rot_g, round(best_ang, 1)


def _detect_nested_diagonal_marginalia(
    folio_gray: np.ndarray,
    reader,
) -> tuple[np.ndarray, list[np.ndarray]]:
    """Detect diagonal (`20°..70°`) marginalia wedges nested inside folio corners/margins (e.g. 42° hawashi).

    Masks ONLY the tilted connected-component pixels (plus tiny 2px halo) to paper white so adjacent
    horizontal centered title lines are NEVER clipped!
    """
    import turath

    h, w = folio_gray.shape
    if min(h, w) < 240:
        return folio_gray, []

    # Horizontal DBNet line boxes mark where horizontal matn lines already sit
    horiz_boxes = [
        b for b in turath.detect_lines(reader, folio_gray)
        if (b[2] - b[0]) >= max(45, int(w * 0.16)) and (b[2] - b[0]) > 2.2 * max(1.0, b[3] - b[1])
    ]

    _, bin_inv = cv2.threshold(folio_gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # Lightly connect letters along diagonal baselines without merging horizontal lines
    num_cc, labels, stats, _ = cv2.connectedComponentsWithStats(bin_inv, connectivity=8)
    if num_cc <= 12:
        return folio_gray, []

    diag_items: list[tuple[int, float, float, float, tuple[int, int, int, int]]] = []
    for cid in range(1, num_cc):
        area = int(stats[cid, cv2.CC_STAT_AREA])
        if not (38 <= area <= int(0.025 * h * w)):
            continue
        x = int(stats[cid, cv2.CC_STAT_LEFT])
        y = int(stats[cid, cv2.CC_STAT_TOP])
        bw = int(stats[cid, cv2.CC_STAT_WIDTH])
        bh = int(stats[cid, cv2.CC_STAT_HEIGHT])
        if bw < 12 or bh < 12:
            continue
        cx, cy = x + bw / 2.0, y + bh / 2.0
        # Must sit in outer left/right 44% margin zones (where hawashi are written) and NOT inside a wide horizontal matn box
        if int(w * 0.44) <= cx <= int(w * 0.56):
            continue
        if any(hb[0] + 6 <= cx <= hb[2] - 6 and hb[1] + 2 <= cy <= hb[3] - 2 for hb in horiz_boxes):
            continue

        pts = np.column_stack(np.nonzero(labels[y : y + bh, x : x + bw] == cid))
        if len(pts) < 25:
            continue
        # PCA principal axis orientation (in degrees relative to horizontal x-axis)
        pts_xy = pts[:, ::-1].astype(np.float32)
        mean = pts_xy.mean(axis=0)
        centered = pts_xy - mean
        cov = np.cov(centered, rowvar=False)
        if cov.ndim != 2:
            continue
        eigvals, eigvecs = np.linalg.eigh(cov)
        l_min, l_maj = float(max(1e-3, eigvals[0])), float(max(1e-3, eigvals[1]))
        elongation = (l_maj / l_min) ** 0.5
        if elongation < 2.25:
            continue
        vx, vy = float(eigvecs[0, 1]), float(eigvecs[1, 1])
        ang_deg = math.degrees(math.atan2(vy, vx))
        if ang_deg > 90.0:
            ang_deg -= 180.0
        elif ang_deg <= -90.0:
            ang_deg += 180.0
        if 20.0 <= abs(ang_deg) <= 72.0:
            diag_items.append((cid, ang_deg, cx, cy, (x, y, x + bw, y + bh)))

    if len(diag_items) < 5:
        return folio_gray, []

    # Cluster diagonal items by spatial proximity (`dist <= 0.16 * max(w, h)`) and angle coherence (`|da| <= 16°`)
    used = [False] * len(diag_items)
    max_dist = 0.17 * max(w, h)
    cleaned = folio_gray.copy()
    paper = int(np.percentile(cleaned, 86))
    marg_crops: list[np.ndarray] = []

    wedges = []
    for i in range(len(diag_items)):
        if used[i]:
            continue
        cluster = [i]
        used[i] = True
        q = [i]
        while q:
            cur = q.pop()
            _, a1, x1, y1, _ = diag_items[cur]
            for j in range(len(diag_items)):
                if used[j]:
                    continue
                _, a2, x2, y2, _ = diag_items[j]
                if abs(a1 - a2) <= 16.0 and math.hypot(x1 - x2, y1 - y2) <= max_dist:
                    used[j] = True
                    cluster.append(j)
                    q.append(j)

        if len(cluster) < 5:
            continue
        # Valid diagonal marginalia block found! Build bounding box + include nearby small dots/strokes inside its hull
        ux0 = max(0, min(diag_items[k][4][0] for k in cluster) - 14)
        uy0 = max(0, min(diag_items[k][4][1] for k in cluster) - 14)
        ux1 = min(w, max(diag_items[k][4][2] for k in cluster) + 14)
        uy1 = min(h, max(diag_items[k][4][3] for k in cluster) + 14)
        if ux1 - ux0 < 50 or uy1 - uy0 < 50:
            continue

        # Build convex hull around the diagonal cluster components so ONLY the diagonal wedge is extracted & masked!
        hull_pts = []
        for k in cluster:
            bx0, by0, bx1, by1 = diag_items[k][4]
            hull_pts.extend([[bx0, by0], [bx1, by0], [bx1, by1], [bx0, by1]])
        hull = cv2.convexHull(np.array(hull_pts, dtype=np.int32))
        wedge_mask = np.zeros((h, w), dtype=np.uint8)
        cv2.fillConvexPoly(wedge_mask, hull, 255)
        wedge_mask = cv2.dilate(wedge_mask, np.ones((11, 11), np.uint8), iterations=1)
        # Never mask pixels inside detected horizontal matn line boxes!
        for hb in horiz_boxes:
            hx0, hy0, hx1, hy1 = (max(0, int(v)) for v in hb)
            wedge_mask[hy0:hy1, hx0:hx1] = 0

        # Distinct slope clusters can describe the same note. Merge their
        # ink masks before deskewing, preserving dots outside the intersection.
        ink = cv2.bitwise_and(wedge_mask, bin_inv)
        if not cv2.countNonZero(ink):
            continue
        for index in range(len(wedges) - 1, -1, -1):
            other = wedges[index]
            common = cv2.countNonZero(cv2.bitwise_and(ink, other))
            if common >= 0.5 * min(cv2.countNonZero(ink), cv2.countNonZero(other)):
                ink = cv2.bitwise_or(ink, wedges.pop(index))
        wedges.append(ink)

    for ink in wedges:
        mask = cv2.dilate(ink, np.ones((5, 5), np.uint8))
        for hb in horiz_boxes:
            hx0, hy0, hx1, hy1 = (max(0, int(v)) for v in hb)
            mask[hy0:hy1, hx0:hx1] = 0
        ux0, uy0, bw, bh = cv2.boundingRect(mask)
        ux1, uy1 = ux0 + bw, uy0 + bh
        sub_clean = np.full((bh, bw), paper, dtype=np.uint8)
        sub_mask = mask[uy0:uy1, ux0:ux1] > 0
        sub_clean[sub_mask] = folio_gray[uy0:uy1, ux0:ux1][sub_mask]
        deskewed, _ang = _deskew_marginalia_crop(sub_clean, reader)
        marg_crops.append(deskewed)
        cleaned[mask > 0] = paper

    return cleaned, marg_crops


def _extract_marginalia_regions(
    folio_gray: np.ndarray,
    reader,
) -> tuple[np.ndarray, list[np.ndarray]]:
    """Detect peripheral/angled `marginalia` via `layout.onnx` AND geometric diagonal stroke clustering."""
    cleaned, diag_crops = _detect_nested_diagonal_marginalia(folio_gray, reader)
    det = _get_layout_detector()
    if det is None:
        return cleaned, diag_crops

    h, w = cleaned.shape
    try:
        regions = det.detect(Image.fromarray(cleaned).convert("RGB"))
    except Exception:
        return cleaned, diag_crops

    matn_boxes = [r.box for r in regions if r.label in ("matn", "text", "sharh") and r.score >= 0.35]
    marg_regions = [r for r in regions if r.label == "marginalia" and r.score >= 0.32]
    if not marg_regions:
        return cleaned, diag_crops

    paper = int(np.percentile(cleaned, 86))
    marg_crops: list[np.ndarray] = list(diag_crops)

    for r in sorted(marg_regions, key=lambda reg: reg.box[1]):
        x0, y0, x1, y1 = (int(round(v)) for v in r.box)
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(w, x1), min(h, y1)
        bw, bh = x1 - x0, y1 - y0
        if bw < 36 or bh < 36 or (bw * bh) > 0.32 * (w * h):
            continue
        if bw > 0.52 * w and int(w * 0.25) < (x0 + x1) // 2 < int(w * 0.75):
            continue
        overlaps_core_matn = False
        for mb in matn_boxes:
            ix0, iy0 = max(x0, int(mb[0])), max(y0, int(mb[1]))
            ix1, iy1 = min(x1, int(mb[2])), min(y1, int(mb[3]))
            if ix1 > ix0 and iy1 > iy0 and ((ix1 - ix0) * (iy1 - iy0)) > 0.45 * (bw * bh):
                overlaps_core_matn = True
                break
        if overlaps_core_matn:
            continue

        crop = cleaned[y0:y1, x0:x1].copy()
        deskewed, _ang = _deskew_marginalia_crop(crop, reader)
        marg_crops.append(deskewed)
        cleaned[y0:y1, x0:x1] = paper

    return cleaned, marg_crops


def compute_manuscript_band_cuts(
    matn_gray: np.ndarray,
    reader,
    target_lines_per_band: int = 4,
) -> list[tuple[int, int]]:
    """Tile a manuscript `matn` into gentle 4-5 line horizontal bands cut strictly through inter-line valleys!

    Each band stays well below Nuqta-4B's 2.4 MP cap (~0.7..1.2 MP at 480 DPI), preserving 100% native
    handwritten stroke resolution while eliminating runaway multi-thousand-token loops.
    """
    import turath

    h, w = matn_gray.shape
    if h <= 460:
        return [(0, h)]

    # Estimate line pitch & centers using DBNet `lines.onnx` + horizontal ink projection
    boxes = turath.detect_lines(reader, matn_gray)
    horiz_boxes = [b for b in boxes if (b[2] - b[0]) >= max(40, int(w * 0.14)) and (b[3] - b[1]) >= 10]
    if len(horiz_boxes) >= 6:
        med_lh = float(statistics.median(b[3] - b[1] for b in horiz_boxes))
        pitch = max(36.0, min(180.0, med_lh * 1.48))
    else:
        pitch = max(55.0, h / 22.0)

    target_band_h = int(round(pitch * target_lines_per_band))
    target_band_h = max(220, min(520, target_band_h))
    if h <= int(target_band_h * 1.35):
        return [(0, h)]

    # Compute central-column ink projection (ignoring outer 14% margins where stains/marginalia sit)
    cx0, cx1 = int(w * 0.14), max(int(w * 0.14) + 16, int(w * 0.86))
    _, ink = cv2.threshold(matn_gray[:, cx0:cx1], 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    row_density = ink.mean(axis=1).astype(np.float32) / 255.0
    smooth = cv2.GaussianBlur(row_density.reshape(-1, 1), (1, 9), 0).ravel()

    n_bands = max(2, int(round(h / float(target_band_h))))
    ideal_step = h / float(n_bands)
    search_rad = max(24, int(round(pitch * 0.72)))

    cuts = [0]
    for k in range(1, n_bands):
        ideal_y = int(round(k * ideal_step))
        lo_y = max(cuts[-1] + int(pitch * 1.6), ideal_y - search_rad)
        hi_y = min(h - int(pitch * 1.4), ideal_y + search_rad)
        if hi_y <= lo_y:
            best_y = ideal_y
        else:
            # Pick minimum-ink valley row closest to ideal_y
            window = smooth[lo_y : hi_y + 1]
            # Slight distance penalty keeps bands evenly sized when multiple clean valleys exist
            offsets = np.abs(np.arange(lo_y, hi_y + 1) - ideal_y) / max(1.0, float(search_rad))
            score = window + 0.012 * offsets
            best_y = lo_y + int(np.argmin(score))
        cuts.append(best_y)
    cuts.append(h)

    # Add generous vertical context overlap (`pad = 0.24 * pitch`) so ascenders/dots near a valley
    # are never clipped, and deduplicate any repeated boundary line via fuzzy seam matching!
    overlap = max(8, int(round(pitch * 0.22)))
    bands: list[tuple[int, int]] = []
    for idx, (y0, y1) in enumerate(zip(cuts[:-1], cuts[1:])):
        by0 = max(0, y0 - (overlap if idx > 0 else 0))
        by1 = min(h, y1 + (overlap if idx + 1 < len(cuts) - 1 else 0))
        if by1 - by0 >= 28:
            bands.append((by0, by1))
    return bands or [(0, h)]


def _deduplicate_band_seams(band_texts: list[str], cuts=None, review=None) -> list[str]:
    """Remove duplicate boundary lines when two overlapping bands both transcribed a shared valley line."""
    cleaned_bands: list[list[str]] = []
    for i, bt in enumerate(band_texts):
        lns = [ln.strip() for ln in (bt or "").splitlines() if ln.strip()]
        if not lns:
            continue
        overlap = cuts is None or (i and cuts[i-1][1] > cuts[i][0])
        if overlap and i and band_texts[i-1] and cleaned_bands and cleaned_bands[-1]:
            prev_last = cleaned_bands[-1][-1]
            curr_first = lns[0]
            p_base = "".join(c for c in prev_last if not unicodedata.combining(c) and not c.isspace())
            c_base = "".join(c for c in curr_first if not unicodedata.combining(c) and not c.isspace())
            if len(p_base) >= 8 and len(c_base) >= 8:
                if unicodedata.normalize("NFC", prev_last) == unicodedata.normalize("NFC", curr_first):
                    lns = lns[1:]
                elif review is not None and Lev.normalized_distance(p_base, c_base) <= 0.22:
                    # A difference of one letter can change a name. Retain both readings.
                    review.append({"reason": "manuscript-seam-difference", "band": i + 1})
        if lns:
            cleaned_bands.append(lns)
    return ["\n".join(b) for b in cleaned_bands if b]


def transcribe_manuscript_page(
    prep: preprocess_heritage.HeritagePreprocessResult,
    *,
    mode: str = "vlm_max",
) -> dict[str, Any] | None:
    """Full Paleographic Manuscript Transcription Pipeline for `vlm_max` and `smart_hybrid`."""
    import turath
    import vlm_local

    t_all = cv2.getTickCount()
    reader = turath.model()
    raw_gray = prep.raw_gray if prep.raw_gray is not None else prep.gray
    norm_gray = prep.gray

    # 1. Separate clean printed running headers & plate captions from interior manuscript folio
    top_headers, (fx0, fy0, fx1, fy1), bot_captions = _separate_printed_margins_and_folio_box(
        raw_gray, norm_gray, reader
    )
    folio_raw = norm_gray[fy0:fy1, fx0:fx1]
    if folio_raw.size < 400:
        return None

    # 2. Neutralize microfilm frame bars & thick water/ink blotches + enhance faint strokes
    folio_enh = enhance_manuscript_folio(folio_raw)

    # 3. Extract & auto-deskew angled marginalia (`حواشي مائلة`) if present
    matn_enh, marg_crops = _extract_marginalia_regions(folio_enh, reader)

    # 4. Compute full-resolution 4-5 line horizontal valley-cut bands
    bands_y = compute_manuscript_band_cuts(matn_enh, reader, target_lines_per_band=4)

    mgr = vlm_local.get_manager()
    tasks: list[dict[str, Any]] = []
    for by0, by1 in bands_y:
        band_arr = matn_enh[by0:by1, :]
        # Estimate adaptive max_tokens (~115 tokens per handwritten line, capped at 640) so zero loops occur!
        est_lines = max(2, min(8, round((by1 - by0) / max(32.0, matn_enh.shape[0] / 22.0))))
        tasks.append({
            "image": Image.fromarray(band_arr),
            "is_line_crop": False,
            "max_tokens_override": min(768, max(256, est_lines * 130)),
        })

    marg_start_idx = len(tasks)
    for mc in marg_crops:
        tasks.append({
            "image": Image.fromarray(mc),
            "is_line_crop": False,
            "max_tokens_override": 384,
        })

    vlm_results = mgr.transcribe_many(tasks)
    if len(vlm_results) != len(tasks):
        raise ValueError("Incomplete manuscript batch")
    matn_res = vlm_results[:marg_start_idx]
    marg_res = vlm_results[marg_start_idx:]

    band_texts = [""] * len(bands_y)
    vlm_meta: dict[str, Any] = {}
    review = []
    for band_idx, ((by0, by1), res) in enumerate(zip(bands_y, matn_res)):
        txt = (res.get("text") or "").strip()
        if res.get("ok") and txt:
            if not vlm_meta:
                vlm_meta = res
            band_texts[band_idx] = txt
        else:
            review.append({"reason": "manuscript-band-unreadable", "band": band_idx + 1})
            # Fine-tuned Waraqa line-level fallback for any unreadable/damaged band
            band_arr = matn_enh[by0:by1, :]
            b_boxes = sorted(turath.detect_lines(reader, band_arr), key=lambda b: (b[1] + b[3]) / 2.0)
            b_crops = [
                band_arr[max(0, int(b[1])) : min(band_arr.shape[0], int(b[3])), max(0, int(b[0])) : min(band_arr.shape[1], int(b[2]))]
                for b in b_boxes
                if int(b[2]) - int(b[0]) >= 16 and int(b[3]) - int(b[1]) >= 10
            ]
            if b_crops:
                reader.dims = []
                recs = reader.recognize(b_crops, crop=False, split=False)
                fb_lines = [
                    ocr_arbitrate.canonicalize_arabic_marks(r.text.strip())
                    for r in recs
                    if (r.text or "").strip() and float(r.confidence) >= 0.45
                ]
                if fb_lines:
                    review[-1]["reason"] = "manuscript-band-waraqa"
                    band_texts[band_idx] = "\n".join(fb_lines)

    deduped_bands = _deduplicate_band_seams(band_texts, bands_y, review)
    # Printed captions alone or a wholly failed VLM pass must not count
    # as a successful Nuqta manuscript. Allow the normal page path to retry.
    if not deduped_bands or not vlm_meta:
        return None

    regions_out: list[dict[str, Any]] = []
    body_parts: list[str] = []
    note_parts: list[str] = []

    for h_txt in top_headers:
        regions_out.append({"role": "header", "text": h_txt, "confidence": None, "decision": "printed-plate-header"})
        body_parts.append(h_txt)

    for b_txt in deduped_bands:
        clean_b = ocr_arbitrate.canonicalize_arabic_marks(b_txt)
        if clean_b:
            regions_out.append({"role": "body", "text": clean_b, "confidence": None, "decision": "nuqta-manuscript-band"})
            body_parts.append(clean_b)

    for c_txt in bot_captions:
        regions_out.append({"role": "body", "text": c_txt, "confidence": None, "decision": "printed-plate-caption"})
        body_parts.append(c_txt)

    for idx, m_res in enumerate(marg_res, 1):
        m_txt = ocr_arbitrate.canonicalize_arabic_marks((m_res.get("text") or "").strip())
        if m_res.get("ok") and m_txt:
            labeled = f"[حاشية مخطوطة]: {m_txt}"
            regions_out.append({"role": "notes", "text": labeled, "confidence": None, "decision": "nuqta-manuscript-marginalia"})
            note_parts.append(labeled)
        else:
            review.append({"reason": "manuscript-note-unreadable", "note": idx})

    full_combined = "\n".join(body_parts + note_parts).strip()
    if not full_combined:
        return None

    elapsed = round((cv2.getTickCount() - t_all) / cv2.getTickFrequency(), 3)
    return {
        "text": full_combined,
        "regions": regions_out,
        **vlm_local.combined_profile(vlm_results),
        "pass_used": f"manuscript_bands_{len(bands_y)}",
        "vlm_seconds": elapsed,
        "manuscript_bands": len(bands_y),
        "marginalia_count": len(note_parts),
        "review_queue": review,
    }
