"""Teacher-consensus pseudo-labeling on leakage-free 5k train split."""
import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import cv2

OCR_REPO = Path(__file__).resolve().parents[1]
ROOT = Path.home() / "Decky_yomi"
sys.path.insert(0, str(OCR_REPO))

from backend.speaker_yolox import detect_regions, YOLOX_V3_MODEL
from backend.speaker_classifier import norm
import main
from backend.ocr_layout import split_nameplate
from backend.post_ocr import is_ui_hud_label
import backend.speaker_candidates as sc
from backend.speaker_ocr import MODEL, read_name

MANI_5K = ROOT / "test_runs/task5_4/split_manifest.json"
YOLO_FP32 = Path.home() / ".cache/decky-yomi-bench/yolox" / YOLOX_V3_MODEL
VOCR_MODEL = Path.home() / ".cache/decky-yomi-bench/vocr6" / MODEL


def is_ui_row(txt):
    t = (txt or "").strip()
    if not t:
        return False
    if is_ui_hud_label(t) or sc._STATUS_RE.search(t):
        return True
    if t.isascii() and len(t) <= 14 and not t.startswith(('"', "'")):
        return True
    return False


def select_train(items, per_series=None):
    if per_series is not None and per_series <= 0:
        raise ValueError("Expected a positive per-series cap")
    held_out = [it for it in items if it["split"] != "train"]
    reserved_groups = {it["series_group"] for it in held_out}
    reserved_games = {it["vn_id"] for it in held_out}
    seen = {it["sha256"] for it in held_out}
    by_ser = defaultdict(list)
    for it in items:
        if it["split"] != "train":
            continue
        group = it["series_group"]
        if group in reserved_groups or it["vn_id"] in reserved_games or it["sha256"] in seen:
            raise ValueError(f"Duplicate or held-out training sample: {it['filename']}")
        by_ser[group].append(it)
        seen.add(it["sha256"])
    return [item for group in sorted(by_ser) for item in by_ser[group][:per_series]]


