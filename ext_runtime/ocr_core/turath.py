"""Arabic page routing, multiscale Waraqa, selective Nuqta and manuscript screening."""
from __future__ import annotations

from pathlib import Path
import copy
import hashlib
import os
import statistics
import threading
import unicodedata

import cv2
import numpy as np
from PIL import Image
from rapidfuzz.distance import Levenshtein as Lev

import evidence
import hybrid
import manuscript_detector
import manuscript_reader
import ocr_arbitrate
import ocr_tuning
import preprocess_heritage

BASE = Path(__file__).resolve().parent
MODELS = BASE / "models" / "turath"
_init_lock = threading.Lock()
_reader = None
_reader_key = None
_couplet_singleton = None
_layout_singleton = None
_detector_lock = threading.Lock()
_recognition_lock = threading.Lock()


def _get_couplet_and_layout_models():
    """Lazy thread-safe loader for `couplets.onnx` and `layout.onnx`."""
    global _couplet_singleton, _layout_singleton
    with _init_lock:
        if _couplet_singleton is None:
            cp = MODELS / "couplets.onnx"
            if cp.is_file():
                try:
                    from waraqa.book.couplets import CoupletModel
                    _couplet_singleton = CoupletModel(cp, threads=2)
                except Exception:
                    _couplet_singleton = False
            else:
                _couplet_singleton = False
        if _layout_singleton is None:
            lp = MODELS / "layout.onnx"
            if lp.is_file():
                try:
                    from waraqa.book.layout_detector import LayoutDetector
                    _layout_singleton = LayoutDetector(lp, threshold=0.30, threads=2)
                except Exception:
                    _layout_singleton = False
            else:
                _layout_singleton = False
    return (
        _couplet_singleton if _couplet_singleton is not False else None,
        _layout_singleton if _layout_singleton is not False else None,
    )


def _pair_poetry_couplets_in_lines(lines: list[dict], page_pil: Image.Image) -> int:
    """Use `couplets.onnx` + `layout.onnx` to merge right & left poetry hemistich boxes into `صدر * عجز` lines."""
    if len(lines) < 2:
        return 0
    cm, lm = _get_couplet_and_layout_models()
    if cm is None:
        return 0
    try:
        from waraqa.book import rules
        from waraqa.book.roles import Role

        w, h = page_pil.size
        eligible_idx = [
            i for i, ln in enumerate(lines)
            if ln.get("role") not in ("notes", "margin", "header", "footer")
            and ln.get("pixels") and (ln.get("text") or "").strip()
        ]
        if len(eligible_idx) < 2:
            return 0
        boxes = [tuple(float(v) for v in lines[i]["pixels"]) for i in eligible_idx]
        texts = [lines[i]["text"] for i in eligible_idx]
        det_regions = lm.detect(page_pil.convert("RGB")) if lm is not None else []
        base_layout = rules.layout(boxes, texts, w, h, {}, [])
        raw_pairs = cm.pairs(boxes, texts, w, h, det_regions, base_layout)
        valid_pairs = [
            (a, b) for a, b in raw_pairs
            if all(len(rules.ARABIC_LETTER.findall(texts[k] or "")) >= 2 for k in (a, b))
        ]
        if not valid_pairs or rules.is_verse(valid_pairs, texts) is False:
            return 0

        to_drop: set[int] = set()
        merged_cnt = 0
        for r_local, l_local in valid_pairs:
            ri, li = eligible_idx[r_local], eligible_idx[l_local]
            if ri in to_drop or li in to_drop or ri == li:
                continue
            r_ln, l_ln = lines[ri], lines[li]
            sadr = (r_ln.get("text") or "").strip().rstrip("*").strip()
            ajuz = (l_ln.get("text") or "").strip().lstrip("*").strip()
            if not sadr or not ajuz or "*" in sadr:
                continue
            r_ln["text"] = f"{sadr} * {ajuz}"
            r_ln["role"] = "poetry"
            r_ln["confidence"] = round((float(r_ln.get("confidence") or 95.0) + float(l_ln.get("confidence") or 95.0)) / 2.0, 2)
            rx0, ry0, rx1, ry1 = r_ln["pixels"]
            lx0, ly0, lx1, ly1 = l_ln["pixels"]
            r_ln["pixels"] = [min(rx0, lx0), min(ry0, ly0), max(rx1, lx1), max(ry1, ly1)]
            to_drop.add(li)
            merged_cnt += 1

        if to_drop:
            lines[:] = [ln for idx, ln in enumerate(lines) if idx not in to_drop]
        return merged_cnt
    except Exception:
        return 0


def _refine_vlm_with_waraqa_consensus(
    vlm_out: dict,
    waraqa_lines: list[dict],
    prep: preprocess_heritage.HeritagePreprocessResult,
) -> dict:
    """Enhance VLM output with `couplets.onnx` `صدر * عجز` structure & verify honorific (`ﷺ` vs `عليه السلام`) conflicts."""
    if not vlm_out or not vlm_out.get("text") or not waraqa_lines:
        return vlm_out

    from waraqa.alphabet import base_text

    # 1. Restore canonical ` * ` separator on poetry couplets where VLM flattened both hemistichs without `*`
    poetry_couplets: list[tuple[str, str]] = []
    for ln in waraqa_lines:
        if ln.get("role") == "poetry" and " * " in (ln.get("text") or ""):
            s, a = ln["text"].split(" * ", 1)
            if len(base_text(s)) >= 6 and len(base_text(a)) >= 6:
                poetry_couplets.append((s.strip(), a.strip()))

    def _inject_couplet_stars(block_text: str) -> str:
        if not poetry_couplets or not block_text:
            return block_text
        out_lines: list[str] = []
        raw_lns = block_text.splitlines()
        idx = 0
        while idx < len(raw_lns):
            cur = raw_lns[idx]
            if "*" in cur:
                out_lines.append(cur)
                idx += 1
                continue
            cur_b = base_text(cur)
            matched_same_line = False
            for s_ref, a_ref in poetry_couplets:
                sb, ab = base_text(s_ref), base_text(a_ref)
                # Case 1: Both hemistichs are on `cur` separated by spaces without `*`
                words = cur.split()
                if len(words) >= 5 and Lev.normalized_distance(cur_b, f"{sb} {ab}") <= 0.24:
                    best_k, best_d = -1, 1.0
                    for k in range(2, len(words) - 1):
                        left_b = base_text(" ".join(words[:k]))
                        right_b = base_text(" ".join(words[k:]))
                        d = 0.5 * (Lev.normalized_distance(left_b, sb) + Lev.normalized_distance(right_b, ab))
                        if d < best_d:
                            best_d, best_k = d, k
                    if best_k > 0 and best_d <= 0.26:
                        out_lines.append(" ".join(words[:best_k]) + " * " + " ".join(words[best_k:]))
                        matched_same_line = True
                        break
                # Case 2: Staggered staircase couplet emitted across two consecutive lines `cur` and `raw_lns[idx+1]`
                if idx + 1 < len(raw_lns) and "*" not in raw_lns[idx + 1]:
                    nxt_b = base_text(raw_lns[idx + 1])
                    if Lev.normalized_distance(cur_b, sb) <= 0.24 and Lev.normalized_distance(nxt_b, ab) <= 0.24:
                        out_lines.append(cur.strip() + " * " + raw_lns[idx + 1].strip())
                        idx += 1
                        matched_same_line = True
                        break
            if not matched_same_line:
                out_lines.append(cur)
            idx += 1
        return "\n".join(out_lines)

    # 2. Honorific Conflict Guard: if VLM emitted `ﷺ` where high-confidence fine-tuned Waraqa read `عليه السلام` / `عليهم السلام`
    # (and zero `صلى الله` / `رسول` / `النبي` context exists on that line), verify via targeted high-res line crop!
    w_has_salla = any("ﷺ" in (ln.get("text") or "") or "صلى" in base_text(ln.get("text") or "") for ln in waraqa_lines)
    w_alayhim_lines = [
        ln for ln in waraqa_lines
        if ("عليه السلام" in (ln.get("text") or "") or "عليهم السلام" in (ln.get("text") or ""))
        and float(ln.get("confidence") or 0) >= 88.0
    ]

    def _fix_false_salla(block_text: str) -> str:
        if "ﷺ" not in block_text or w_has_salla or not w_alayhim_lines:
            return block_text
        fixed_lns = []
        for v_ln in block_text.splitlines():
            if "ﷺ" in v_ln and not any(k in base_text(v_ln) for k in ("رسول", "النبي", "نبي", "محمد")):
                vb = base_text(v_ln.replace("ﷺ", ""))
                best_w = min(
                    w_alayhim_lines,
                    key=lambda wl: Lev.normalized_distance(
                        vb,
                        base_text((wl.get("text") or "").replace("عليهم السلام", "").replace("عليه السلام", "")),
                    ),
                )
                w_txt = best_w.get("text") or ""
                rep = "عليهم السلام" if "عليهم السلام" in w_txt else "عليه السلام"
                v_ln = v_ln.replace("(ﷺ)", f"({rep})").replace("ﷺ", rep)
            fixed_lns.append(v_ln)
        return "\n".join(fixed_lns)

    new_regs = []
    for reg in (vlm_out.get("regions") or []):
        rt = reg.get("text") or ""
        if reg.get("role") != "notes":
            rt = _inject_couplet_stars(rt)
        rt = _fix_false_salla(rt)
        new_regs.append(dict(reg, text=rt))

    new_full = _fix_false_salla(_inject_couplet_stars(vlm_out["text"]))
    if new_regs and len(new_regs) >= 2:
        new_full = "\n".join(r["text"] for r in new_regs if r.get("text"))
    return dict(vlm_out, text=new_full, regions=new_regs)


