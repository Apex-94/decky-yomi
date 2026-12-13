"""Teacher-consensus pseudo-labeling on leakage-free 5k train split (max 2/series)."""
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import onnxruntime as ort

SCRATCH = Path(__file__).resolve().parent
OCR_REPO = Path("/home/deck/Decky_yomi-ocr")
ROOT = Path("/home/deck/Decky_yomi")
sys.path.insert(0, str(SCRATCH))
sys.path.insert(0, str(OCR_REPO))
sys.path.insert(0, str(OCR_REPO / "scripts"))

from eval_yolox_vn import detect_crop
import main
from meikiocr import MeikiOCR
from backend.ocr_layout import split_nameplate
from backend.post_ocr import is_ui_hud_label
import backend.speaker_candidates as sc
from backend.speaker_ocr import MODEL, read_name

MANI_5K = ROOT / "test_runs/task5_4/split_manifest.json"
YOLO_FP32 = Path.home() / ".cache/decky-yomi-bench/yolox/yolox_nano_960x256_fp32.onnx"
VOCR_MODEL = Path.home() / ".cache/decky-yomi-bench/vocr6" / MODEL


def iou(a, b):
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter <= 0:
        return 0.0
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / max(1, ua)


def is_ui_row(txt):
    t = (txt or "").strip()
    if not t:
        return False
    if is_ui_hud_label(t) or sc._STATUS_RE.search(t):
        return True
    if t.isascii() and len(t) <= 14 and not t.startswith(('"', "'")):
        return True
    return False


def main_run():
    data = json.loads(MANI_5K.read_text())
    by_ser = defaultdict(list)
    for it in data["items"]:
        if it["split"] == "train":
            by_ser[it["series_group"]].append(it)

    # Take up to 2 frames per series group (~1150 diverse frames across 594 games)
    selected = []
    for ser in sorted(by_ser):
        selected.extend(by_ser[ser][:2])

    engine = MeikiOCR(provider="CPUExecutionProvider")
    bounds = main.Plugin()._result_box_bounds
    so = ort.SessionOptions()
    so.intra_op_num_threads = 4
    sess = ort.InferenceSession(str(YOLO_FP32), so, providers=["CPUExecutionProvider"])
    inp_name = sess.get_inputs()[0].name

    out_items = []
    stats = Counter()

    for idx, it in enumerate(selected):
        bgr_full = cv2.imread(it["path"])
        if bgr_full is None:
            continue
        H, W = bgr_full.shape[:2]
        y0 = H * 60 // 100
        ch = H - y0
        bgr = bgr_full[y0:]
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)

        raw = main.run_meiki_with_topk(engine, bgr)
        if main.is_vertical_layout(raw):
            stats["skip_vertical"] += 1
            continue

        dets = detect_crop(sess, inp_name, bgr, 960, 256, conf=0.20)
        y_spks = [(s, b) for c, s, b in dets if c == 0]
        y_dlgs = [(s, b) for c, s, b in dets if c == 1 and s >= 0.35]
        y_uis = [(s, b) for c, s, b in dets if c == 2 and s >= 0.40]

        # Check split_nameplate on ordered non-empty rows
        m_rows = [r for r in raw if bounds(r) and not r.get("is_vertical")]
        spk_txt, body = split_nameplate(m_rows, bounds, ch, cropped=True)
        spk_box = bounds(m_rows[0]) if spk_txt and m_rows and len(body) < len(m_rows) else None

        accepted_spk = None
        if spk_box and any(iou(spk_box, yb) >= 0.35 and ys >= 0.40 for ys, yb in y_spks):
            accepted_spk = spk_box
            stats["agree_split_yolo"] += 1
        elif not spk_box and y_spks:
            best_ys, best_yb = max(y_spks, key=lambda x: x[0])
            if best_ys >= 0.65 and (y_dlgs or any(sc._is_dialogue_text(r.get("text", "")) for r in m_rows)):
                x1, y1, x2, y2 = best_yb
                vtxt = read_name(rgb[y1:y2, x1:x2], VOCR_MODEL)
                if sc._label(vtxt, allow_particle=True):
                    accepted_spk = list(best_yb)
                    stats["agree_yolo_vocr"] += 1
                else:
                    stats["skip_ambig_spk"] += 1
                    continue
            else:
                stats["skip_ambig_spk"] += 1
                continue
        elif y_spks:
            stats["skip_ambig_spk"] += 1
            continue

        crop_boxes = []
        if accepted_spk is not None:
            sx1, sy1, sx2, sy2 = accepted_spk
            pad_x = max(2, round(0.06 * (sy2 - sy1)))
            crop_boxes.append([0, max(0, sx1 - pad_x), max(0, sy1), min(W, sx2 + pad_x), min(ch, sy2)])

        # Dialogue boxes from MeikiOCR + high-conf YOLOX dialogue boxes
        for r in m_rows:
            b = bounds(r)
            txt = (r.get("text") or "").strip()
            if accepted_spk and iou(b, accepted_spk) >= 0.2:
                continue
            if is_ui_row(txt):
                crop_boxes.append([2, b[0], b[1], b[2], b[3]])
            elif sc._is_dialogue_text(txt) and not is_ui_hud_label(txt):
                crop_boxes.append([1, b[0], b[1], b[2], b[3]])

        for _, db in y_dlgs:
            if not any(iou(db, ex[1:]) >= 0.25 for ex in crop_boxes):
                crop_boxes.append([1, db[0], db[1], db[2], db[3]])
        for _, ub in y_uis:
            if not any(iou(ub, ex[1:]) >= 0.25 for ex in crop_boxes):
                crop_boxes.append([2, ub[0], ub[1], ub[2], ub[3]])

        if not crop_boxes:
            stats["skip_empty"] += 1
            continue

        out_items.append({
            "image": it["filename"],
            "path": it["path"],
            "group": it["series_group"],
            "fold": 0,
            "w": W,
            "h": H,
            "crop_y0": y0,
            "crop_boxes": crop_boxes,
            "source": "vn5k_pseudo",
            "train_eligible": True,
        })
        stats["kept"] += 1
        if (idx + 1) % 200 == 0:
            print(f"[{idx+1}/{len(selected)}] kept={stats['kept']} stats={dict(stats)}", flush=True)

    out_path = Path("/tmp/yolox_dev/pseudo_clean.json")
    out_path.write_text(json.dumps({"stats": dict(stats), "items": out_items}, indent=2, ensure_ascii=False))
    print("FINAL:", dict(stats), "wrote", out_path)


if __name__ == "__main__":
    main_run()