def main_run(manifest, out_path, per_series=None, use_vocr6=True):
    from meikiocr import MeikiOCR

    selected = select_train(json.loads(manifest.read_text())["items"], per_series)
    print(f"Selected {len(selected)} training frames (use_vocr6={use_vocr6})", flush=True)
    engine = MeikiOCR(provider="CPUExecutionProvider")
    bounds = main.Plugin()._result_box_bounds
    out_items = []
    stats = Counter()

    for idx, it in enumerate(selected):
        if idx and idx % 200 == 0:
            print(f"[{idx}/{len(selected)}] {dict(stats)}", flush=True)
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

        low_dets = detect_regions(bgr, YOLO_FP32, conf=0.05)
        y_spks_low = [(s, b) for c, s, b in low_dets if c == 0]
        y_spks = [(s, b) for s, b in y_spks_low if s >= 0.20]
        y_dlgs = [(s, b) for c, s, b in low_dets if c == 1 and s >= 0.35]
        y_uis = [(s, b) for c, s, b in low_dets if c == 2 and s >= 0.40]

        # Check split_nameplate on ordered non-empty rows
        m_rows = [r for r in raw if bounds(r) and not r.get("is_vertical")]
        spk_txt, body = split_nameplate(m_rows, bounds, ch, cropped=True)
        spk_box = bounds(m_rows[0]) if spk_txt and m_rows and len(body) < len(m_rows) else None
        has_dialogue = bool(y_dlgs or any(sc._is_dialogue_text(r.get("text", "")) for r in m_rows))

        accepted_spk = None
        if spk_box and any(sc._overlap(spk_box, yb) >= 0.35 and ys >= 0.40 for ys, yb in y_spks):
            accepted_spk = spk_box
            stats["agree_split_yolo"] += 1
        elif spk_box:
            # A faint split missed by the teacher is not a negative example.
            if use_vocr6:
                x1, y1, x2, y2 = spk_box
                name = sc._label(read_name(rgb[y1:y2, x1:x2], VOCR_MODEL))
                if not name or norm(name) != norm(spk_txt):
                    stats["skip_unconfirmed_split"] += 1
                    continue
                accepted_spk = spk_box
                stats["agree_split_vocr"] += 1
            else:
                confs = [float(c.get("conf", 1.0)) for c in (m_rows[0].get("chars") or [])] or [0.0]
                if min(confs) >= 0.72 and len(norm(spk_txt)) >= 2:
                    accepted_spk = spk_box
                    stats["agree_split_meiki"] += 1
                else:
                    stats["skip_unconfirmed_split"] += 1
                    continue
        elif spk_txt:
            stats["skip_inline"] += 1
            continue
        elif y_spks:
            best_ys, best_yb = max(y_spks, key=lambda x: x[0])
            m_hit = max(
                ((sc._overlap(best_yb, bounds(r)), r) for r in m_rows if bounds(r)),
                key=lambda x: x[0],
                default=(0.0, None),
            )
            m_lbl = sc._label((m_hit[1].get("text") or ""), allow_particle=True) if m_hit[0] >= 0.40 and m_hit[1] else ""
            m_confs = [float(c.get("conf", 1.0)) for c in (m_hit[1].get("chars") or [])] if m_hit[1] else [0.0]
            if not has_dialogue:
                stats["skip_ambig_spk"] += 1
                continue
            if best_ys >= 0.45 and m_lbl and min(m_confs) >= 0.65:
                if use_vocr6:
                    x1, y1, x2, y2 = best_yb
                    v_lbl = sc._label(read_name(rgb[y1:y2, x1:x2], VOCR_MODEL), allow_particle=True)
                    if v_lbl and (norm(v_lbl) == norm(m_lbl) or best_ys >= 0.65):
                        accepted_spk = list(best_yb)
                        stats["agree_yolo_meiki"] += 1
                    else:
                        stats["skip_ambig_spk"] += 1
                        continue
                else:
                    accepted_spk = list(best_yb)
                    stats["agree_yolo_meiki"] += 1
            elif use_vocr6 and best_ys >= 0.65:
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
        else:
            # Never emit unverified dialogue frames as class-0 negatives when YOLOX sees any faint
            # proposal (>=0.05) or dialogue is present (translucent names can be missed cleanly).
            ui_cnt = len(y_uis) + sum(1 for r in m_rows if is_ui_row(r.get("text", "")))
            if has_dialogue or y_spks_low or ui_cnt < 2:
                stats["skip_unverified_absent"] += 1
                continue
            stats["verified_menu_neg"] += 1

        crop_boxes = []
        if accepted_spk is not None:
            sx1, sy1, sx2, sy2 = accepted_spk
            pad_x = max(2, round(0.06 * (sy2 - sy1)))
            crop_boxes.append([0, max(0, sx1 - pad_x), max(0, sy1), min(W, sx2 + pad_x), min(ch, sy2)])

        # Dialogue boxes from MeikiOCR + high-conf YOLOX dialogue boxes
        for r in m_rows:
            b = bounds(r)
            txt = (r.get("text") or "").strip()
            if accepted_spk and sc._overlap(b, accepted_spk) >= 0.2:
                continue
            if is_ui_row(txt):
                crop_boxes.append([2, b[0], b[1], b[2], b[3]])
            elif sc._is_dialogue_text(txt) and not is_ui_hud_label(txt):
                crop_boxes.append([1, b[0], b[1], b[2], b[3]])

        for _, db in y_dlgs:
            if not any(sc._overlap(db, ex[1:]) >= 0.25 for ex in crop_boxes):
                crop_boxes.append([1, db[0], db[1], db[2], db[3]])
        for _, ub in y_uis:
            if not any(sc._overlap(ub, ex[1:]) >= 0.25 for ex in crop_boxes):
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

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"stats": dict(stats), "items": out_items}, indent=2, ensure_ascii=False))
    print("FINAL:", dict(stats), "wrote", out_path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=MANI_5K)
    parser.add_argument("--out", type=Path, default=Path("/tmp/yolox_dev/pseudo_clean.json"))
    parser.add_argument("--per-series", type=int, help="Optional cap (2 for the earlier pilot)")
    parser.add_argument("--no-vocr6", action="store_true", help="Keep consensus commercial-clean without VOCR6")
    args = parser.parse_args()
    main_run(args.manifest, args.out, args.per_series, use_vocr6=not args.no_vocr6)
