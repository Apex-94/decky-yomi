"""Train & calibrate recognition-quality classifier (TASK-30) on grouped dev fold predictions."""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

OCR_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OCR_REPO))
sys.path.insert(0, str(OCR_REPO / "scripts"))

import main
from meikiocr import MeikiOCR
import backend.speaker_candidates as sc
from backend.speaker_classifier import norm, sigmoid
from backend.speaker_ocr import MODEL, read_name
from backend.speaker_yolox import adaptive_read, detect_regions

FEATURES = (
    "yolo_spk_conf",
    "yolo_dlg_conf",
    "meiki_min_conf",
    "meiki_vocr_agree",
    "view_agree_norm",
    "views_used_norm",
    "edge_near",
    "dlg_dist_h",
    "has_quoted",
    "extended",
    "ends_small_kana",
    "len_norm",
)


def extract_examples(dataset_path: Path, model_path: Path, out_jsonl: Path):
    items = json.loads(dataset_path.read_text())
    # Use unseen_dev frames with verified readable/absent status + manifest_90 frames (fold-grouped)
    eval_items = [
        x for x in items
        if (x["source"] == "unseen_dev" and x.get("status") in ("readable", "absent"))
        or x["source"] == "manifest_90"
    ]
    import hashlib
    import backend.speaker_yolox as sy
    mbytes = model_path.read_bytes()
    sy.ASSETS[sy.YOLOX_MODEL] = (len(mbytes), hashlib.sha256(mbytes).hexdigest())
    sy._load_yolox.cache_clear()
    engine = MeikiOCR(provider="CPUExecutionProvider")
    bounds = main.Plugin()._result_box_bounds
    vocr_path = Path.home() / ".cache/decky-yomi-bench/vocr6" / MODEL

    # Lookup manifest_90 speaker ref from development.jsonl
    root = Path("/home/deck/Decky_yomi")
    dev_refs = {
        r["image"]: (r["ref"] or "")
        for r in map(json.loads, (root / "test_runs/task23/development.jsonl").read_text().splitlines())
    }

    records = []
    for it in eval_items:
        bgr_full = cv2.imread(it["path"])
        bgr = bgr_full[it["crop_y0"] :]
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        raw = main.run_meiki_with_topk(engine, bgr)
        dets = detect_regions(bgr, model_path, conf=0.25)
        spks = [(s, b) for c, s, b in dets if c == 0]
        dlgs = [(s, b) for c, s, b in dets if c == 1 and s >= 0.20]
        if not spks:
            continue

        rows = []
        for r in raw:
            rect = bounds(r)
            if not rect or r.get("is_vertical"):
                continue
            t = (r.get("text") or "").strip()
            if not t:
                continue
            confs = [float(c.get("conf", 1.0)) for c in (r.get("chars") or [])] or [1.0]
            rows.append((rect, t, min(confs)))
        m_dlg = [(b, t) for b, t, _ in rows if sc._is_dialogue_text(t)]
        has_quoted = any(t.startswith(("「", "『")) or t.endswith(("」", "』")) for _, t in m_dlg)
        all_dlg_boxes = [b for _, b in dlgs] + [b for b, _ in m_dlg]
        if not all_dlg_boxes:
            continue

        ref = norm(it.get("ref_name") if it["source"] == "unseen_dev" else dev_refs.get(it["image"], ""))
        vcache = {}

        def read(box):
            key = tuple(map(int, box))
            if key not in vcache:
                x, y, r, b = key
                vcache[key] = read_name(rgb[y:b, x:r], vocr_path)
            return vcache[key]

        H, W = rgb.shape[:2]
        for s_conf, s_box in spks:
            sx1, sy1, sx2, sy2 = s_box
            sh = max(1, sy2 - sy1)
            linked = [
                (db[1] - sy2) / sh
                for db in all_dlg_boxes
                if (-0.3 * sh <= db[1] - sy2 <= 4.5 * sh and db[0] - 4 * sh <= sx1 <= db[2])
                or (0 <= db[0] - sx2 <= 5.0 * sh and min(db[3], sy2) - max(db[1], sy1) >= 0.3 * sh)
            ]
            if not linked:
                continue
            m_match = max(((sc._overlap(s_box, mb), mt, mc) for mb, mt, mc in rows), default=(0.0, "", 0.0))
            if m_match[0] >= 0.30 and m_match[1].lstrip().startswith(("「", "『")):
                continue
            m_lbl = sc._label(m_match[1], allow_particle=has_quoted or s_conf >= 0.55) if m_match[0] >= 0.22 else ""
            name, info = adaptive_read(rgb, s_box, read, m_lbl=m_lbl, allow_particle=has_quoted or s_conf >= 0.55)
            if not name:
                continue

            nv = norm(name)
            vec = [
                float(s_conf),
                float(max((dc for dc, _ in dlgs), default=0.0)),
                float(m_match[2]) if m_match[0] >= 0.22 else 0.0,
                float(bool(info.get("meiki_agrees"))),
                min(5, int(info.get("agree", 1))) / 5.0,
                min(6, int(info.get("views_used", 2))) / 6.0,
                float(sx1 <= 12 or sx2 >= W - 12),
                float(np.clip(min(linked), -1.0, 5.0)),
                float(has_quoted),
                float(bool(info.get("extended"))),
                float(nv.endswith(("ゃ", "ゅ", "ょ", "ャ", "ュ", "ョ", "っ", "ッ", "ぁ", "ぃ", "ぅ", "ぇ", "ぉ", "ァ", "ィ", "ゥ", "ェ", "ォ"))),
                min(10, len(nv)) / 10.0,
            ]
            records.append({
                "image": it["image"],
                "group": it["group"],
                "fold": it["fold"],
                "name": name,
                "ref": ref,
                "y": int(bool(ref) and nv == ref),
                "vec": vec,
            })

    out_jsonl.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n")
    print(f"Extracted {len(records)} quality examples ({sum(r['y'] for r in records)} pos, {sum(1-r['y'] for r in records)} neg)")


