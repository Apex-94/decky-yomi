"""Build canonical series-grouped 3-class Bottom-40% dev dataset (manifest_90 + unseen_245)."""
import csv
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

OCR_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OCR_REPO))
sys.path.insert(0, str(OCR_REPO / "scripts"))

import cv2
import main
from meikiocr import MeikiOCR
import backend.speaker_candidates as sc
from backend.post_ocr import is_ui_hud_label
from backend.speaker_classifier import norm
from build_5k_manifest import canonical_series, compute_dhash, series_fold

ALIASES = {}


def iou(a, b):
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter <= 0:
        return 0.0
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / max(1, ua)


def is_ui_row(txt):
    t = txt.strip()
    if not t:
        return False
    if is_ui_hud_label(t) or sc._STATUS_RE.search(t):
        return True
    return t.isascii() and len(t) <= 14 and not t.startswith(('"', "'"))


def apply_canonical_folds(rows_list, title_by_img=None):
    """Apply canonical VNDB franchise grouping + deterministic fold without cross-fold leakage."""
    seen = {}
    for r in rows_list:
        title = (title_by_img or {}).get(r["image"], "") or re.sub(r"^\d+_", "", Path(r["image"]).stem).replace("_", " ")
        sg = canonical_series(title, r["group"])
        r["group"] = sg
        r["fold"] = series_fold(sg)
        if sg in seen and seen[sg] != r["fold"]:
            raise ValueError(f"Group {sg} split across folds {seen[sg]} and {r['fold']}")
        seen[sg] = r["fold"]
    return rows_list