def detect_lines(reader, image):
    # DirectML does not allow simultaneous Run calls on the same session.
    if "DmlExecutionProvider" in reader.finder.session.get_providers():
        with _detector_lock:
            return list(reader.finder.detect(image))
    return reader.finder.detect(image)


def signature(mode, lang):
    from importlib.metadata import PackageNotFoundError, version

    h = hashlib.sha256()
    core_files = (
        "pdfengine.py",
        "turath.py",
        "hybrid.py",
        "paddle_local.py",
        "evidence.py",
        "qalam_bridge.py",
        "preprocess_heritage.py",
        "vlm_local.py",
        "ocr_arbitrate.py",
        "ocr_tuning.py",
        "manuscript_detector.py",
        "manuscript_reader.py",
    )
    paths = [BASE / n for n in core_files if (BASE / n).is_file()]
    for name in ("models", "tessdata", "waraqa", "pyclipper"):
        if (BASE / name).is_dir():
            paths.extend(
                p
                for p in sorted((BASE / name).rglob("*"))
                if p.is_file() and p.suffix in {".py", ".onnx", ".json", ".yml", ".pyd", ".traineddata"}
            )
    for p in paths:
        h.update(p.relative_to(BASE).as_posix().encode())
        with p.open("rb") as f:
            h.update(hashlib.file_digest(f, "sha256").digest())

    versions = {}
    for name in (
        "qalam",
        "nuqta-ocr",
        "numpy",
        "pillow",
        "opencv-python",
        "opencv-python-headless",
        "PyMuPDF",
        "pypdfium2",
        "tesserocr",
        "onnxruntime",
        "onnxruntime-directml",
        "rapidfuzz",
    ):
        try:
            versions[name] = version(name)
        except PackageNotFoundError:
            pass

    vlm_info = {}
    try:
        import vlm_local
        vlm_info = vlm_local.vlm_hardware_status()
    except Exception as exc:
        vlm_info = {"available": False, "error": str(exc)}

    return dict(
        build="3.2.0",
        code_models=h.hexdigest(),
        mode=mode,
        lang=lang,
        dependencies=versions,
        vlm_hardware=vlm_info,
        tuning=ocr_tuning.get_config(),
        waraqa_env={k: v for k, v in sorted(os.environ.items()) if k.startswith("WARAQA_")},
        legacy=os.getenv("RUBAIE_LEGACY_OCR") == "1",
    )


def model():
    """Return thread-safe singleton Waraqa instance using thread-local `dims` tracking."""
    global _reader, _reader_key
    mode = ocr_tuning.active_mode.get()
    key = (ocr_tuning.cpu_only(), mode == "vlm_max", os.getenv("SHAMELA_DISABLE_DML"))
    with _init_lock:
        if _reader is None or _reader_key != key:
            from waraqa import Waraqa

            cfg = ocr_tuning.get_config()["gpu_acceleration"]
            workers = ocr_tuning.compute_optimal_prefetch_workers(mode, ocr_tuning.available_memory_mib())
            # Session pools are shared across all page threads, one for detection
            # and one for recognition. Count only their extra native threads.
            logical = ocr_tuning.available_cpus()
            native = (logical - workers) // 2 + 1 if ocr_tuning.cpu_only() else logical // workers
            onnx_threads = max(1, min(int(cfg["onnx_cpu_threads"]), native))

            class ThreadSafeMetered(Waraqa):
                def __init__(self, *args, **kwargs):
                    self._tls = threading.local()
                    super().__init__(*args, **kwargs)

                @property
                def dims(self) -> list:
                    d = getattr(self._tls, "dims", None)
                    if d is None:
                        d = []
                        self._tls.dims = d
                    return d

                @dims.setter
                def dims(self, value: list) -> None:
                    self._tls.dims = list(value)

                def _recognize_lines(self, inputs):
                    self.dims.extend([list(a.shape[::-1]) for a in inputs])
                    if "DmlExecutionProvider" in self.session.get_providers():
                        with _recognition_lock:
                            return super()._recognize_lines(inputs)
                    return super()._recognize_lines(inputs)

            _reader = ThreadSafeMetered(MODELS / "v1.onnx", onnx_threads, MODELS / "lines.onnx")
            _reader_key = key
        return _reader


