"""Grouped development evaluation and locked, one-pass speaker fallback scoring."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import sys
from time import perf_counter

import numpy as np
from audit_speaker_classifier import norm
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.speaker_classifier import rank


def labeled(root):
    with (root / "test_runs/pr9/speaker-audit.csv").open(encoding="utf-8-sig") as f:
        labels = {r["image"]: ("" if r["full_frame_label"] == "absent" else
                  norm(r["reference"]) if r["full_frame_label"] == "visible" and norm(r["reference"]) != "???" else None)
                  for r in csv.DictReader(f)}
    for r in json.loads((root / "test_runs/unseen/speaker_labels.json").read_text()):
        labels[r["image"]] = norm(r["name"]) if r["status"] in ("readable", "absent") else None
    return labels


def sigmoid(z):
    return 1 / (1 + np.exp(-np.clip(z, -30, 30)))


def examples(rows, source):
    pairs = [(x, int(bool(r["ref"]) and name == r["ref"])) for r in rows
             if r["ref"] is not None for name, x in r[source]]
    x, y = map(np.array, zip(*pairs))
    return x if source == "full" else x[:, :-3], y


def fit(train, validation, source):
    x, y = examples(train, source)
    mu, sd = x.mean(0), x.std(0)
    sd[sd < 1e-6] = 1
    x = (x - mu) / sd
    w, b = np.zeros(x.shape[1]), 0.
    weights = np.where(y, min(3., .5 * (len(y)-y.sum()) / y.sum()), 1.)
    for _ in range(400):
        err = (sigmoid(x @ w + b) - y) * weights
        w -= .25 * (x.T @ err + w) / len(y)
        b -= .25 * err.mean()
    # Platt parameters are estimated only from separate validation games.
    v, targets = examples(validation, source)
    logits = (v - mu) / sd @ w + b
    a, c = 1., 0.
    for _ in range(300):
        err = sigmoid(logits * a + c) - targets
        a -= .1 * np.mean(err * logits)
        c -= .1 * err.mean()
    return dict(w=(w / sd * a).tolist(), bias=float((b - (mu / sd) @ w) * a + c))


def retry_stats(rows, key):
    counts = Counter()
    for r in rows:
        if not r["split"] or not r["ref"] or not r[key]:
            continue
        counts["attempts"] += 1
        alt = norm(r["alternative"])
        if alt:
            counts["fix" if alt == r["ref"] else "harm" if norm(r["split"]) == r["ref"] else "still_wrong"] += 1
    return dict(counts)


def metrics(rows, key):
    c = Counter()
    for r in rows:
        if r["ref"] is None:
            continue
        name = norm(r[key])
        if r["ref"]:
            c["exact" if name == r["ref"] else "wrong" if name else "miss"] += 1
        else:
            c["false" if name else "absent_ok"] += 1
    return dict(c)


def annotate(rows, models):
    for r in rows:
        r["pilot"] = r["split"] or r["proposal"]
        r["no_inline"] = r["split"] or ("" if r["menu"] else r.get("rank", ""))
        r["no_guard"] = r["split"] or r.get("rank") or r.get("inline", "")
        r["inline_only"] = r["split"] or ("" if r["menu"] else r.get("inline", ""))
        r["no_retry"] = False
        r["conf_retry"] = r["confidence"] is not None and r["confidence"] < .60
        r["margin_retry"] = r["margin"] < .20 if r["margin"] is not None else r["conf_retry"]
        for source, model in models.items():
            candidates = r[source]
            r[source + "_count"] = len(candidates)
            name, score, gap = "", 0., 0.
            if not r["pilot"] and r["eligible"] and not r["menu"]:
                start = perf_counter()
                name, score, gap = rank(candidates, model)
                r[source + "_score_ms"] = (perf_counter() - start) * 1000
            r[source + "_score"] = score
            r[source + "_gap"] = gap
            for threshold in (60, 75, 85):
                for margin in (10, 20):
                    accepted = score >= threshold / 100 and gap >= margin / 100
                    r[f"{source}_{threshold}_{margin}"] = r["pilot"] or (name if accepted else "")


def report(rows):
    keys = ["split", "inline_only", "no_inline", "no_guard", "pilot"]
    keys += [f"{s}_{t}_{m}" for s in ("full", "meiki") for t in (60, 75, 85) for m in (10, 20)]
    if rows[0]["fold"] == "fresh":
        keys = ["split", "pilot", "full_60_20"]
    for k in keys:
        print(k, metrics(rows, k))
    for k in ("no_retry", "conf_retry", "margin_retry"):
        print(k, retry_stats(rows, k))
    for s in ("full", "meiki"):
        times = [r[s + "_ms"] + r[s + "_score_ms"] + (r["spot_ms"] if s == "full" else 0)
                 for r in rows if s + "_score_ms" in r]
        if times:
            print(s, len(times), "fallback ms p50/p95", np.percentile(times, [50, 95]).round(3))
    # Paired cluster bootstrap over games, keeping every frame of each sampled game.
    groups = sorted({r["group"] for r in rows if r["ref"]})
    if groups:
        pairs = np.array([[sum(1 for r in rows if r["ref"] and r["group"] == g),
                           sum(int(norm(r["full_60_20"]) == r["ref"]) - int(norm(r["pilot"]) == r["ref"])
                               for r in rows if r["ref"] and r["group"] == g)] for g in groups])
        n, delta = pairs[np.random.default_rng(23).integers(len(pairs), size=(5000, len(pairs)))].sum(1).T
        print("full_60_20 vs pilot, readable groups", len(groups), "95% gain interval pp",
              np.percentile(delta * 100 / n, [2.5, 97.5]).round(2))


def run(args):
    rows = [json.loads(line) for line in args.evidence.read_text().splitlines()]
    assert len(rows) == len({r["image"] for r in rows})
    if args.fresh_labels:
        frozen = json.loads(args.model.read_text())
        if frozen["primary"] != "full_60_20":
            raise ValueError("Unexpected primary configuration")
        labels = json.loads(args.fresh_labels.read_text())
        assert set(labels) == {r["image"] for r in rows}
        if set(frozen["groups"]) & {r["group"] for r in rows}:
            raise ValueError("Training and fresh groups overlap")
        for r in rows:
            r.update(ref=labels[r["image"]], fold="fresh")
        annotate(rows, frozen["models"])
    else:
        refs = labeled(args.root)
        assert set(refs) == {r["image"] for r in rows}
        groups = sorted({r["group"] for r in rows})
        np.random.default_rng(23).shuffle(groups)
        folds = {g: i % 5 for i, g in enumerate(groups)}
        for r in rows:
            r.update(ref=refs[r["image"]], fold=folds[r["group"]])
        for k in range(5):
            validation = [r for r in rows if r["fold"] == (k + 1) % 5]
            train = [r for r in rows if r["fold"] not in (k, (k + 1) % 5)]
            test = [r for r in rows if r["fold"] == k]
            annotate(test, {s: fit(train, validation, s) for s in ("full", "meiki")})
        train = [r for r in rows if r["fold"] != 4]
        validation = [r for r in rows if r["fold"] == 4]
        models = {s: fit(train, validation, s) for s in ("full", "meiki")}
        with args.model.open("x") as out:
            json.dump(dict(groups=groups, models=models, primary="full_60_20"), out)
    with args.predictions.open("x") as out:
        for r in rows:
            print(json.dumps({k:v for k,v in r.items() if k not in ("full","meiki")}, ensure_ascii=False), file=out)
    report(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "evidence", "model", "predictions"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--fresh-labels", type=Path)
    run(parser.parse_args())
