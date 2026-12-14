"""Replay saved game screenshots through the real engine worker, using temporary settings."""
import argparse
import asyncio
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import sys
import tempfile
from time import perf_counter

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from main import Plugin


def memory(pid):
    fields = Path(f"/proc/{pid}/status").read_text().splitlines()
    return {line.split(":")[0]: round(int(line.split()[1]) / 1024, 2)
            for line in fields if line.startswith(("VmRSS:", "VmHWM:"))}


async def run(tmp, dataset, limit):
    installed = Path.home() / "homebrew/settings/decky-yomi"
    (tmp / "py_modules").symlink_to(installed / "py_modules")
    models = tmp / "models"
    models.mkdir()
    for asset in ("hub", "dakuten_cnn.npz", "ja_dialogue_lm.db"):
        path = installed / "models" / asset
        if path.exists():
            (models / asset).symlink_to(path)
    (models / "vocr6").symlink_to(Path.home() / ".cache/decky-yomi-bench/vocr6")
    from backend.speaker_yolox import YOLOX_MODEL
    yolox_cache = Path.home() / ".cache/decky-yomi-bench/yolox"
    yolox_src = yolox_cache / YOLOX_MODEL
    if not yolox_src.is_file():
        yolox_src = yolox_cache / "yolox_nano_960x256_fp32.onnx"
    if yolox_src.is_file():
        (models / "yolox").mkdir(exist_ok=True)
        (models / "yolox" / YOLOX_MODEL).symlink_to(yolox_src)
    os.environ["HF_HUB_OFFLINE"] = "1"
    p = Plugin()
    p.data_dir = str(tmp)
    p.config = json.loads((ROOT / "defaults/config.json").read_text())
    p.config.update(enable_textspot_names=True, enable_vocr6_retry=True)
    games = defaultdict(list)
    for r in json.loads((dataset / "manifest.json").read_text()):
        games[r["vn_id"]].append(r["image"])
    games = dict([(g, frames) for g, frames in games.items() if len(frames) >= 4][:limit])
    if not games:
        raise ValueError("Need at least one game with four ordered frames")
    records = []
    totals = Counter()
    current = {}

    async def capture(region):
        current["captures"] += 1
        path = str(tmp / "frame.png")
        with Image.open(dataset / "images" / filename) as im:
            im.convert("RGB").save(path, compress_level=0)
        p._crop_image(path, region)
        return path

    async def analyze(path, policy, speaker_roi=None, confirmed_names=None):
        if confirmed_names:
            w_args = [path, policy, speaker_roi, confirmed_names]
        elif speaker_roi is not None:
            w_args = [path, policy, speaker_roi]
        else:
            w_args = [path, policy]
        result = await p._worker_call("_analyze_frame", *w_args)
        current["detector"] = result[0].get("_detector_status", "off")
        return result

    p._capture_stable_frame = capture
    p._analyze_frame = analyze
    start = perf_counter()
    try:
        engines = await p._worker_call("_init_engines")
        init_ms = (perf_counter() - start) * 1000
        if not all(engines.get(key) for key in ("meikiocr", "dictionary", "segmentation")):
            raise RuntimeError(engines)
        pid = p.engine_process.pid
        initial = memory(pid)
        print("Worker ready", engines, initial, file=sys.stderr, flush=True)
        for game, frames in games.items():
            for i, filename in enumerate(frames):
                baseline = {}
                # Alternate ordering to distribute first-use costs between arms.
                arms = ["pilot", "hybrid"] if i % 2 == 0 else ["hybrid", "pilot"]
                if (models / "yolox" / YOLOX_MODEL).is_file():
                    arms.append("yolox_roi")
                for arm in arms + ["auto_full", "auto_cache"]:
                    auto = arm.startswith("auto")
                    p.config.update(ocr_mode="auto" if auto else "bottom_40",
                                    enable_roi_cache=arm in ("auto_cache", "yolox_roi"),
                                    enable_hybrid_speakers=arm == "hybrid",
                                    enable_yolox_speakers=arm == "yolox_roi")
                    cached = arm == "auto_cache" and bool(p._get_roi_cache().capture_roi(game))
                    spk_cached = bool(p._get_roi_cache().get_speaker_region(game)) if arm == "yolox_roi" else False
                    current = dict(arm=arm, game=game, frame=i, cached=cached, speaker_roi=spk_cached, captures=0)
                    start = perf_counter()
                    result = await p.capture_and_analyze(app_id=game)
                    ms = (perf_counter() - start) * 1000
                    if result.get("error") and not result["error"].startswith("No text detected"):
                        raise RuntimeError(result["error"])
                    if current["detector"] in ("missing", "unavailable", "classifier_unavailable"):
                        raise RuntimeError(current["detector"])
                    body = result.get("raw_text", "")
                    split = result.get("ocr_speaker", "")
                    candidate = result.get("ocr_speaker_candidate", "")
                    if split and candidate:
                        raise AssertionError("split and candidate both set")
                    if not auto:
                        signature = (body, split, result.get("soft_hints"), result.get("words"))
                        if baseline.setdefault("signature", signature) != signature:
                            raise AssertionError((game, i, "dialogue changed"))
                        baseline[arm] = candidate
                    elif arm == "auto_full":
                        baseline["full"] = (body, split, candidate)
                    else:
                        current["differs_from_full"] = baseline["full"] != (body, split, candidate)
                    records.append(dict(current, ms=round(ms, 2), chars=len(body), **memory(pid)))
                if baseline["pilot"] and baseline["pilot"] != baseline["hybrid"]:
                    raise AssertionError("replaced an existing suggestion")
                totals["added"] += bool(baseline["hybrid"] and not baseline["pilot"])
            print(game, len(records), file=sys.stderr, flush=True)
        summary = {}
        for arm in ("pilot", "hybrid", "yolox_roi", "auto_full", "auto_cache", "cache_hits"):
            subset = [r for r in records if r["arm"] == arm or (arm == "cache_hits" and r["cached"])]
            if subset:
                summary[arm] = dict(frames=len(subset), captures=sum(r["captures"] for r in subset),
                    ms_p50_p95=np.percentile([r["ms"] for r in subset], [50, 95]).round(1).tolist(),
                    peak_mib=max(r["VmHWM"] for r in subset),
                    median_rss_mib=round(float(np.median([r["VmRSS"] for r in subset])), 1),
                    detectors=dict(Counter(r["detector"] for r in subset)))
        return dict(games=len(games), init_ms=round(init_ms, 1), initial=initial, summary=summary,
                    added=totals["added"], records=records)
    finally:
        proc = getattr(p, "engine_process", None)
        if proc and proc.returncode is None:
            proc.stdin.close()
            await proc.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--games", type=int, default=12)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        report = asyncio.run(run(Path(tmp), args.dataset, args.games))
    with args.output.open("x") as out:
        json.dump(report, out, indent=2)
