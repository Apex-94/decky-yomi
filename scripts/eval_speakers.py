"""Replay screenshot layouts offline. Score optional suggestions separately from automatic splits."""
import argparse
from collections import Counter
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time

import cv2
import numpy as np
from benchmark_vocr6 import ROOT, MODELS, load_reader, normalize, overlap, verified

sys.path.insert(0, str(ROOT))
import main
from backend.speaker_classifier import norm
from meikiocr import MeikiOCR


def reviewed_frames(manifest, images):
    """Use local basenames and verify content. The review file may have stale absolute paths."""
    frames, skipped, seen = {}, Counter(), set()
    for digest, row in manifest.items():
        name = row["filename"]
        if not name or Path(name).name != name or name in seen or row["sha256"] != digest:
            raise ValueError(f"Invalid or duplicate review entry: {name}")
        seen.add(name)
        status = row["status"]
        if status == "uncertain":
            skipped["uncertain"] += 1
            continue
        if status not in ("present", "absent") or bool(norm(row["name"])) != (status == "present"):
            raise ValueError(f"Inconsistent review label: {name}")
        path = images / name
        if not path.is_file():
            skipped["missing_" + status] += 1
            continue
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Screenshot changed since review: {name}")
        frames[name] = row
    if not frames:
        raise ValueError("No scored screenshots found")
    return frames, skipped


def score_review(item, result, top, stats):
    """Reproduce the primary-or-candidate score and separately measure actual names."""
    ref = norm(item["name"])
    split = norm(result["speaker"])
    pred = split or norm(result["speaker_candidate"])
    if not ref:
        stats["absent"] += 1
        stats["fp"] += bool(pred)
        stats["false_splits"] += bool(split)
        stats["false_suggestions"] += bool(pred and not split)
        return "fp" if pred else "tn"
    stats["present"] += 1
    stats["split_wrong"] += bool(split and split != ref)
    stats["candidate_wrong"] += bool(not split and pred and pred != ref)
    group = "named" if ref.strip("?") else "anonymous"
    stats[group] += 1
    stats[group + "_exact"] += pred == ref
    stats["split_exact"] += split == ref
    stats["candidate_exact"] += bool(not split and pred == ref)
    key = "exact" if ref == pred else "wrong" if pred else "miss"
    stats[key] += 1
    if item.get("box"):
        _, y, _, b = item["box"]
        if y < top:
            stats["box_above_crop" if b <= top else "box_clipped"] += 1
    return key


