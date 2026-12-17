"""Adaptive VOCR6 crop recognition (TASK-29), ONNX benchmark, and Gate 6 evaluation."""
import json
import sys
from collections import Counter
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np
import onnxruntime as ort
import torch

OCR_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OCR_REPO))
sys.path.insert(0, str(OCR_REPO / "scripts"))

from yolox_nano import YOLOXNano, decode_predictions, letterbox_crop
from train_yolox_vn import eval_ap50
import backend.speaker_candidates as sc
from backend.speaker_classifier import norm
from backend.speaker_ocr import MODEL, read_name

MODELS_DIR = Path.home() / ".cache/decky-yomi-bench/vocr6"


def export_and_bench(pt_path: Path, target_w: int, target_h: int, val_items: list, calib_items: list | None = None):
    from onnxruntime.quantization import CalibrationDataReader, QuantFormat, QuantType, quantize_dynamic, quantize_static

    class _YoloxCalibReader(CalibrationDataReader):
        def __init__(self, inp_name: str, items: list):
            self.samples = []
            for it in items[:32]:
                bgr = cv2.imread(it["path"])[it["crop_y0"] :]
                arr, _, _ = letterbox_crop(bgr, [], target_w, target_h, jitter=False)
                self.samples.append({inp_name: arr[None]})
            self.idx = 0

        def get_next(self):
            if self.idx >= len(self.samples):
                return None
            row = self.samples[self.idx]
            self.idx += 1
            return row

    model = YOLOXNano(num_classes=3).eval()
    model.load_state_dict(torch.load(pt_path, map_location="cpu", weights_only=True))
    out_dir = pt_path.parent
    fp32_path = out_dir / f"yolox_nano_{target_w}x{target_h}_fp32.onnx"
    int8_path = out_dir / f"yolox_nano_{target_w}x{target_h}_int8.onnx"
    static_int8_path = out_dir / f"yolox_nano_{target_w}x{target_h}_static_int8.onnx"
    x = torch.randn(1, 3, target_h, target_w)
    torch.onnx.export(model, x, str(fp32_path), opset_version=17, input_names=["images"], output_names=["output"], dynamo=False)
    quantize_dynamic(str(fp32_path), str(int8_path), weight_type=QuantType.QUInt8)
    reader = _YoloxCalibReader("images", calib_items or val_items)
    quantize_static(
        str(fp32_path),
        str(static_int8_path),
        reader,
        quant_format=QuantFormat.QDQ,
        activation_type=QuantType.QUInt8,
        weight_type=QuantType.QInt8,
    )

    out = {}
    for tag, mpath in [("fp32", fp32_path), ("int8", int8_path), ("static_int8", static_int8_path)]:
        so = ort.SessionOptions()
        so.intra_op_num_threads = 3
        sess = ort.InferenceSession(str(mpath), so, providers=["CPUExecutionProvider"])
        inp = sess.get_inputs()[0].name
        aps, npos = eval_ap50(lambda arr: sess.run(None, {inp: arr})[0], val_items, target_w, target_h)
        dummy = np.random.randn(1, 3, target_h, target_w).astype(np.float32)
        for _ in range(3):
            sess.run(None, {inp: dummy})
        ts = []
        for _ in range(20):
            t0 = perf_counter()
            sess.run(None, {inp: dummy})
            ts.append((perf_counter() - t0) * 1000.0)
        out[tag] = {
            "size_mb": round(mpath.stat().st_size / (1024 * 1024), 2),
            "p50_ms": round(float(np.percentile(ts, 50)), 2),
            "p95_ms": round(float(np.percentile(ts, 95)), 2),
            "ap50": aps,
            "npos": npos,
        }
    return out


def detect_crop(sess, inp_name, bgr, target_w=960, target_h=256, conf=0.25):
    """Run YOLOX-Nano on a Bottom-40% BGR crop and map boxes back to original crop pixels."""
    H, W = bgr.shape[:2]
    arr, _, (sx, sy, dx, dy) = letterbox_crop(bgr, [], target_w, target_h, jitter=False)
    raw = sess.run(None, {inp_name: arr[None]})[0]
    preds = decode_predictions(raw, target_w, target_h, conf_thresh=conf, nms_thresh=0.45)
    mapped = []
    for cid, score, x1, y1, x2, y2 in preds:
        ox1 = max(0, min(W, round((x1 - dx) / sx)))
        oy1 = max(0, min(H, round((y1 - dy) / sy)))
        ox2 = max(0, min(W, round((x2 - dx) / sx)))
        oy2 = max(0, min(H, round((y2 - dy) / sy)))
        if ox2 > ox1 and oy2 > oy1:
            mapped.append((cid, score, (ox1, oy1, ox2, oy2)))
    return mapped


