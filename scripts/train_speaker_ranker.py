"""Offline frame-level speaker ranking. No training on fresh or holdout frames."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re

import numpy as np
from validate_speakers import fit, metrics, norm, rank

LABEL = re.compile(r"[ぁ-ゖァ-ヺ一-龯々ー・][ぁ-ゖァ-ヺ一-龯々ー・0-9A-Za-z&＆]{0,11}|[A-Z][a-z]{1,15}")


def visual_features(bgr, vec):
    """Contrast the label with a band below it. Never encode game or character identity."""
    import cv2
    h, w = bgr.shape[:2]
    x, y, width, height = np.rint(np.array(vec[:4])*[w, h, w, h]).astype(int)

    def describe(top):
        crop = bgr[max(0, top):max(0, top+height), max(0, x):max(0, x+width)]
        if not crop.size:
            return np.zeros(9)
        patch = cv2.resize(crop, (48, 16), interpolation=cv2.INTER_AREA).astype(np.float32)/255
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        gx, gy = np.abs(np.diff(gray, axis=1)), np.abs(np.diff(gray, axis=0))
        return np.r_[patch.mean((0, 1)), patch.std((0, 1)), gx.mean(), gy.mean(), gray.std()]

    label = describe(y)
    below = describe(y+round(1.5*height))
    return np.r_[label, np.abs(label-below)].tolist()


def candidates(rows, mode, bgr=None):
    """Pool duplicates before scoring so repeated detector boxes cannot inflate probability."""
    pool = {}
    for raw, vec, readings, _ in rows:
        if not vec[19]:
            continue
        votes = Counter(filter(None, map(norm, readings)))
        names = [raw]
        if mode in ("fusion", "visual"):
            names.extend(s for s, n in votes.items() if n >= 2 and s != raw)
        for name in names:
            if not LABEL.fullmatch(name):
                continue
            features = list(vec)
            if mode != "layout":
                # Views share a recognizer. Agreement is a feature, not independent evidence.
                features += [float(name == raw), votes[name]/4, votes[raw]/4,
                             max((n for s, n in votes.items() if s != name), default=0)/4,
                             float(name in map(norm, readings[:2])), abs(len(raw)-len(name))/10]
            if mode == "visual":
                features.extend(visual_features(bgr, vec))
            priority = (votes[name], name == raw, vec[21], vec[23])
            if name not in pool or priority > pool[name][0]:
                pool[name] = (priority, features)
    return {s: pair[1] for s, pair in pool.items()}


def matrix(frames, mode):
    x, y, ids = [], [], []
    for i, row in enumerate(frames):
        for name, vec in row[mode].items():
            x.append(vec)
            y.append(float(name == row["ref"]))
            ids.append(i)
    return np.array(x), np.array(y), np.array(ids)


def probabilities(logits, ids):
    # A fixed zero logit for abstention in each frame anchors all learned name scores.
    z = np.exp(np.clip(logits, -40, 40))
    return z / (1 + np.bincount(ids, weights=z)[ids])


def train(frames, validation, mode):
    x, y, ids = matrix(frames, mode)
    mu, sd = x.mean(0), np.maximum(x.std(0), .1)
    x = (x - mu) / sd
    w, b = np.zeros(x.shape[1]), 0.
    for _ in range(600):
        err = probabilities(x @ w + b, ids) - y
        w -= .35 * (x.T @ err + 2*w) / len(y)
        b -= .35 * err.mean()
    w = w / sd
    b -= mu @ w
    v, labels, idx = matrix(validation, mode)
    logits = v @ w + b
    a, c = 1., 0.
    for _ in range(300):
        err = probabilities(a*logits + c, idx) - labels
        a = max(.05, a - .1 * (err @ logits + a - 1) / len(labels))
        c -= .1 * (err.sum() + c) / len(labels)
    return dict(version=1, mode=mode, w=(a*w).tolist(), bias=float(a*b+c))


def predict(pool, model):
    if not pool:
        return "", 0.
    values = np.array(list(pool.values())) @ model["w"] + model["bias"]
    p = probabilities(values, np.zeros(len(values), dtype=int))
    best = int(p.argmax())
    return list(pool)[best], float(p[best])


MODES = ("layout", "agreement", "fusion", "visual")


def cascade(layout, fusion, has_label):
    # A confident spelling cannot rescue an uncertain spatial association.
    if has_label:
        return layout[0] if layout[1] >= .80 else ""
    return fusion[0] if fusion[1] >= .60 else ""


def suggest(rows, models, *, eligible, menu, pilot):
    """Apply frozen models only to unresolved frames. Caller supplies the pilot result."""
    if pilot or menu or not eligible:
        return pilot
    raw = candidates(rows, "layout")
    if raw:
        return cascade(predict(raw, models["layout"]), ("", 0.), True)
    return cascade(("", 0.), predict(candidates(rows, "fusion"), models["fusion"]), False)


def dataset(root, evidence):
    rows = [json.loads(s) for s in (root/"test_runs/task23/development.jsonl").read_text().splitlines()]
    data = [json.loads(s) for s in evidence.read_text().splitlines()]
    views = {r["image"]: r for r in data}
    if len(rows) != 335 or len(data) != len(rows) or set(views) != {r["image"] for r in rows}:
        raise ValueError("Expected one view per development image")
    for r in rows:
        v = views[r["image"]]
        if r["group"] != v["group"] or r["fold"] not in range(5):
            raise ValueError("Mismatched game or fold")
        r["full"] = [(s, vec) for s, vec, _, _ in v["rows"]]
        r["cost"] = sum(t for _, _, _, t in v["rows"])
        import cv2
        path = root/"test_images"/r["image"]
        if not path.is_file():
            path = root/"test_runs/unseen/images"/r["image"]
        bgr = cv2.imread(str(path))
        bgr = bgr[len(bgr)*60//100:]
        for mode in MODES:
            r[mode] = candidates(v["rows"], mode, bgr)
    # Keep the existing anchor fold and merge related titles for both arms.
    aliases = {"fate_hollow_ataraxia": "fate_stay_night", "v12": "key_adv",
               "steins_gate": "chaos", "robotics_notes": "chaos", "noble_works": "yuzusoft_adv",
               "v27519": "alicesoft", "cartagra_tsuki_kurui_no_yamai": "kara_no_shoujo_the_second_episode"}
    folds = {r["group"]: r["fold"] for r in rows}
    for r in rows:
        if r["group"] in aliases:
            r["group"] = aliases[r["group"]]
            r["fold"] = folds[r["group"]]
    return [r for r in rows if r["ref"] is not None]


def evaluate(rows):
    for k in range(5):
        tr = [r for r in rows if r["fold"] not in (k, (k+1) % 5)]
        val = [r for r in rows if r["fold"] == (k+1) % 5]
        test = [r for r in rows if r["fold"] == k]
        if sum(len({r["group"] for r in part}) for part in (tr, val, test)) != len({r["group"] for r in rows}):
            raise ValueError("Game leakage")
        old = fit(tr, val, "full")
        models = {mode: train(tr, val, mode) for mode in MODES}
        for r in test:
            active = r["eligible"] and not r["menu"]
            name, score, gap = rank(r["full"], old)
            r["baseline"] = r["pilot"] or (name if active and score >= .60 and gap >= .20 else "")
            for mode, model in models.items():
                name, prob = predict(r[mode], model)
                r[mode+"_top"] = name
                r[mode+"_prob"] = prob
                for t in (60, 80, 95):
                    pred = name if active and prob >= t/100 else ""
                    r[mode+str(t)] = r["pilot"] or pred
                    r[mode+"_extra"+str(t)] = r["baseline"] or pred
            r["cascade"] = r["pilot"] or (cascade(
                (r["layout_top"], r["layout_prob"]), (r["fusion_top"], r["fusion_prob"]),
                bool(r["layout"])) if active else "")
    report = {}
    for key in ["pilot", "baseline", "cascade"] + [m+suffix+str(t) for m in MODES for suffix in ("", "_extra") for t in (60, 80, 95)]:
        report[key] = metrics(rows, key)
    for m in MODES:
        report[m+"_oracle"] = sum(bool(r["ref"]) and r["ref"] in r[m] and not r["baseline"]
                                  and r["eligible"] and not r["menu"] for r in rows)
    costs = [r["cost"] for r in rows if r["eligible"] and not r["menu"] and not r["baseline"]]
    report["view_ms_p50_p95"] = np.percentile(costs, [50, 95]).tolist()
    rescue = [r for r in rows if r["eligible"] and not r["menu"] and not r["pilot"]
              and not r["layout"] and any(vec[19] for _, vec in r["full"])]
    report["rescue_frames"] = len(rescue)
    report["rescue_view_ms"] = [round(r["cost"], 3) for r in rescue]
    groups = sorted({r["group"] for r in rows if r["ref"]})
    pairs = np.array([[sum(r["group"] == g and bool(r["ref"]) for r in rows),
                       sum(int(norm(r["cascade"]) == r["ref"]) - int(norm(r["baseline"]) == r["ref"])
                           for r in rows if r["group"] == g and r["ref"])] for g in groups])
    counts = pairs[np.random.default_rng(25).integers(len(groups), size=(5000, len(groups)))].sum(axis=1)
    report["cascade_gain_pp_ci95"] = np.percentile(100*counts[:, 1]/counts[:, 0], [2.5, 97.5]).tolist()
    report["groups"] = len(set(r["group"] for r in rows))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=0)
    for key in ("root", "views", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    rows = dataset(args.root, args.views)
    report = evaluate(rows)
    models = {m: train([r for r in rows if r["fold"] != 4], [r for r in rows if r["fold"] == 4], m)
              for m in MODES}
    groups = sorted({r["group"] for r in rows})
    report["stress"] = []
    for seed in range(args.repeats):
        folds = {g: i % 5 for i, g in enumerate(np.random.default_rng(seed).permutation(groups))}
        repeat = evaluate([dict(r, fold=folds[r["group"]]) for r in rows])
        report["stress"].append({key: repeat[key] for key in ("baseline", "cascade")})
    args.output.mkdir(parents=True, exist_ok=False)
    for key, value in (("metrics", report), ("models", models)):
        (args.output/(key+".json")).write_text(json.dumps(value, indent=2, sort_keys=True))
    with (args.output/"predictions.jsonl").open("x") as out:
        for r in rows:
            print(json.dumps({k:v for k,v in r.items() if k not in (*MODES, "full")}, ensure_ascii=False), file=out)
    print(report)