def build(data_root: Path, dev23_path: Path, out_path: Path):
    manifest90 = json.loads((data_root / "test_runs/task5_annotations/manifest_90.json").read_text())
    dev_rows = {r["image"]: r for r in map(json.loads, (data_root / "test_runs/task23/development.jsonl").read_text().splitlines())}
    unseen_labels = {r["image"]: r for r in json.loads((data_root / "test_runs/unseen/speaker_labels.json").read_text())}
    holdout_imgs = {r["image"] for r in json.loads((data_root / "test_runs/holdout/holdout_labels.json").read_text())}
    t26_imgs = {r["image"] for r in json.loads((data_root / "test_runs/task26/labels.json").read_text())}
    assert not (set(dev_rows) & holdout_imgs)
    assert not (set(dev_rows) & t26_imgs)

    dev23 = {r["image"]: r for r in map(json.loads, dev23_path.read_text().splitlines())}
    engine = MeikiOCR(provider="CPUExecutionProvider")
    bounds = main.Plugin()._result_box_bounds
    items = []
    stats = Counter()

    m90_by_img = {f["image"]: f for f in manifest90["frames"]}
    for img_name, f in m90_by_img.items():
        img_path = data_root / "test_images" / img_name
        bgr = cv2.imread(str(img_path))
        H, W = bgr.shape[:2]
        y0 = H * 60 // 100
        ch = H - y0
        crop_boxes = []
        for ann in f["annotations"]:
            x1, y1, x2, y2 = ann["bbox"]
            cid = int(ann["class_id"])
            cy1, cy2 = max(0, y1 - y0), min(ch, y2 - y0)
            if cy2 - cy1 >= 4 and (cy2 - cy1) >= 0.4 * max(1, y2 - y1):
                crop_boxes.append([cid, max(0, x1), cy1, min(W, x2), cy2])
                stats[f"m90_cls{cid}"] += 1
        raw = main.run_meiki_with_topk(engine, bgr[y0:])
        for r in raw:
            b = bounds(r)
            txt = (r.get("text") or "").strip()
            if b and not r.get("is_vertical") and is_ui_row(txt) and not any(iou(b, ex[1:]) >= 0.15 for ex in crop_boxes):
                crop_boxes.append([2, b[0], b[1], b[2], b[3]])
                stats["m90_cls2"] += 1
        d = dev_rows[img_name]
        items.append({"image": img_name, "path": str(img_path), "group": d["group"], "fold": d["fold"],
                      "w": W, "h": H, "crop_y0": y0, "crop_boxes": crop_boxes, "source": "manifest_90", "train_eligible": True})

    for img_name, ul in unseen_labels.items():
        img_path = data_root / "test_runs/unseen/images" / img_name
        bgr = cv2.imread(str(img_path))
        H, W = bgr.shape[:2]
        y0 = H * 60 // 100
        ch = H - y0
        d = dev_rows[img_name]
        d23 = dev23[img_name]
        crop_boxes = []
        train_eligible = True
        if ul["status"] == "unknown":
            train_eligible = False
        elif ul["status"] == "readable":
            ref = norm(ul["name"])
            matched = [[int(round(v[0] * W)), int(round(v[1] * ch)), int(round((v[0] + v[2]) * W)), int(round((v[1] + v[3]) * ch))]
                       for cname, v in d23["full"] if norm(cname) == ref]
            if matched:
                b = matched[0]
                crop_boxes.append([0, max(0, b[0]), max(0, b[1]), min(W, b[2]), min(ch, b[3])])
                stats["unseen_cls0"] += 1
            else:
                train_eligible = False
        if train_eligible:
            raw = main.run_meiki_with_topk(engine, bgr[y0:])
            for r in raw:
                b = bounds(r)
                txt = (r.get("text") or "").strip()
                if not b or r.get("is_vertical") or any(iou(b, ex[1:]) >= 0.2 for ex in crop_boxes):
                    continue
                if is_ui_row(txt):
                    crop_boxes.append([2, b[0], b[1], b[2], b[3]])
                    stats["unseen_cls2"] += 1
                elif sc._is_dialogue_text(txt) and not is_ui_hud_label(txt):
                    crop_boxes.append([1, b[0], b[1], b[2], b[3]])
                    stats["unseen_cls1"] += 1
                elif d23["menu"] and len(txt) <= 14:
                    crop_boxes.append([2, b[0], b[1], b[2], b[3]])
                    stats["unseen_cls2_menu"] += 1
        items.append({"image": img_name, "path": str(img_path), "group": d["group"], "fold": d["fold"],
                      "w": W, "h": H, "crop_y0": y0, "crop_boxes": crop_boxes, "source": "unseen_dev",
                      "status": ul["status"], "ref_name": ul["name"] or "",
                      "train_eligible": train_eligible and len(crop_boxes) > 0})

    unseen_mani = {r["image"]: r for r in json.loads((data_root / "test_runs/unseen/manifest.json").read_text())}
    vn_by_sha = {}
    for r in csv.DictReader((data_root / "data/manifest.csv").open(encoding="utf-8-sig")):
        fp = data_root / "data/vn_ja_screenshots" / r["filename"]
        if fp.is_file() and fp.stat().st_size > 0:
            vn_by_sha[hashlib.sha256(fp.read_bytes()).hexdigest()] = r["vn_title"]
    title_by_img = {k: v.get("title", "") for k, v in unseen_mani.items()}
    for img_name in m90_by_img:
        fp = data_root / "test_images" / img_name
        sh = hashlib.sha256(fp.read_bytes()).hexdigest()
        stem = re.sub(r"^\d+_", "", fp.stem)
        stem = re.sub(r"_\d+$", "", stem).replace("_", " ")
        title_by_img[img_name] = vn_by_sha.get(sh) or stem

    apply_canonical_folds(items, title_by_img=title_by_img)
    # Deduplicate intra-dev by SHA-256 and perceptual dHash (hamming <= 6).
    from build_5k_manifest import dhash_distances
    import numpy as np

    seen_shas = set()
    kept_dhs = []
    deduped = []
    for it in items:
        fp = Path(it["path"])
        sh = hashlib.sha256(fp.read_bytes()).hexdigest()
        if sh in seen_shas:
            stats["skipped_sha"] += 1
            continue
        dh = compute_dhash(fp)
        if dh is not None and kept_dhs:
            mat = np.array([np.frombuffer(x, dtype=np.uint8) for x in kept_dhs], dtype=np.uint8)
            if int(dhash_distances(dh, mat).min()) <= 6:
                stats["skipped_dhash"] += 1
                continue
        seen_shas.add(sh)
        if dh is not None:
            kept_dhs.append(dh)
        it["sha256"] = sh
        deduped.append(it)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(deduped, indent=2, ensure_ascii=False))
    print("Built canonical dataset:", dict(stats), "total=", len(deduped))


if __name__ == "__main__":
    build(Path("/home/deck/Decky_yomi"), Path("/tmp/dev23.jsonl"), Path("/tmp/yolox_dev/dataset_clean.json"))