def train_and_cv(records_path: Path, out_model: Path):
    rows = [json.loads(s) for s in records_path.read_text().splitlines() if s.strip()]
    folds = sorted({r["fold"] for r in rows})
    oof = []

    def fit_lr(tr, val):
        X = np.array([r["vec"] for r in tr], dtype=np.float64)
        y = np.array([r["y"] for r in tr], dtype=np.float64)
        mu, sd = X.mean(0), np.maximum(X.std(0), 0.05)
        Xs = (X - mu) / sd
        w, b = np.zeros(X.shape[1]), 0.0
        pos_w = min(2.0, max(0.5, (len(y) - y.sum()) / max(1.0, y.sum())))
        wt = np.where(y > 0.5, pos_w, 1.0)
        for _ in range(500):
            err = (sigmoid(Xs @ w + b) - y) * wt
            w -= 0.25 * (Xs.T @ err + 1.5 * w) / len(y)
            b -= 0.25 * err.mean()
        w_un = w / sd
        b_un = b - (mu / sd) @ w
        # Platt calibration on separate val fold
        if val:
            Xv = np.array([r["vec"] for r in val], dtype=np.float64)
            yv = np.array([r["y"] for r in val], dtype=np.float64)
            logits = Xv @ w_un + b_un
            a, c = 1.0, 0.0
            for _ in range(300):
                err = sigmoid(logits * a + c) - yv
                a = max(0.1, a - 0.1 * (np.mean(err * logits) + 0.01 * (a - 1.0)))
                c -= 0.1 * np.mean(err)
            w_un, b_un = a * w_un, a * b_un + c
        return w_un, b_un

    for k in folds:
        val_f = (k + 1) % len(folds)
        tr = [r for r in rows if r["fold"] not in (k, val_f)]
        val = [r for r in rows if r["fold"] == val_f]
        te = [r for r in rows if r["fold"] == k]
        w, b = fit_lr(tr, val)
        for r in te:
            p = float(sigmoid(np.array(r["vec"]) @ w + b))
            oof.append((r["y"], p, r["ref"], r["name"]))

    best_th, best_f = 0.5, -1.0
    sweep = []
    for th in (0.40, 0.50, 0.60, 0.65, 0.70, 0.75, 0.80):
        tp = sum(1 for y, p, _, _ in oof if p >= th and y == 1)
        fp = sum(1 for y, p, _, _ in oof if p >= th and y == 0)
        abs_fp = sum(1 for y, p, ref, _ in oof if p >= th and not ref)
        prec = tp / max(1, tp + fp)
        sweep.append({"th": th, "tp": tp, "fp": fp, "abs_fp": abs_fp, "precision": round(prec, 4)})
        score = tp - 2.5 * fp - 2.0 * abs_fp
        if score > best_f:
            best_f, best_th = score, th

    # Fit final production quality model on folds 0..3 with fold 4 calibration
    w_fin, b_fin = fit_lr([r for r in rows if r["fold"] != 4], [r for r in rows if r["fold"] == 4])
    model = {
        "version": 1,
        "features": list(FEATURES),
        "w": [round(float(x), 6) for x in w_fin],
        "bias": round(float(b_fin), 6),
        "threshold": best_th,
        "oof_sweep": sweep,
    }
    out_model.write_text(json.dumps(model, indent=2))
    print("Quality classifier OOF sweep:", sweep)
    print("Saved calibrated quality classifier to", out_model, "best_th=", best_th)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", type=Path, default=Path("/tmp/yolox_dev/dataset.json"))
    ap.add_argument("--model", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, default=Path("/tmp/yolox_dev/quality"))
    args = ap.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    ex = args.out_dir / "examples.jsonl"
    extract_examples(args.dataset, args.model, ex)
    train_and_cv(ex, args.out_dir / "quality_model.json")