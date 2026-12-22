"""Fit the proposal scorer on a pinned detector, keeping games disjoint."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.speaker_candidates import _label, _overlap
from backend.speaker_classifier import norm, sigmoid
from backend.speaker_rescore import FEATURES, rank
from backend.speaker_yolox import detect_regions, _confirm_fallback, YOLOX_V3_MODEL
from backend.speaker_ocr import read_name, MODEL
from scripts.pseudo_label_5k import select_train
from scripts.synth_vn import translucent_examples


def extract(items, detector):
    for item in items:
        image = cv2.imread(item["path"])
        crop = image[item["crop_y0"]:]
        targets = [b[1:] for b in item["crop_boxes"] if b[0] == 0]
        views = [crop]
        if targets and item["source"] != "translucent":
            # Fade real names into the same game's scenery to create difficult positives.
            faded = crop.copy()
            for x, y, r, b in targets:
                scenery = image[:b-y, x:r]
                faded[y:b, x:r] = cv2.addWeighted(crop[y:b, x:r], .60, scenery, .40, 0)
            views.append(faded)
        for view in views:
            candidates = []
            dets = detect_regions(view, detector, proposals_out=candidates)
            strong = [b for c, s, b in dets if c == 0 and s >= .45]
            yield dict(item=item, targets=targets, strong=strong, dets=dets,
                       candidates=[(box, vec.tolist()) for box, vec in candidates])


def filter_unverified_negatives(records, reader):
    """A missing pseudo-label can be a miss by the same detector we are correcting."""
    for row in records:
        if not row["targets"] and row["candidates"]:
            item = row["item"]
            crop = cv2.imread(item["path"])[item["crop_y0"]:]
            rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
            # Do not penalize boxes with an independent plausible reading.
            row = dict(row, candidates=[
                (box, vec) for box, vec in row["candidates"]
                if not _label(read_name(rgb[box[1]:box[3], box[0]:box[2]], reader))
            ])
        yield row


def examples(records):
    for row in records:
        for box, vec in row["candidates"]:
            overlap = max((_overlap(box, gt) for gt in row["targets"]), default=0)
            if overlap >= .5 or overlap < .2:
                yield vec, int(overlap >= .5)


def fit(records):
    xs, ys = zip(*examples(records))
    x, y = np.asarray(xs), np.asarray(ys)
    if not 0 < y.sum() < len(y):
        raise ValueError("Need positive and negative examples")
    mean, std = x.mean(0), x.std(0).clip(.05)
    z = (x - mean) / std
    w, bias = np.zeros(z.shape[1]), 0.
    for _ in range(500):
        err = sigmoid(z @ w + bias) - y
        w -= .25 * (z.T @ err + 2. * w) / len(y)
        bias -= .25 * err.mean()
    print("Training proposals", Counter(ys))
    return dict(version=4, features=FEATURES, w=(w / std).round(7).tolist(),
                bias=round(float(bias - mean @ (w / std)), 7), threshold=.5)


def confirm(row, box, reader):
    """Measure crop recognition with known dialogue geometry, independently of MeikiOCR."""
    item = row["item"]
    rgb = cv2.cvtColor(cv2.imread(item["path"]), cv2.COLOR_BGR2RGB)

    def read(rect):
        x, y, r, b = rect
        return read_name(rgb[y:b, x:r], reader)

    lines = [(b[1:], item["line"]) for b in item["crop_boxes"] if b[0] == 1]
    rows = [(b, text, 1.) for b, text in lines]
    dlgs = [(s, b) for c, s, b in row["dets"] if c == 1 and s >= .25]
    uis = [(s, b) for c, s, b in row["dets"] if c == 2 and s >= .4]
    return _confirm_fallback(rgb, box, read, rows, lines, dlgs, uis, True)


def evaluate(records, model, reader=None):
    stats = Counter()
    for row in records:
        stats["present" if row["targets"] else "absent"] += 1
        if row["strong"]:
            if any(_overlap(box, gt) >= .5 for box in row["strong"] for gt in row["targets"]):
                stats["strong_hits"] += 1
            else:
                stats["strong_errors"] += 1
        elif row["candidates"]:
            stats["proposed"] += 1
            candidates = [(box, np.array(vec)) for box, vec in row["candidates"]]
            score, box = rank(candidates, model)[0]
            if score >= model["threshold"]:
                hit = any(_overlap(box, gt) >= .5 for gt in row["targets"])
                stats["extra_hits" if hit else "extra_errors"] += 1
                if reader and (name := confirm(row, box, reader)):
                    exact = norm(name) == norm(row["item"]["ref_name"])
                    stats["extra_exact" if exact else "extra_wrong"] += 1
    return dict(stats)


def training_rows(labels, manifest, reviewed):
    allowed = {(it["series_group"], it["path"]): it["sha256"]
               for it in select_train(manifest["items"])}
    if not reviewed:
        rows = labels["items"]
        if any((r["group"], r["path"]) not in allowed for r in rows):
            raise ValueError("Pseudo-labels include a non-training game or image")
        return rows

    # Reviewed files span multiple manifests. Only take the intersection
    # with the training split and verify that the files still match.
    rows, seen = [], set()
    for row in labels:
        digest = allowed.get((row["group"], row["path"]))
        if not digest or not row.get("train_eligible"):
            continue
        if (row["source"] != "manual_reviewed" or digest in seen or row["sha256"] != digest
                or hashlib.sha256(Path(row["path"]).read_bytes()).hexdigest() != digest):
            raise ValueError(f"Duplicate or invalid review for {row['path']}")
        rows.append(row)
        seen.add(digest)
    if not rows:
        raise ValueError("No matching training reviews")
    print(f"Using {len(rows)} of {len(labels)} reviewed images")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("labels", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("--reviewed", action="store_true", help="Use converted manual reviews in the training split")
    parser.add_argument("--detector", type=Path, default=Path.home() / ".cache/decky-yomi-bench/yolox" / YOLOX_V3_MODEL)
    parser.add_argument("--reader", type=Path, default=Path.home() / ".cache/decky-yomi-bench/vocr6" / MODEL)
    args = parser.parse_args()
    args.work.mkdir(exist_ok=True, parents=True)
    manifest = json.loads(args.manifest.read_text())
    labels = training_rows(json.loads(args.labels.read_text()), manifest, args.reviewed)
    by_split = {}
    for split, n, seed in (("train", 720, 404), ("val", 240, 405), ("test", 240, 406)):
        frames = translucent_examples(manifest, args.work / "synthetic", split, n, seed)
        by_split[split] = list(extract(frames, args.detector))
    real = extract(labels, args.detector)
    if not args.reviewed:
        real = filter_unverified_negatives(real, args.reader)
    model = fit(list(real) + by_split["train"])
    for split in ("val", "test"):
        print(split, evaluate(by_split[split], model, args.reader))
    data = (json.dumps(model, indent=2) + "\n").encode()
    (args.work / "speaker-v4.json").write_bytes(data)
    print(hashlib.sha256(data).hexdigest())


if __name__ == "__main__":
    main()
