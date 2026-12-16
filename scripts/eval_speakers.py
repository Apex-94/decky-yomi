"""Replay screenshot layouts offline. Score optional suggestions separately from automatic splits."""
import argparse
from collections import Counter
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
from meikiocr import MeikiOCR


def evaluate(mode, frames, images, plugin, spot):
    plugin.config["ocr_mode"] = mode
    stats = Counter()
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
        pred = normalize(result["speaker"], "name")
        alt = normalize(result["speaker_suggestion"], "name")
        stats["frames"] += 1
        stats[result["speaker_retry"]] += 1
        if item["label"] != "visible":
            if item["label"] == "absent":
                stats["false_splits"] += bool(pred)
                stats["false_suggestions"] += bool(candidate)
                stats["spot_false_frames"] += bool(boxes)
            continue
        _, x, y, r, b, ref = next(row for row in item["crops"] if row[0] == "name")
        if ref == "???":
            stats["unknown_guesses"] += bool(candidate)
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
    parser.add_argument("--modes", nargs="+", default=["bottom_40", "auto", "bottom_30"])
    args = parser.parse_args()
    os.environ["HF_HUB_OFFLINE"] = "1"
    main.meiki_ocr_engine = MeikiOCR(provider="CPUExecutionProvider")
    frames = json.loads(Path(__file__).with_name("vocr6_crops.json").read_text())
    use_models = args.models or args.speaker_lite
    spot = load_reader("spot") if use_models else None
    with tempfile.TemporaryDirectory() as tmp:
        plugin = main.Plugin()
        plugin.data_dir = tmp
        plugin.config = json.loads((ROOT / "defaults/config.json").read_text())
        plugin.config["enable_vocr6_retry"] = use_models
        plugin.config["enable_textspot_names"] = use_models
        if use_models:
            Path(tmp, "models").mkdir()
            Path(tmp, "models/vocr6").symlink_to(MODELS, target_is_directory=True)
        if args.speaker_lite:
            from backend.speaker_ocr import MODEL
            from backend.speaker_yolox import YOLOX_MODEL, yolox_model_status

            Path(tmp, "models/yolox").symlink_to(MODELS.parent / "yolox", target_is_directory=True)
            if not yolox_model_status(tmp, YOLOX_MODEL)["verified"]:
                parser.error(f"Missing or invalid model at {MODELS.parent / 'yolox' / YOLOX_MODEL}")
            verified(MODEL)
            plugin.config.update(enable_yolox_speakers=True, enable_hybrid_speakers=True,
                                 enable_roi_cache=False)
        for mode in args.modes:
            evaluate(mode, frames, args.images, plugin, spot)