def adaptive_vocr6_read(rgb, box, read_fn, m_lbl="", allow_particle=False):
    """Adaptive crop expansion: orig+sym first; expand left/right/wide only on disagreement or clipping risk."""
    H, W = rgb.shape[:2]
    x, y, r, b = map(int, box)
    h = max(4, b - y)

    def clip_rect(lx, ty, rx, by):
        return (max(0, int(lx)), max(0, int(ty)), min(W, int(rx)), min(H, int(by)))

    orig_rect = clip_rect(x, y, r, b)
    p12 = round(0.12 * h)
    sym_rect = clip_rect(x - p12, y - p12, r + p12, b + p12)

    raw_orig = read_fn(orig_rect)
    raw_sym = read_fn(sym_rect)
    if raw_orig.lstrip().startswith(("「", "『")) or raw_sym.lstrip().startswith(("「", "『")):
        return "", {"rejected_quote": True, "views_used": 2}

    v_orig = sc._label(raw_orig, allow_particle=allow_particle)
    v_sym = sc._label(raw_sym, allow_particle=allow_particle)

    # Trigger adaptive expansion only on disagreement, empty/1-char reading, or box-edge clipping
    need_expand = (
        not v_orig
        or not v_sym
        or norm(v_orig) != norm(v_sym)
        or len(norm(v_orig)) <= 1
        or (m_lbl and norm(m_lbl) != norm(v_orig))
        or x <= 12
        or r >= W - 12
    )
    readings = [("orig", v_orig), ("sym", v_sym)]
    views_used = 2

    if need_expand:
        left_rect = clip_rect(x - round(1.15 * h), y - round(0.25 * h), r + p12, b + p12)
        right_rect = clip_rect(x - p12, y - round(0.10 * h), r + round(0.85 * h), b + p12)
        wide_rect = clip_rect(x - round(0.50 * h), y - round(0.20 * h), r + round(0.50 * h), b + round(0.20 * h))
        for tag, rect in (("left_exp", left_rect), ("right_exp", right_rect), ("wide_exp", wide_rect)):
            raw_v = read_fn(rect)
            views_used += 1
            if raw_v.lstrip().startswith(("「", "『")):
                continue
            readings.append((tag, sc._label(raw_v, allow_particle=allow_particle)))

    valid = [(tag, val) for tag, val in readings if val]
    if not valid:
        return "", {"views_used": views_used, "agree": 0}

    # Check if an expanded left/right/wide reading cleanly extends a partial base reading (e.g. 沢渡ココ vs 渡ココ)
    n_orig = norm(v_orig)
    n_sym = norm(v_sym)
    for tag, val in valid:
        nv = norm(val)
        if tag in ("left_exp", "right_exp", "wide_exp") and len(nv) > len(n_orig) and n_orig and (nv.endswith(n_orig) or nv.startswith(n_orig)):
            # Verify another expansion or Meiki agrees, or expansion matches clean multi-kanji extension
            other_ext = sum(1 for _, ov in valid if norm(ov) == nv)
            if other_ext >= 2 or (m_lbl and norm(m_lbl) == nv):
                return val, {"views_used": views_used, "agree": other_ext, "extended": True}

    counts = Counter(val for _, val in valid)
    best_val, best_cnt = counts.most_common(1)[0]
    meiki_agrees = bool(m_lbl and norm(m_lbl) == norm(best_val))
    info = {
        "views_used": views_used,
        "agree": best_cnt,
        "meiki_agrees": meiki_agrees,
        "v_orig": v_orig,
        "v_sym": v_sym,
        "extended": False,
    }
    # Stricter consensus gate: require Meiki+VOCR6 agreement OR >=2 distinct crop bounds agreeing
    if meiki_agrees or (n_orig and n_orig == n_sym and best_cnt >= 2) or best_cnt >= 3:
        return best_val, info
    return "", info


