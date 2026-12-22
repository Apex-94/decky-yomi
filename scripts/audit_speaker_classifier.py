"""Replay TASK-6 logistic regression on cached Bottom 40% development features.

Pass task6_candidates.json, test_runs/unseen and test_runs/pr9/speaker-audit.csv.
No holdout data, model downloads or runtime plugin imports are needed.
"""
import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
import unicodedata

import numpy as np


def norm(s):
    return "".join(unicodedata.normalize("NFKC", s or "").split()).strip("【】〔〕・◆◇()（）「」『』")


def grouped_scores(records, features, fold_records):
    """Match the original deterministic grouped folds and class-weighted fit."""
    groups = np.array([r["group"] for r in records])
    y = np.array([r["y"] for r in records], dtype=np.float32)
    x = np.array([r["x"] for r in records], dtype=np.float32)[:, features]
    # Keep group assignments fixed even when all proposals in a group disappear.
    positives = Counter()
    for r in fold_records:
        positives[r["group"]] += r["y"]
    loads = [0] * 5
    folds = {}
    for g in sorted(positives, key=lambda k: (-positives[k], k)):
        k = loads.index(min(loads))
        folds[g] = k
        loads[k] += max(1, positives[g])
    ids = np.array([folds[g] for g in groups])
    scores = np.zeros(len(y), dtype=np.float32)
    for k in range(5):
        train = ids != k
        mu, sd = x[train].mean(0), x[train].std(0)
        z = (x - mu) / np.where(sd > 1e-6, sd, 1.0)
        a, b = z[train], y[train]
        weight = np.where(b > .5, min(3., .5 * (len(b) - b.sum()) / max(1., b.sum())), 1.)
        w, bias = np.zeros(a.shape[1]), 0.
        for _ in range(400):
            p = 1 / (1 + np.exp(-np.clip(a @ w + bias, -20, 20)))
            err = (p - b) * weight
            w -= .25 * (a.T @ err + w) / len(b)
            bias -= .25 * float(err.mean())
        scores[~train] = 1 / (1 + np.exp(-np.clip(z[~train] @ w.astype(np.float32) + bias, -20, 20)))
    diff = scores[y == 1, None] - scores[y == 0]
    return scores, round(float((diff > 0).mean() + .5 * (diff == 0).mean()), 4)


def evaluate(pred, labels):
    counts = Counter()
    for image, ref in labels.items():
        name = pred.get(image, "")
        if ref:
            counts["correct" if ref == name else "wrong" if name else "miss"] += 1
        else:
            counts["false" if name else "absent_ok"] += 1
    return dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("candidates", "unseen", "dev_csv"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    data = json.loads(args.candidates.read_text())
    records, names = data["records"], data["features"]
    labels = {r["image"]: norm(r["name"]) for r in json.loads((args.unseen / "speaker_labels.json").read_text())
              if r["status"] in ("readable", "absent")}
    with args.dev_csv.open(encoding="utf-8-sig") as f:
        dev = {r["image"]: norm(r["reference"]) if r["full_frame_label"] == "visible" else ""
               for r in csv.DictReader(f) if r["full_frame_label"] == "absent" or
               (r["full_frame_label"] == "visible" and norm(r["reference"]) != "???")}
    assert not labels.keys() & dev.keys()
    all_labels = {**dev, **labels}
    for r in records:
        ref = all_labels[r["image"]]
        assert r["y"] == int(bool(ref) and r["cand"] == ref), r["image"]
    pilot = {r["image"]: norm(r["speaker"] or r["speaker_candidate"])
             for r in map(json.loads, (args.unseen / "rerun.jsonl").read_text().splitlines())
             if r["mode"] == "bottom_40"}
    assert labels.keys() <= pilot.keys()
    print("Pilot, regression only", evaluate(pilot, labels))
    for variant in ("all", "no_typography", "no_detector_columns", "meiki_only"):
        rows = [r for r in records if variant != "meiki_only" or r["x"][names.index("ocr_is_matched")]]
        cols = [i for i, n in enumerate(names)
                if not (variant == "no_typography" and n.startswith("typo_"))
                and not (variant in ("no_detector_columns", "meiki_only") and n.startswith("det_"))]
        scores, auc = grouped_scores(rows, cols, records)
        frames = defaultdict(list)
        for r, score in zip(rows, scores):
            frames[r["image"]].append((score, r["cand"], r["x"][names.index("txt_nearby_quoted")]))
        print(variant, "auc", auc, "candidates", len(rows), "groups", len({r["group"] for r in rows}),
              "frames", len(frames), "positive frames", len({r["image"] for r in rows if r["y"]}))
        for threshold in (.60, .75, .85):
            pred, quoted = {}, {}
            for image, options in frames.items():
                ranked = sorted(options, key=lambda pair: -pair[0])
                score, name, near_quote = ranked[0]
                if score >= threshold and score - (ranked[1][0] if len(ranked) > 1 else 0) >= .10:
                    pred[image] = name
                    if near_quote:
                        quoted[image] = name
            combined = {image: pilot[image] or pred.get(image, "") for image in labels}
            guarded = {image: pilot[image] or quoted.get(image, "") for image in labels}
            print(threshold, "all frames", evaluate(pred, all_labels),
                  "regression fallback", evaluate(combined, labels),
                  "quoted fallback", evaluate(guarded, labels))


if __name__ == "__main__":
    main()