def read(reader, images, limit=24):
    # The same dynamic sequence recognizer runs on the CPU in hybrid mode.
    headroom = ocr_tuning.available_memory_mib() - ocr_tuning.memory_reserve_mib()
    limit = min(limit, 3 if headroom < 300 else 6 if headroom < 750 else 10)
    ret = []
    for j in range(0, len(images), limit):
        group = images[j : j + limit]
        reader.dims = []
        try:
            lines = reader.recognize(group, split=False)
            cur_dims = list(reader.dims)
            if len(lines) != len(group) or len(lines) != len(cur_dims):
                raise ValueError("line count")
            ret.extend(zip(lines, cur_dims))
        except Exception as exc:
            if (
                not (
                    isinstance(exc, MemoryError)
                    or any(s in str(exc).lower() for s in ("allocat", "out of memory", "bad_alloc"))
                )
                or len(group) <= 1
            ):
                raise
            ret.extend(read(reader, group, max(1, len(group) // 2)))
    return ret


def regions(a, reader, layout, prep_footnote_y=None):
    h, w = a.shape
    ink = cv2.compare(a, 145, cv2.CMP_LT)

    def rules(kernel):
        mask = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones(kernel, np.uint8))
        return preprocess_heritage.component_stats(mask).tolist()

    bars = rules((1, max(8, w // 8)))
    grid = len(bars) >= 3 and len(rules((max(8, h // 10), 1))) >= 2
    candidates = [
        (x, y + z // 2, r)
        for x, y, r, z, _ in bars
        if 0.28 * h < y < 0.94 * h and x > 0.30 * w and x + r > 0.72 * w and z < h * 0.010 and r < 0.68 * w
    ]

    def detect(l, t, r, b):
        boxes = []
        for x, y, u, v in detect_lines(reader, a[t:b, l:r]):
            box = [max(l, l + int(x)), max(t, t + int(y)), min(r, l + int(u)), min(b, t + int(v))]
            if box[2] - box[0] >= 3 and box[3] - box[1] >= 3:
                boxes.append(box)
        return boxes

    def rows(boxes):
        groups = []
        for box in sorted(boxes, key=lambda b: (b[1] + b[3], -b[2])):
            if groups:
                prev = groups[-1][0]
                if min(prev[3], box[3]) - max(prev[1], box[1]) > 0.52 * min(prev[3] - prev[1], box[3] - box[1]):
                    groups[-1].append(box)
                    continue
            groups.append([box])
        return [b for group in groups for b in sorted(group, key=lambda b: -b[2])]

    boxes = detect(0, 0, w, h)
    meta = dict(grid=grid, separator_candidates=candidates, initial_boxes=len(boxes), route="page")
    if not boxes:
        return [], meta

    mid = w // 2
    right = [b for b in boxes if b[0] >= mid]
    left = [b for b in boxes if b[2] <= mid]
    span = [b for b in boxes if b not in left + right]
    if (
        not grid
        and min(len(right), len(left)) >= 4
        and not any(0.13 * h < b[1] < 0.86 * h for b in span)
        and (layout["central_gutter"] or layout["wide"])
    ):
        meta["route"] = "spread" if layout["wide"] else "columns"
        out = []
        for role, group in [
            ("header", [b for b in span if b[1] < 0.13 * h]),
            ("right", right),
            ("left", left),
            ("footer", [b for b in span if b[1] >= 0.13 * h]),
        ]:
            out.extend((role, b) for b in rows(group))
        return out, meta

    if grid:
        meta["route"] = "table-review"

    chosen_sep = None
    if len(candidates) == 1 and not grid:
        x, y, length = candidates[0]
        if length >= w / 4:
            bars_long = rules((1, max(8, w // 4)))
            nearby = [
                (u, v + z // 2, r)
                for u, v, r, z, _ in bars_long
                if abs(v + z // 2 - y) < 0.004 * h and u > 0.30 * w and u + r > 0.72 * w
            ]
            if len(nearby) == 1:
                x, y, length = nearby[0]
        chosen_sep = (x, y, length)
    elif not grid and prep_footnote_y is not None:
        chosen_sep = (int(w * 0.5), int(prep_footnote_y), int(w * 0.35))

    if chosen_sep is not None and not grid:
        x, y, length = chosen_sep
        main = [b for b in boxes if (b[1] + b[3]) / 2 < y]
        notes = [b for b in boxes if b not in main]
        if len(main) >= 2 and notes:
            median = lambda bs: statistics.median(b[3] - b[1] for b in bs)
            ratio = median(notes) / max(1.0, median(main))
            gap = min(b[1] for b in notes) - max(b[3] for b in main)
            crosses = any(b[1] + 0.2 * (b[3] - b[1]) < y < b[3] - 0.2 * (b[3] - b[1]) for b in boxes)
            meta.update(separator=y, height_ratio=round(ratio, 3), gap=gap, crosses=crosses)
            if not crosses and (ratio < 0.98 or gap > 0.38 * median(main) or prep_footnote_y is not None):
                meta["route"] = "page-with-notes"
                if length >= w / 4 and ratio < 0.96:
                    def safe(old, new):
                        return len(new) == len(old) and all(
                            min(a2[2], b2[2]) - max(a2[0], b2[0]) > 0.82 * max(a2[2] - a2[0], b2[2] - b2[0])
                            and abs(a2[1] + a2[3] - b2[1] - b2[3]) < 0.65 * (a2[3] - a2[1])
                            for a2, b2 in zip(rows(old), rows(new))
                        )

                    # Reinspect the small print. The full-page detector already
                    # saw the body at nearly the same scale for low separators.
                    checks = [("notes", notes, detect(0, y, w, h))]
                    if y < h * .70 or not ocr_tuning.cpu_only():
                        checks.append(("body", main, detect(0, 0, w, y)))
                    for role, old, new in checks:
                        if safe(old, new):
                            old[:] = new
                            meta[role + "_redetected"] = True
                        else:
                            meta[role + "_redetected"] = False
                return [("body", b) for b in rows(main)] + [("notes", b) for b in rows(notes)], meta

    return [("table" if grid else "page", b) for b in rows(boxes)], meta


def _run_vlm_full_page(
    prep: preprocess_heritage.HeritagePreprocessResult,
    sep_y: int | None = None,
    reference_ocr_text: str = "",
) -> dict | None:
    """Run Nuqta-4B VLM on full page, dispatching split regions (`body`+`notes` or `right`+`left`) in parallel across GPU slots!"""
    import vlm_local

    mgr = vlm_local.get_manager()
    rgb = prep.pil_gray
    w, h = rgb.size
    effective_sep = sep_y if sep_y is not None else (prep.footnote_y if prep.footnote_rule_confidence >= 0.65 else None)

    def whole_page():
        res_full = mgr.transcribe_image(rgb, is_line_crop=False, reference_ocr_text=reference_ocr_text)
        if not res_full["ok"]:
            return None
        text = res_full["text"].strip()
        return dict(res_full, text=text, vlm_seconds=res_full["seconds"],
                    regions=[{"role": "body", "text": text, "confidence": 98.5,
                              "decision": "nuqta-vlm-page"}] if text else [])

    # Keep the training pixel budget per section on densely printed pages.
    # Never read across two columns, a grid, or a recognized notes separator.
    if (effective_sep is None and not prep.two_columns and
            not prep.diagnostics.get("is_table_grid") and
            ocr_tuning.active_mode.get() == "vlm_max"):
        cuts = preprocess_heritage.dense_page_cuts(prep.gray)
        if cuts:
            boundaries = [0, *cuts, h]
            sections = mgr.transcribe_many([
                {"image": rgb.crop((0, top, w, bottom)), "is_line_crop": False}
                for top, bottom in zip(boundaries, boundaries[1:])
            ])
            if len(sections) == len(cuts)+1 and all(s["ok"] and s["text"].strip() for s in sections):
                parts = [s["text"].strip() for s in sections]
                joined = "\n".join(parts)
                ok, _ = ocr_arbitrate.is_vlm_sane(joined, rgb, reference_ocr_text=reference_ocr_text)
                if ok and len(set(parts)) == len(parts):
                    return dict(sections[0], **vlm_local.combined_profile(sections), text=joined, pass_used="dense_bands",
                                vlm_seconds=max(s["seconds"] for s in sections),
                                regions=[dict(role="body", text=t, decision="nuqta-vlm-band")
                                         for t in parts])
            return whole_page()

    # Case A: Geometric Footnote Split (dispatch body + notes simultaneously across parallel GPU slots!)
    if effective_sep is not None and int(h * 0.24) < effective_sep < int(h * 0.94):
        body_crop = rgb.crop((0, 0, w, max(16, effective_sep - 2)))
        foot_crop = rgb.crop((0, min(h - 8, effective_sep + 2), w, h))
        res_body, res_foot = mgr.transcribe_many([
            {"image": body_crop, "is_line_crop": False},
            {"image": foot_crop, "is_line_crop": False},
        ])
        if (not res_body["ok"] or not res_foot["ok"] or
                not res_body["text"].strip() or not res_foot["text"].strip()):
            return whole_page()
        b_txt = (res_body["text"] or "").strip()
        f_txt = (res_foot["text"] or "").strip() if res_foot["ok"] else ""
        regs = []
        if b_txt:
            regs.append({"role": "body", "text": b_txt, "confidence": 98.5, "decision": "nuqta-vlm-body"})
        if f_txt:
            regs.append({"role": "notes", "text": f_txt, "confidence": 98.5, "decision": "nuqta-vlm-notes"})
        combined = b_txt + ("\n" + f_txt if f_txt else "")
        if reference_ocr_text and not ocr_arbitrate.is_vlm_sane(
                combined, rgb, reference_ocr_text=reference_ocr_text)[0]:
            return whole_page()
        return {
            "text": combined,
            "regions": regs,
            **vlm_local.combined_profile([res_body, res_foot]),
            "pass_used": res_body["pass_used"],
            "vlm_seconds": round(max(res_body["seconds"], res_foot["seconds"]), 3),
        }

    # Case B: Two-Column RTL Split (dispatch Right & Left columns concurrently across parallel GPU slots!)
    if prep.two_columns and prep.gutter_x and int(w * 0.35) < prep.gutter_x < int(w * 0.65):
        gx = int(prep.gutter_x)
        right_crop = rgb.crop((gx, 0, w, h))
        left_crop = rgb.crop((0, 0, gx, h))
        res_r, res_l = mgr.transcribe_many([
            {"image": right_crop, "is_line_crop": False},
            {"image": left_crop, "is_line_crop": False},
        ])
        if (not res_r["ok"] or not res_l["ok"] or
                not res_r["text"].strip() or not res_l["text"].strip()):
            return whole_page()
        r_txt = (res_r["text"] or "").strip() if res_r["ok"] else ""
        l_txt = (res_l["text"] or "").strip() if res_l["ok"] else ""
        regs = []
        if r_txt:
            regs.append({"role": "right", "text": r_txt, "confidence": 98.2, "decision": "nuqta-vlm-right-col"})
        if l_txt:
            regs.append({"role": "left", "text": l_txt, "confidence": 98.2, "decision": "nuqta-vlm-left-col"})
        combined = "\n".join(p for p in (r_txt, l_txt) if p)
        if reference_ocr_text and not ocr_arbitrate.is_vlm_sane(
                combined, rgb, reference_ocr_text=reference_ocr_text)[0]:
            return whole_page()
        return {
            "text": combined,
            "regions": regs,
            **vlm_local.combined_profile([res_r, res_l]),
            "pass_used": res_r["pass_used"],
            "vlm_seconds": round(max(res_r["seconds"], res_l["seconds"]), 3),
        }

    return whole_page()


def _rescue_lines_with_vlm(
    prep: preprocess_heritage.HeritagePreprocessResult,
    lines: list[dict],
    indices: list[int],
) -> tuple[int, dict]:
    """Crop specific low-confidence or calligraphic lines and read concurrently across parallel GPU VLM slots."""
    import vlm_local

    mgr = vlm_local.get_manager()
    rgb = prep.pil_gray
    w, h = rgb.size
    rescued = 0
    vlm_meta = {}

    sorted_by_y = sorted(
        [(idx, ln["pixels"]) for idx, ln in enumerate(lines) if ln.get("pixels")],
        key=lambda item: (item[1][1] + item[1][3]) / 2.0,
    )
    pos_in_y = {idx: rank for rank, (idx, _) in enumerate(sorted_by_y)}

    batch_tasks: list[dict] = []
    batch_indices: list[int] = []

    for idx in indices:
        if idx < 0 or idx >= len(lines):
            continue
        ln = lines[idx]
        px = ln.get("pixels")
        if not px or len(px) != 4:
            continue
        x0, y0, x1, y1 = (int(v) for v in px)
        lh = max(8, y1 - y0)
        pad_y = max(4, round(lh * 0.42))
        pad_x = max(6, round(lh * 0.35))

        top = max(0, y0 - pad_y)
        bot = min(h, y1 + pad_y)
        rank = pos_in_y.get(idx)
        if rank is not None:
            if rank > 0:
                prev_px = sorted_by_y[rank - 1][1]
                if prev_px[3] <= y0 + lh // 3:
                    top = max(top, (int(prev_px[3]) + y0) // 2)
            if rank + 1 < len(sorted_by_y):
                next_px = sorted_by_y[rank + 1][1]
                if next_px[1] >= y1 - lh // 3:
                    bot = min(bot, (y1 + int(next_px[1])) // 2)

        top = max(0, min(top, y0))
        bot = min(h, max(bot, y1))
        left = max(0, x0 - pad_x)
        right = min(w, x1 + pad_x)
        if right - left < 12 or bot - top < 10:
            continue

        crop_im = rgb.crop((left, top, right, bot))
        old_txt = ln.get("text") or ""
        batch_tasks.append({
            "image": crop_im,
            "is_line_crop": True,
            "reference_ocr_text": old_txt,
        })
        batch_indices.append(idx)

    if not batch_tasks:
        return 0, {}

    results = mgr.transcribe_many(batch_tasks)
    for idx, res in zip(batch_indices, results):
        ln = lines[idx]
        old_txt = ln.get("text") or ""
        vlm_meta = {
            "model": res["model"],
            "backend": res["backend"],
            "device": res["device"],
            "device_name": res["device_name"],
        }
        new_txt = " ".join((res.get("text") or "").splitlines()).strip()
        if not res["ok"] or not new_txt:
            ln["needs_review"] = True
            continue
        if new_txt:
            # A line rescue may not silently erase vocalization or replace a
            # substantial reference with a fragment or multiple lines.
            base_old = hybrid.key(old_txt)
            base_new = hybrid.key(new_txt)
            if ((len(base_old) >= 12 and not hybrid.odd(old_txt) and
                    not 0.62 <= len(base_new) / len(base_old) <= 1.65) or
                    not ocr_arbitrate.preserves_reading(old_txt, new_txt)):
                ln["needs_review"] = True
                continue
            ln["waraqa_first"] = old_txt
            ln["waraqa_first_conf"] = ln.get("confidence")
            ln["text"] = new_txt
            ln["confidence"] = 98.0
            ln["decision"] = "nuqta-vlm-line"
            ln["needs_review"] = False
            rescued += 1

    return rescued, vlm_meta


def _recover_running_number(lines, a, reader, angle, box_fn):
    """Read a missed folio opposite a heading with a dotted leader.

    Require aligned leader dots and agreement of two independent crop scales.
    Never infer the number from the PDF index or surrounding pages.
    """
    h, w = a.shape
    if not lines or w < 500:
        return
    first = lines[0]
    x, top, right, bottom = first["pixels"]
    height = bottom - top
    if (not .025*h < top < .125*h or not .009*h < height < .055*h or
            not (x > .60*w or right < .40*w) or
            any(ch.isdecimal() for ch in first["text"]) or
            not any(ch.isalpha() for ch in first["text"]) or
            any(ln["pixels"][1] < bottom for ln in lines[1:])):
        return
    y0, y1 = max(0, top-height//4), min(h, bottom+height//4)
    strip = a[y0:y1]
    components = preprocess_heritage.component_stats(cv2.compare(strip, 155, cv2.CMP_LT))
    if len(components) > 350:
        return
    dots = [(int(l), int(t + b//2)) for l,t,r,b,_ in components
            if .31*w < l < .69*w and 1 < b < height*.19 and .5*b <= r <= 2*b]
    if len(dots) < 9 or np.ptp([p[1] for p in dots]) > .14*height:
        return
    to_left = x > .60*w
    chars = [(int(l), int(t), int(r), int(b)) for l,t,r,b,_ in components
             if (.042*w < l < .28*w if to_left else .72*w < l < .958*w)
             and height*.22 < b < height*1.1]
    if not 1 <= len(chars) <= 5:
        return
    l, r = min(c[0] for c in chars), max(c[0]+c[2] for c in chars)
    if r-l > min(w*.09, 2.6*height):
        return
    # A small Arabic zero sits at mid-height, unlike a baseline leader dot.
    baseline = statistics.median(t for _,t in dots)
    for xx, yy, ww, hh, area in components.tolist():
        if (height*.07 < hh <= height*.22 and area > 4 and
                yy + hh/2 < baseline - .07*height and
                l - .45*height < xx < r + .45*height):
            l, r = min(l, xx), max(r, xx+ww)
    pad = max(3, height//9)
    l, r = max(0, l-pad), min(w, r+pad)
    img = strip[:,l:r]
    results = read(reader, [img, cv2.resize(img, None, fx=1.30, fy=1, interpolation=cv2.INTER_CUBIC)])
    (rec, dims), (other, _) = results
    s = rec.text.strip()
    if (not s.isdecimal() or not 1 <= len(s) <= 4 or other.text.strip() != s or
            min(rec.confidence, other.confidence) < .94 or len(s) < len(chars)):
        return
    pixels = [l, y0, r, y1]
    lines.insert(1 if to_left else 0, dict(
        text=s, role="header", decision="isolated-number-agreement", pixels=pixels,
        number_attempts=[s, other.text], visual=rec.visual, input=dims,
        box=box_fn((l, y0, r-l, y1-y0), (w,h), (0,0,1,1), 0, angle),
        confidence=round(100*min(rec.confidence, other.confidence),2)))


def _build_skipped_manuscript_result(info: dict, ms_verdict: dict) -> dict:
    ms_cfg = ocr_tuning.get_config().get("manuscript_filter") or {}
    placeholder = str(ms_cfg.get("library_page_placeholder") or "").strip()
    info = dict(info)
    info["page_type"] = "manuscript_plate"
    info["manuscript_filter"] = ms_verdict
    flags = list(info.get("flags") or [])
    flags.append(f"تم تجاوز صفحة صورة مخطوطة توثيقية تلقائياً ({ms_verdict.get('reason', 'manuscript')})")
    info["flags"] = flags
    return dict(
        **info,
        text=placeholder,
        regions=[],
        method="skipped_manuscript",
        engine_tier="skipped_manuscript",
        model="Manuscript-Facsimile-Guard",
        provider="Tier 1.5 Visual+Typographic Filter",
        confidence=ms_verdict.get("confidence", 99.0),
        words=[],
        review_queue=[],
    )


def extract(path, n, info, layer, mode, *, skip_manuscripts=None):
    import pymupdf as fitz
    from pdfengine import _box, _layout

    # Serialize native MuPDF operations with hybrid.probe. No page handles escape.
    with hybrid.locked_document(path) as doc:
        p = doc[n - 1]
        native = info["layer_quality"].get("scan_dpi", 0)
        dpi = preprocess_heritage.choose_adaptive_dpi(
            mode=mode,
            page_width_pt=float(p.rect.width),
            page_height_pt=float(p.rect.height),
            native_scan_dpi=int(native or 0),
            dense_tashkeel_hint=sum(bool(unicodedata.combining(ch)) for ch in layer) > 0.1 * max(1, len(layer)),
        )
        sources = info["layer_quality"].pop("source_images", None)
        if sources is None:
            sources = [[i["width"], i["height"]] for i in hybrid.safe_image_info(doc, p)]
        pix = p.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
        raw_im = Image.frombytes("L", (pix.width, pix.height), pix.samples_mv)
        del pix
        visible = []
        if (
            layer.strip()
            and not sources
            and not p.rotation
            and not info["layer_quality"].get("hidden")
            and mode in ("auto", "smart_hybrid")
            and info["layer_quality"].get("reader") == "PDFium"
        ):
            try:
                visible = evidence.visible_spans(p, dpi)
            except Exception as exc:
                info["flags"].append("تعذر فحص الترويسة " + type(exc).__name__)

    # Tier 1: Non-Destructive Heritage Preprocessing on temporary work copy ONLY
    prep = preprocess_heritage.preprocess_page_image(
        raw_im,
        dpi=dpi,
        mode=mode,
        enable_deskew=True,
        enable_illumination_norm=(mode not in ("fast",)),
    )
    del raw_im
    im = prep.pil_gray
    angle = prep.deskew_angle

    info.update(
        dpi=dpi,
        source_images=sources,
        render=list(im.size),
        renderer="PyMuPDF gray + HeritagePreprocess",
        preprocess={
            "deskew_angle": prep.deskew_angle,
            "dark_inverted": prep.dark_inverted,
            "illumination_flattened": prep.illumination_flattened,
            "border_cleaned": prep.border_cleaned,
            "two_columns": prep.two_columns,
            "footnote_y": prep.footnote_y,
            "footnote_conf": prep.footnote_rule_confidence,
        },
    )
    layout = info["layout"] = _layout(im, False)
    layout["deskew_degrees"] = angle
    if prep.two_columns:
        layout["central_gutter"] = True
    flags = info["flags"]

    if prep.is_blank and not layer.strip():
        if prep.diagnostics.get("scanner_dust"):
            flags.append("آثار مسح متناثرة في صفحة محتملة البياض، راجع الصورة")
        info["page_type"] = "blank"
        return dict(**info, text="", method="blank", engine_tier="blank", confidence=None, words=[])

    raw_gray_arr = prep.raw_gray if prep.raw_gray is not None else prep.gray

    if not ocr_tuning.cpu_only(mode):
        import vlm_local
        status = vlm_local.vlm_hardware_status()
        if not status.get("available"):
            flags.append("Nuqta غير متاح، استُخدم مسار OCR المحلي • " + str(status.get("reason", ""))[:120])
            mode = "cpu_fast"
    else:
        mode = "cpu_fast"

    # Fast Tier 1.5 Manuscript Check: Skip if user enabled skipping; otherwise route handwritten manuscripts
    # directly into `manuscript_reader` (full-resolution 480-DPI valley bands + blotch removal + angled marginalia)!
    if mode == "vlm_max":
        ms_chk = manuscript_detector.detect_manuscript_page(
            pdf_path=path,
            page_no=n,
            raw_gray=raw_gray_arr,
            norm_gray=prep.gray,
            layer_text=layer,
            pdf_images_count=max(int(info.get("images") or 0), len(sources)),
            uncovered_image=bool(info.get("uncovered_image")),
            precomputed_waraqa_lines=None,
            skip_enabled_override=skip_manuscripts,
        )
        info["manuscript_filter"] = ms_chk
        if ms_chk.get("is_manuscript"):
            return _build_skipped_manuscript_result(info, ms_chk)

        ms_read = manuscript_reader.is_manuscript_for_reading(
            pdf_path=path,
            page_no=n,
            raw_gray=raw_gray_arr,
            norm_gray=prep.gray,
            layer_text=layer,
            pdf_images_count=max(int(info.get("images") or 0), len(sources)),
            uncovered_image=bool(info.get("uncovered_image")),
        )
        if ms_read.get("is_handwritten_manuscript"):
            try:
                ms_out = manuscript_reader.transcribe_manuscript_page(prep, mode=mode)
                if ms_out and ms_out["text"].strip():
                    info.update(
                        page_type="manuscript_transcribed",
                        model=f"{ms_out['model']} ({ms_out['backend']}:{ms_out['device']})",
                        provider=f"{ms_out['backend']} ({ms_out['device_name'] or ms_out['device']})",
                        regions=ms_out["regions"],
                        engine_tier="nuqta_vlm",
                        vlm_pass=ms_out["pass_used"],
                        vlm_seconds=ms_out["vlm_seconds"],
                        review_queue=ms_out["review_queue"],
                    )
                    return dict(
                        **info,
                        text=ms_out["text"],
                        method="nuqta_vlm",
                        confidence=None,
                        words=[],
                    )
            except Exception as mexc:
                flags.append("تراجع آمن من قارئ المخطوطات المتخصص • " + type(mexc).__name__)

    # Tier 2: Lock-Free Parallel Waraqa ONNX Multi-Scale + Layout/Couplet Structure Analysis
    a = prep.gray
    h, w = a.shape
    ghost_dropped = 0

    reader = model()
    ordered, geometry = regions(
        a,
        reader,
        layout,
        prep_footnote_y=(prep.footnote_y if prep.footnote_rule_confidence >= 0.65 else None),
    )
    if not ordered:
        # Check if an undetectable dense handwritten page was actually a manuscript plate
        ms_empty = manuscript_detector.detect_manuscript_page(
            pdf_path=path,
            page_no=n,
            raw_gray=raw_gray_arr,
            norm_gray=prep.gray,
            layer_text=layer,
            pdf_images_count=max(int(info.get("images") or 0), len(sources)),
            uncovered_image=bool(info.get("uncovered_image")),
            precomputed_waraqa_lines=None,
            skip_enabled_override=skip_manuscripts,
        )
        if ms_empty.get("is_manuscript"):
            return _build_skipped_manuscript_result(info, ms_empty)

        if mode not in ("cpu_fast", "fast"):
            try:
                vlm_out = _run_vlm_full_page(prep)
                if vlm_out and vlm_out["text"].strip():
                    manuscript_detector.record_if_section_divider(path, n, vlm_out["text"])
                    info.update(
                        model=f"{vlm_out['model']} ({vlm_out['backend']}:{vlm_out['device']})",
                        provider=f"{vlm_out['backend']} ({vlm_out['device_name'] or vlm_out['device']})",
                        regions=vlm_out["regions"],
                        engine_tier="nuqta_vlm",
                        review_queue=[],
                    )
                    return dict(**info, text=vlm_out["text"], method="nuqta_vlm", confidence=98.5, words=[])
            except Exception as vexc:
                flags.append("فحص الصفحة الخفيفة عبر Nuqta • " + type(vexc).__name__)

        # Never crash a book job on a blank separator / light-stamp / dust-speck page!
        dark_px = cv2.countNonZero(cv2.compare(a, 185, cv2.CMP_LT))
        if dark_px < max(450, int(0.0025 * h * w)):
            info["page_type"] = "blank"
            return dict(**info, text="", method="blank", engine_tier="blank", confidence=None, words=[])
        raise ValueError("no lines")

    images = [a[y:v, x:u] for _, (x, y, u, v) in ordered]
    cut = next((i for i, (role, _) in enumerate(ordered) if role == "notes"), len(images))
    output = read(reader, images[:cut], 32) + read(reader, images[cut:], 16)

    def detector_size(height):
        ratio = min(1, reader.finder.settings.long_side / max(height, w))
        return [max(32, round(int(v * ratio) / 32) * 32) for v in (w, height)]

    geometry["detector_inputs"] = [detector_size(h)]
    if "notes_redetected" in geometry:
        geometry["detector_inputs"].append(detector_size(h - geometry["separator"]))
    if "body_redetected" in geometry:
        geometry["detector_inputs"].append(detector_size(geometry["separator"]))
    det_prov = reader.finder.session.get_providers()[0] if reader.finder is not None else "CPUExecutionProvider"
    prov_lbl = "ONNX DirectML GPU + CPU" if "Dml" in det_prov else "ONNX Multi-Core CPU"
    info.update(
        model="Waraqa " + reader.version + " (v2.1.0 multi-scale)",
        provider=prov_lbl,
        geometry=geometry,
        detector_limit=reader.finder.settings.long_side,
    )

    lines = []
    raw_waraqa_for_ms: list[dict] = []
    review = []
    inputs = list(zip(ordered, output, images))
    scaled = {}
    dense_checks = []
    roles = []
    for idx, ((role, (x, y, u, v)), (rec, dims), img) in enumerate(inputs):
        s, conf = rec.text, rec.confidence
        if role == "page" and y < 0.085 * h:
            role = "header"
        if role == "page" and y > 0.91 * h:
            role = "footer"
        roles.append(role)
        needs_retry = (
            not s
            or conf < 0.94
            or role == "header"
            or (dims[0] < 320 and len(s.split()) >= 3)
            or hybrid.odd(s)
            or dims[0] >= reader.max_width
            or "\ufffd" in s
        )
        if (not needs_retry and conf < .99 and img.size < 1_500_000 and
                sum(bool(unicodedata.combining(c)) for c in s) >= max(6, len(s)*.19)):
            dense_checks.append((conf, idx))
        if needs_retry and len(scaled) < 10 and img.size < 1_500_000:
            scaled[idx] = cv2.resize(img, None, fx=1.25, fy=1.0, interpolation=cv2.INTER_CUBIC)

    # Prioritize weak lines, then check a few densely vocalized lines within
    # the existing batch limit. Trigger a third view only on a disagreement.
    dense_indices = set()
    for _, idx in sorted(dense_checks)[:min(3, 10-len(scaled))]:
        dense_indices.add(idx)
        scaled[idx] = cv2.resize(images[idx], None, fx=1.25, fy=1, interpolation=cv2.INTER_CUBIC)

    # Batch up to ten line checks instead of ten ONNX round trips.
    retries = dict(zip(scaled, read(reader, list(scaled.values()), 10)))
    del scaled
    conflicts = [i for i in sorted(dense_indices) if retries[i][0].text != output[i][0].text]
    verification = dict(zip(conflicts, read(reader, [
        cv2.resize(images[i], None, fx=1.10, fy=1, interpolation=cv2.INTER_CUBIC)
        for i in conflicts], 3))) if conflicts else {}
    for idx, ((_, (x, y, u, v)), (rec, dims), img) in enumerate(inputs):
        role = roles[idx]
        s, conf = rec.text, rec.confidence
        if s and s.strip():
            raw_waraqa_for_ms.append({
                "pixels": [x, y, u, v],
                "confidence": round(conf * 100, 2),
                "text": s.strip(),
            })
        line = dict(
            role=role,
            box=_box((x, y, u - x, v - y), im.size, (0, 0, 1, 1), 0, angle),
            pixels=[x, y, u, v],
            input=dims,
            confidence=round(conf * 100, 2),
            text=s,
            visual=rec.visual,
        )
        if idx in retries:
            alt, alt_dims = retries[idx]
            line["retry125"] = alt.text
            line["retry125_conf"] = round(alt.confidence * 100, 2)
            sane_len = (not s) or (0.75 <= len(alt.text) / max(1, len(s)) <= 1.35)
            broken_orig = (not s) or hybrid.odd(s) or ("\ufffd" in s)
            orig_marks = sum(unicodedata.combining(c) > 0 for c in s)
            alt_marks = sum(unicodedata.combining(c) > 0 for c in alt.text)
            min_gain = 0.015 if (role == "header" or conf < 0.90) else 0.025
            keeps_marks = (alt_marks >= orig_marks and ocr_arbitrate.preserves_reading(s, alt.text))
            consensus = False
            if idx in verification:
                third = verification[idx][0]
                line["check110"] = third.text
                consensus = (alt.text == third.text and min(alt.confidence, third.confidence) >= .975
                             and (alt.confidence + third.confidence)/2 >= conf + .002
                             and Lev.normalized_distance(s, alt.text) <= .10)
                if not consensus and third.text != s:
                    line["needs_review"] = True
            if alt.text.strip() and not hybrid.odd(alt.text) and sane_len and keeps_marks and (
                broken_orig or consensus or (idx not in dense_indices and alt.confidence >= conf + min_gain)
            ):
                line["ocr_first"] = s
                line["ocr_first_conf"] = round(conf * 100, 2)
                line["decision"] = "multiscale-consensus" if consensus else "multiscale-fx125"
                line["input"] = alt_dims
                line["confidence"] = round(alt.confidence * 100, 2)
                line["visual"] = alt.visual
                s = alt.text
                conf = alt.confidence
                line["text"] = s
        if conf < 0.90 or hybrid.odd(s) or not s or "\ufffd" in s:
            line["needs_review"] = True
            line["odd_chars"] = bool(hybrid.odd(s))

        # Tier 4a: Filter ghost ornaments
        is_ghost, _ghost_reason = ocr_arbitrate.detect_ghost_ornaments(
            img, line["text"], line["confidence"], [x, y, u, v], (h, w)
        )
        if is_ghost:
            ghost_dropped += 1
            continue

        # Tier 4b: Canonicalize Arabic combining marks
        line["text"] = ocr_arbitrate.canonicalize_arabic_marks(line["text"])
        lines.append(line)

    if geometry["route"] in ("page", "page-with-notes"):
        margins = ocr_arbitrate.mark_side_notes(lines, w, h)
        if margins:
            flags.append("هوامش جانبية مفصولة للمراجعة")
            geometry["side_notes"] = margins
        paired_couplets = _pair_poetry_couplets_in_lines(lines, im)
        if paired_couplets:
            geometry["poetry_couplets"] = paired_couplets

    if ghost_dropped:
        info["ghost_ornaments_filtered"] = ghost_dropped

    # Tier 1.5 Manuscript Facsimile Guard (zero extra Waraqa cost — reuses `raw_waraqa_for_ms` directly!)
    ms_chk = manuscript_detector.detect_manuscript_page(
        pdf_path=path,
        page_no=n,
        raw_gray=raw_gray_arr,
        norm_gray=prep.gray,
        layer_text=layer,
        pdf_images_count=max(int(info.get("images") or 0), len(sources)),
        uncovered_image=bool(info.get("uncovered_image")),
        precomputed_waraqa_lines=raw_waraqa_for_ms,
        skip_enabled_override=skip_manuscripts,
    )
    info["manuscript_filter"] = ms_chk
    if ms_chk.get("is_manuscript"):
        return _build_skipped_manuscript_result(info, ms_chk)

    if visible and not angle and not prep.dark_inverted and geometry["route"] in ("page", "page-with-notes"):
        trial = copy.deepcopy(lines)
        try:
            evidence.verify(
                trial, a, visible, reader, read, lambda rect: _box(rect, im.size, (0, 0, 1, 1), 0, 0), layer
            )
            lines = trial
        except Exception as exc:
            flags.append("تعذر التحقق الموضعي " + type(exc).__name__)

    if sources and geometry["route"] in ("page", "page-with-notes"):
        try:
            _recover_running_number(lines, a, reader, angle, _box)
        except (ValueError, RuntimeError, cv2.error, MemoryError):
            flags.append("تعذّر التحقق من رقم الترويسة")
    # Tier 4c & Tier 3: Adaptive Complexity Classification & Nuqta-4B VLM Arbitration!
    waraqa_parts = [q["text"] for q in lines if q["text"]]
    waraqa_joined = "\n".join(waraqa_parts)
    manuscript_detector.record_if_section_divider(path, n, waraqa_joined)

    arb = ocr_arbitrate.classify_page_complexity(
        mode=mode,
        waraqa_lines=lines,
        page_shape=(h, w),
        illumination_flattened=prep.illumination_flattened,
        two_columns=(prep.two_columns or geometry["route"] in ("columns", "spread")),
    )
    if (ms_chk.get("reason") == "handwritten_content" and
            mode in ("auto", "smart_hybrid")):
        arb["decision"] = "vlm_full_page"
        arb["reasons"].append("handwritten_content")
    if arb["decision"] == "cpu_line_check":
        from pdfengine import recognize_cpu_line
        for idx in arb["rescue_line_indices"]:
            line = lines[idx]
            x, y, u, v = line["pixels"]
            try:
                alt, score = recognize_cpu_line(im.crop((x, y, u, v)), dpi)
            except (ImportError, RuntimeError, OSError, ValueError) as exc:
                flags.append("تعذر تدقيق السطر " + str(exc)[:90])
                break
            ocr_arbitrate.compare_cpu_line(line, alt, score)
    info["arbitration"] = arb
    engine_tier = "waraqa"
    method_used = "waraqa"

    # Route handwritten manuscripts in hybrid/auto/heritage modes to `manuscript_reader` when skipping is disabled!
    ms_hybrid = manuscript_reader.is_manuscript_for_reading(
        pdf_path=path,
        page_no=n,
        raw_gray=raw_gray_arr,
        norm_gray=prep.gray,
        layer_text=layer,
        pdf_images_count=max(int(info.get("images") or 0), len(sources)),
        uncovered_image=bool(info.get("uncovered_image")),
        precomputed_waraqa_lines=raw_waraqa_for_ms,
    )
    if ms_hybrid.get("is_handwritten_manuscript") and mode not in ("cpu_fast", "fast"):
        try:
            ms_out = manuscript_reader.transcribe_manuscript_page(prep, mode=mode)
            if ms_out and ms_out["text"].strip():
                if waraqa_joined.strip():
                    info["alternatives"].append({"text": waraqa_joined, "model": info["model"]})
                info.update(
                    page_type="manuscript_transcribed",
                    model=f"{ms_out['model']} ({ms_out['backend']}:{ms_out['device']})",
                    provider=f"{ms_out['backend']} ({ms_out['device_name'] or ms_out['device']})",
                    regions=ms_out["regions"],
                    engine_tier="nuqta_vlm",
                    vlm_pass=ms_out["pass_used"],
                    vlm_seconds=ms_out["vlm_seconds"],
                    review_queue=ms_out["review_queue"],
                )
                return dict(
                    **info,
                    text=ms_out["text"],
                    method="nuqta_vlm",
                    confidence=None,
                    words=[],
                )
        except Exception as mexc:
            flags.append("تعذر قارئ المخطوطات المتخصص • " + type(mexc).__name__)

    if arb["decision"] == "vlm_full_page":
        try:
            sep_y = geometry.get("separator") if geometry["route"] == "page-with-notes" else None
            vlm_out = _run_vlm_full_page(prep, sep_y=sep_y, reference_ocr_text=waraqa_joined)
            if vlm_out and vlm_out["text"].strip():
                vlm_out = _refine_vlm_with_waraqa_consensus(vlm_out, lines, prep)
                manuscript_detector.record_if_section_divider(path, n, vlm_out["text"])
                import re
                numeric_review = []
                if re.findall(r"\d+", waraqa_joined) != re.findall(r"\d+", vlm_out["text"]):
                    flags.append("اختلفت قراءة الأرقام بين المحرّكين، يُرجى مراجعة الصورة")
                    numeric_review.append(dict(region=0, reason="numeric-conflict",
                                               words=re.findall(r"\d+", vlm_out["text"])))
                if waraqa_joined.strip():
                    info["alternatives"].append({"text": waraqa_joined, "model": info["model"]})
                info.update(
                    model=f"{vlm_out['model']} ({vlm_out['backend']}:{vlm_out['device']})",
                    provider=f"{vlm_out['backend']} ({vlm_out['device_name'] or vlm_out['device']})",
                    regions=vlm_out["regions"],
                    engine_tier="nuqta_vlm",
                    vlm_pass=vlm_out["pass_used"],
                    vlm_seconds=vlm_out["vlm_seconds"],
                    review_queue=numeric_review,
                )
                return dict(
                    **info,
                    text=vlm_out["text"],
                    method="nuqta_vlm",
                    confidence=98.5,
                    words=[],
                )
            flags.append("تحتاج قراءة الصفحة المعقّدة إلى مراجعة، حُفظت قراءة ورقة")
            for ln in lines:
                ln["needs_review"] = True
        except Exception as vexc:
            flags.append("تعذر Nuqta VLM الكامل، استُخدم مسار Waraqa الآمن • " + type(vexc).__name__)

    elif arb["decision"] == "vlm_selective_lines" and arb["rescue_line_indices"]:
        try:
            rescued_cnt, vlm_meta = _rescue_lines_with_vlm(prep, lines, arb["rescue_line_indices"])
            if rescued_cnt > 0:
                engine_tier = "hybrid_vlm"
                method_used = "hybrid_vlm"
                info["vlm_rescued_lines"] = rescued_cnt
                info["model"] = f"Waraqa {reader.version} + {vlm_meta.get('model', 'Nuqta-4B')} ({vlm_meta.get('device', 'GPU')})"
                info["provider"] = f"Hybrid ONNX + {vlm_meta.get('backend', 'vulkan_gpu')}"
        except Exception as vexc:
            flags.append("تعذر تصحيح السطور بـ Nuqta VLM • " + type(vexc).__name__)

    info["review_queue"] = evidence.audit(lines, review)
    parts = [q["text"] for q in lines if q["text"]]
    text = "\n".join(parts)
    if not text.strip():
        raise ValueError("empty OCR")

    if len(lines) <= 2 and lines and min(l["confidence"] for l in lines) < 80:
        flags.append("صفحة زخرفية أو خط فني • يلزم التحقق البصري قبل الاعتماد")
    if review:
        flags.append("راجع الأسطر المحددة في سجل الصفحة")
    if geometry["route"] in ("columns", "spread", "table-review"):
        flags.append("تحقق من ترتيب الكتل والأعمدة")
    if len(set(parts)) < len(parts):
        flags.append("يوجد تكرار محتمل، حُفظ كما قرئ")

    info.update(
        regions=lines,
        review=review,
        engine_tier=engine_tier,
        dense_marks=sum(unicodedata.combining(c) > 0 for c in text) > 0.12 * len(text),
    )
    if layer.strip():
        distance = Lev.normalized_distance("".join(layer.split()), "".join(info.get("ocr_original", text).split()))
        info["layer_distance"] = distance
        if (
            mode in ("auto", "smart_hybrid")
            and distance <= 0.015
            and not info["layer_quality"].get("hidden")
            and not info["layer_quality"].get("digital_rejected")
            and not hybrid.odd(text)
            and sum(bool(unicodedata.combining(c)) for c in layer) >= sum(bool(unicodedata.combining(c)) for c in text)
            and not info["uncovered_image"]
            and not info["layer_quality"].get("suspect_chars")
            and not hybrid.odd(layer)
        ):
            import qalam_bridge
            clean_layer = qalam_bridge.decompose_presentation_forms(layer)
            info["alternatives"] = [dict(text=text, model=info["model"])]
            info["region_offsets"] = "alternative"
            info["model"] = "pdf"
            info["engine_tier"] = "pdf"
            return dict(**info, text=clean_layer, method="pdf", confidence=99.0, words=[])
        info["alternatives"].append(dict(text=layer, model="pdf"))
        flags.append("احتُفظ بطبقة النص للمقارنة")

    mean_c = round(statistics.mean(l["confidence"] for l in lines), 2) if lines else 0.0
    return dict(**info, text=text, method=method_used, confidence=mean_c, words=[])