def yolo_suggest_for_frame(sess, inp_name, bgr, rgb, raw_meiki, bounds, spk_th=0.45, dlg_th=0.25, return_features=False):
    """Conditional YOLOX-Nano + adaptive VOCR6 + MeikiOCR consensus on an unresolved Bottom-40% frame."""
    dets = detect_crop(sess, inp_name, bgr, 960, 256, conf=0.20)
    spks = [(s, b) for c, s, b in dets if c == 0 and s >= spk_th]
    dlgs = [(s, b) for c, s, b in dets if c == 1 and s >= dlg_th]
    uis = [(s, b) for c, s, b in dets if c == 2 and s >= 0.40]

    if not spks:
        return ("", 0.0, "no_speaker_box", {}) if return_features else ("", 0.0, "no_speaker_box")

    m_rows = []
    for r in raw_meiki:
        b = bounds(r)
        if not b or r.get("is_vertical"):
            continue
        t = (r.get("text") or "").strip()
        if not t:
            continue
        confs = [float(c.get("conf", 1.0)) for c in (r.get("chars") or [])] or [1.0]
        m_rows.append((b, t, min(confs)))

    m_dlg = [(b, t) for b, t, _ in m_rows if sc._is_dialogue_text(t)]
    has_quoted = any(t.startswith(("「", "『")) or t.endswith(("」", "』")) for _, t in m_dlg)

    if not dlgs and not m_dlg:
        return ("", 0.0, "no_dialogue_evidence", {}) if return_features else ("", 0.0, "no_dialogue_evidence")
    if uis and not dlgs and not has_quoted:
        return ("", 0.0, "ui_veto", {}) if return_features else ("", 0.0, "ui_veto")

    vocr_cache = {}

    def read(box):
        key = tuple(map(int, box))
        if key not in vocr_cache:
            x, y, r, b = key
            vocr_cache[key] = read_name(rgb[y:b, x:r], MODELS_DIR / MODEL)
        return vocr_cache[key]

    best_name, best_score, best_feat = "", 0.0, {}
    for s_conf, s_box in sorted(spks, key=lambda x: -x[0]):
        if any(sc._overlap(s_box, ub) >= 0.5 and u_conf > s_conf for u_conf, ub in uis):
            continue
        # Reject speaker boxes that strongly overlap a visual dialogue_text box
        if any(sc._overlap(s_box, db) >= 0.5 and d_conf > s_conf for d_conf, db in dlgs):
            continue

        sx1, sy1, sx2, sy2 = s_box
        sh = max(1, sy2 - sy1)
        all_dlg_boxes = [b for _, b in dlgs] + [b for b, _ in m_dlg]
        linked_dists = [
            (db[1] - sy2) / sh
            for db in all_dlg_boxes
            if (-0.3 * sh <= db[1] - sy2 <= 4.5 * sh and db[0] - 4 * sh <= sx1 <= db[2])
            or (0 <= db[0] - sx2 <= 5.0 * sh and min(db[3], sy2) - max(db[1], sy1) >= 0.3 * sh)
        ]
        if not linked_dists:
            continue

        m_match = max(((sc._overlap(s_box, mb), mt, mc) for mb, mt, mc in m_rows), default=(0.0, "", 0.0))
        # Guard against dialogue lines mistakenly boxed as speaker_name (e.g. "「おっきな足!")
        if m_match[0] >= 0.30 and m_match[1].lstrip().startswith(("「", "『")):
            continue
        m_lbl = sc._label(m_match[1], allow_particle=has_quoted or s_conf >= 0.55) if m_match[0] >= 0.22 else ""

        name, info = adaptive_vocr6_read(rgb, s_box, read, m_lbl=m_lbl, allow_particle=has_quoted or s_conf >= 0.55)
        if not name:
            continue

        max_d = max((dc for dc, _ in dlgs), default=0.0)
        feat = {
            "yolo_spk_conf": round(float(s_conf), 4),
            "yolo_dlg_conf": round(float(max_d), 4),
            "meiki_min_conf": round(float(m_match[2]), 4) if m_match[0] >= 0.22 else 0.0,
            "meiki_vocr_agree": int(bool(info.get("meiki_agrees"))),
            "view_agree": int(info.get("agree", 0)),
            "views_used": int(info.get("views_used", 2)),
            "edge_near": int(sx1 <= 12 or sx2 >= bgr.shape[1] - 12),
            "dlg_dist_h": round(float(min(linked_dists)), 3),
            "has_quoted": int(has_quoted),
            "extended": int(bool(info.get("extended"))),
        }
        cand_score = s_conf + 0.1 * info.get("agree", 1) + (0.2 if info.get("meiki_agrees") else 0.0)
        if cand_score > best_score:
            best_score, best_name, best_feat = cand_score, name, feat

    status = "yolo_suggested" if best_name else "abstained"
    return (best_name, best_score, status, best_feat) if return_features else (best_name, best_score, status)
