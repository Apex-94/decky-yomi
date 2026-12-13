"""Offline Deck benchmark. See docs/vocr6-benchmark.md for inputs and limitations."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import unicodedata
from time import perf_counter

import cv2
import numpy as np
import onnxruntime  # Load the shared runtime before measuring model RSS.

ROOT = Path(__file__).resolve().parents[1]
MODELS = Path.home() / ".cache/decky-yomi-bench/vocr6"
# bee-san/vita-vn-ocr v0.5.1-onnx.2
HASHES = {
    "VOCR6.2_L_fast.onnx": "3084fb3bd1332832c872009d869d267d5acd1bd69d26c80f742aa2f31a80c938",
    "VOCR6.2_N_fast.onnx": "087d4ce2456c7ffd4e532e934421efd0691dd43e8c801ed8ca03f949c8827cc1",
    "VOCR6.2_S_fast.onnx": "816bdfad4441d67fdcda23e4555fe585649384032a334687eb954bddcc4f1ab1",
    "textspot8_int8.onnx": "b4c062bf5c7767efa7cfad3114e67d921826c65f943eb78e3d254f314bc5f0ad",
    "vocr_onnx.py": "3652de02857a2816abad7dc9dfd9b66dd756752478b56254e772dedf354d54fb",
}


def verified(name):
    path = MODELS / name
    if hashlib.sha256(path.read_bytes()).hexdigest() != HASHES[name]:
        raise ValueError(f"Unexpected digest for {path}")
    return path


def load_reader(tier):
    if tier == "meiki":
        from meikiocr import MeikiOCR
        engine = MeikiOCR(provider="CPUExecutionProvider")
        return lambda image: engine.run_recognition([image])[0]["text"]

    spec = importlib.util.spec_from_file_location("vocr_onnx", verified("vocr_onnx.py"))
    api = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = api
    spec.loader.exec_module(api)
    if tier.startswith("spot"):
        engine = api.Spotter(verified("textspot8_int8.onnx"), threads=2)
        tag = list(engine.classes).index("name")
        return lambda frame: [b for b in engine.spot(frame[:, :, ::-1]).boxes if b.tag == tag]

    engine = api.Recognizer(verified(f"VOCR6.2_{tier}_fast.onnx"), threads=2)

    def read(image):
        grey = api.grey_of(image[:, :, ::-1])
        h, w = grey.shape
        return engine.read(grey, invert=api.line_dark(grey, (0, 0, w, h))).text

    return read


def normalize(s, kind):
    text = "".join(unicodedata.normalize("NFKC", s).split())
    return text.strip("【】〔〕") if kind == "name" else text


def distance(a, b):
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            row.append(min(row[-1] + 1, prev[j] + 1, prev[j-1] + (x != y)))
        prev = row
    return prev[-1]


def rss():
    return int(Path("/proc/self/status").read_text().split("VmRSS:")[1].split()[0]) / 1024


def cases(spot, bottom=False, *, spelling=False):
    # Freeze crops across engines. Boxes use original pixels with exclusive right/bottom.
    frames = json.loads(Path(__file__).with_name("vocr6_crops.json").read_text(encoding="utf-8"))
    if len(frames) != 90:
        raise ValueError("Expected the 90-frame audit")
    for name, item in frames.items():
        if not spot and not item["crops"]:
            continue
        frame = cv2.imread(str(ROOT / "test_images" / name))
        if frame is None:
            raise FileNotFoundError(name)
        h, w = frame.shape[:2]
        offset = int(h * 0.6) if bottom else 0
        target = None
        for kind, x, y, r, b, ref in item["crops"]:
            if not (0 <= x < r <= w and 0 <= y < b <= h):
                raise ValueError(f"Invalid crop for {name}")
            if kind == "name":
                target = ref if spelling else (x, y-offset, r, b-offset)
            if not spot:
                yield "unknown" if ref == "???" else kind, frame[y:b, x:r].copy(), ref
        if spot:
            if (target is not None) != (item["label"] == "visible"):
                raise ValueError(f"Missing or unexpected name for {name}")
            yield item["label"], frame[offset:], target


def pipeline():
    """Read only an unambiguous name box. Never select a box using the reference."""
    detect, read = load_reader("spot"), load_reader("L")
    for bottom in (False, True):
        scores = {}
        for label, frame, ref in cases(True, bottom, spelling=True):
            if label == "unclear":
                continue
            kind = "unknown" if ref == "???" else label
            row = scores.setdefault(kind, dict(total=0, none=0, multiple=0, nonempty=0, exact=0))
            row["total"] += 1
            boxes = detect(frame)
            if len(boxes) != 1:
                row["multiple" if boxes else "none"] += 1
                continue
            box = boxes[0]
            crop = frame[box.y:box.y + box.h, box.x:box.x + box.w]
            pred = normalize(read(crop), "name")
            row["nonempty"] += int(bool(pred))
            row["exact"] += int(ref is not None and pred == normalize(ref, "name"))
        print(json.dumps(dict(model="pipeline40" if bottom else "pipeline", scores=scores)))


def overlap(box, target):
    x, y, r, b = target
    width = max(0, min(r, box.x + box.w) - max(x, box.x))
    height = max(0, min(b, box.y + box.h) - max(y, box.y))
    area = width * height
    return area / ((r-x)*(b-y) + box.w*box.h - area)


def latency(times):
    return dict(median_ms=round(median(times), 2), p95_ms=round(float(np.percentile(times, 95)), 2))


def retry():
    from meikiocr import MeikiOCR
    meiki = MeikiOCR(provider="CPUExecutionProvider")
    samples = list(cases(False))
    baseline = [meiki.run_recognition([image])[0] for _, image, _ in samples]
    before = rss()
    large = load_reader("L")
    peak = rss()
    result = {}
    for (kind, image, target), base in zip(samples, baseline):
        row = result.setdefault(kind, dict(total=0, retries=0, fixed=0, broken=0, errors=0, exact=0))
        low = min((c["conf"] for c in base["chars"]), default=0) < .60
        initial = normalize(base["text"], kind)
        final = normalize(large(image), kind) if low else initial
        peak = max(peak, rss())
        ref = normalize(target, kind)
        row["total"] += 1
        row["retries"] += int(low)
        row["fixed"] += int(initial != ref and final == ref)
        row["broken"] += int(initial == ref and final != ref)
        row["errors"] += distance(final, ref)
        row["exact"] += int(final == ref)
    print(json.dumps(dict(model="retry", scores=result, max_sampled_delta_mib=round(peak-before, 2))), flush=True)


def run(tier):
    spot = tier.startswith("spot")
    items = cases(spot, tier == "spot40")
    if not spot:
        items = list(items)
    before = rss()
    start = perf_counter()
    read = load_reader(tier)
    result = dict(model=tier, load_ms=round(1000*(perf_counter()-start), 2),
                  load_mib=round(rss()-before, 2))
    times, scores = {}, {}
    peak = rss()
    for kind, image, target in items:
        for rep in range(1 if spot else 3):
            start = perf_counter()
            pred = read(image)
            ms = 1000*(perf_counter()-start)
            peak = max(peak, rss())
            if "first_ms" not in result:
                result["first_ms"] = round(ms, 2)
            else:
                times.setdefault(kind, []).append(ms)
            if rep:
                continue
            row = scores.setdefault(kind, dict(count=0))
            row["count"] += 1
            if spot:
                row["frames_with_name"] = row.get("frames_with_name", 0) + int(bool(pred))
                row["boxes"] = row.get("boxes", 0) + len(pred)
                if target:
                    row["hits"] = row.get("hits", 0) + int(any(overlap(b, target) >= .5 for b in pred))
            else:
                a, b = normalize(pred, kind), normalize(target, kind)
                row["exact"] = row.get("exact", 0) + (a == b)
                row["errors"] = row.get("errors", 0) + distance(a, b)
                row["chars"] = row.get("chars", 0) + len(b)
    for kind, row in scores.items():
        if not spot:
            row.update(latency(times[kind]), cer_pct=round(100*row["errors"]/row["chars"], 2))
    if spot:
        result.update(latency(sum(times.values(), [])))
    result.update(scores=scores, max_sampled_delta_mib=round(peak-before, 2))
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    os.environ["HF_HUB_OFFLINE"] = "1"
    tiers = ["meiki", "S", "N", "L", "spot", "spot40", "retry"]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", nargs="?", choices=tiers + ["pipeline"])
    args = parser.parse_args()
    if args.model == "pipeline":
        pipeline()
    elif args.model == "retry":
        retry()
    elif args.model:
        run(args.model)
    else:
        for tier in tiers:
            subprocess.run([sys.executable, __file__, tier], check=True)