def evaluate(mode, frames, images, plugin, spot, *, skipped=None, predictions=None):
    plugin.config["ocr_mode"] = mode
    stats = Counter(skipped)
    times = []
    detector_times = []
    for name, item in frames.items():
        path = images / name
        rgb = cv2.imread(str(path))
        if rgb is None:
            raise FileNotFoundError(path)
        cropped = mode.startswith("bottom")
        top = 0
        if cropped:
            top = rgb.shape[0] * (100 - int(mode.split("_")[1])) // 100
            rgb = rgb[top:]
            path = Path(plugin.data_dir, "frame.png")
            if not cv2.imwrite(str(path), rgb, [cv2.IMWRITE_PNG_COMPRESSION, 0]):
                raise OSError("Cannot write test crop")
        start = time.perf_counter()
        result = plugin._run_meiki_detailed(str(path), "crop" if cropped else True)
        times.append(1000 * (time.perf_counter() - start))
        boxes = spot(rgb) if spot else []
        candidate = normalize(result["speaker_candidate"], "name")
        status = result["detector_status"]
        if status != "off":
            detector_times.append(result["detector_ms"])
            stats["detector_" + status] += 1
        if candidate and result["speaker"]:
            raise AssertionError("Fallback must not replace an existing split")
        stats["frames"] += 1
        stats[result["speaker_retry"]] += 1
        if skipped is not None:
            if (status in ("missing", "unavailable", "classifier_unavailable")
                    or result["speaker_retry"] in ("missing", "unavailable")):
                raise RuntimeError(f"OCR model unavailable on {name}")
            key = score_review(item, result, top, stats)
            if predictions:
                box = result["speaker_box"] or result["speaker_candidate_box"]
                record = dict(filename=name, sha256=item["sha256"], mode=mode, outcome=key,
                              reference=item["name"], speaker=result["speaker"],
                              candidate=result["speaker_candidate"], detector=status,
                              retry=result["speaker_retry"], crop_top=top, elapsed_ms=round(times[-1], 2),
                              box=list(map(int, box)) if box else None)
                print(json.dumps(record, ensure_ascii=False), file=predictions)
            continue
        pred = normalize(result["speaker"], "name")
        alt = normalize(result["speaker_suggestion"], "name")
        if item["label"] != "visible":
            if item["label"] == "absent":
                stats["false_splits"] += bool(pred)
                stats["false_suggestions"] += bool(candidate)
                stats["spot_false_frames"] += bool(boxes)
            continue
        _, x, y, r, b, ref = next(row for row in item["crops"] if row[0] == "name")
        if ref == "???":
            stats["unknown_guesses"] += bool(candidate)
            stats["unknown_markers"] += candidate == ref
            continue
        ref = normalize(ref, "name")
        stats["names"] += 1
        stats["exact"] += pred == ref
        stats["extra_correct"] += candidate == ref
        stats["extra_wrong"] += bool(candidate and candidate != ref)
        stats["no_candidate"] += not (candidate or pred)
        stats["wrong"] += bool(pred and pred != ref)
        stats["missed"] += not pred
        stats["fixes"] += bool(alt and alt == ref and pred != ref)
        stats["regressions_if_accepted"] += bool(alt and alt != ref and pred == ref)
        if boxes and not pred and any(overlap(box, (x, y-top, r, b-top)) >= .5 for box in boxes):
            stats["spot_hits_on_misses"] += 1
    if skipped is not None:
        for metric in ("exact", "wrong", "miss", "fp", "present", "absent"):
            stats.setdefault(metric, 0)
    if detector_times:
        stats["detector_p50_ms"] = round(float(np.median(detector_times)), 1)
        stats["detector_p95_ms"] = round(float(np.percentile(detector_times, 95)), 1)
    print(json.dumps(dict(mode=mode, median_ms=round(float(np.median(times)), 1),
                          p95_ms=round(float(np.percentile(times, 95)), 1), **stats)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", type=Path)
    parser.add_argument("--models", action="store_true", help="Enable VOCR6 and TextSpot8 shadow scoring")
    parser.add_argument("--speaker-lite", action="store_true",
                        help="Enable --models, the hybrid ranker and Speaker Lite v5 with an empty cache")
    parser.add_argument("--modes", nargs="+")
    parser.add_argument("--reviewed", type=Path, help="SHA-256 keyed speaker review JSON (defaults to bottom_40)")
    parser.add_argument("--predictions", type=Path, help="Write reviewed per-frame outcomes to a new JSONL file")
    args = parser.parse_args()
    if args.predictions and not args.reviewed:
        parser.error("--predictions requires --reviewed")
    os.environ["HF_HUB_OFFLINE"] = "1"
    frames = json.loads((args.reviewed or Path(__file__).with_name("vocr6_crops.json")).read_text())
    skipped = None
    if args.reviewed:
        frames, skipped = reviewed_frames(frames, args.images)
    main.meiki_ocr_engine = MeikiOCR(provider="CPUExecutionProvider")
    use_models = args.models or args.speaker_lite
    spot = load_reader("spot") if use_models and not args.reviewed else None
    with tempfile.TemporaryDirectory() as tmp:
        plugin = main.Plugin()
        plugin.data_dir = tmp
        plugin.config = json.loads((ROOT / "defaults/config.json").read_text())
        plugin.config["enable_vocr6_retry"] = use_models
        plugin.config["enable_textspot_names"] = use_models
        if use_models:
            from backend.speaker_ocr import MODEL, SPOTTER

            verified(MODEL)
            verified(SPOTTER)
            Path(tmp, "models").mkdir()
            Path(tmp, "models/vocr6").symlink_to(MODELS, target_is_directory=True)
        if args.speaker_lite:
            from backend.speaker_yolox import YOLOX_MODEL, yolox_model_status

            Path(tmp, "models/yolox").symlink_to(MODELS.parent / "yolox", target_is_directory=True)
            if not yolox_model_status(tmp, YOLOX_MODEL)["verified"]:
                parser.error(f"Missing or invalid model at {MODELS.parent / 'yolox' / YOLOX_MODEL}")
            plugin.config.update(enable_yolox_speakers=True, enable_hybrid_speakers=True,
                                 enable_roi_cache=False)
        modes = args.modes or (["bottom_40"] if args.reviewed else ["bottom_40", "auto", "bottom_30"])
        output = args.predictions.open("x", encoding="utf-8") if args.predictions else nullcontext()
        with output as predictions:
            for mode in modes:
                evaluate(mode, frames, args.images, plugin, spot, skipped=skipped, predictions=predictions)
