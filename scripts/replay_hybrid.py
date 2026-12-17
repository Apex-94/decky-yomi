"""Collect offline Bottom 40% evidence once, keeping labels out of inference."""
import argparse
import csv
import json
from pathlib import Path
import tempfile
from time import perf_counter
from unittest.mock import patch

import cv2
from eval_speakers import ROOT, MODELS, MeikiOCR, main
import backend.speaker_candidates as sc
from backend.speaker_ocr import retry_name, SPOTTER, MODEL, read_name
from speaker_features import canonical_group, extract_frame_candidates


def measure(func, *args):
    start = perf_counter()
    result = func(*args)
    return result, round((perf_counter() - start) * 1000, 4)


def replay(plugin, image, path):
    bgr = cv2.imread(str(image))
    bgr = bgr[len(bgr)*60//100:]
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    if not cv2.imwrite(path, bgr, [cv2.IMWRITE_PNG_COMPRESSION, 0]):
        raise OSError(path)
    raw, ocr_ms = measure(main.run_meiki_with_topk, main.meiki_ocr_engine, bgr)
    out = dict(image=image.name, ocr_ms=ocr_ms, margin=None, confidence=None, alternative="", retry_ms=0)

    def probe(im, box, chars, original, folder):
        out["confidence"] = min(float(c.get("conf", 1)) for c in chars)
        margins = [float(k[0][1])-float(k[1][1]) for c in chars if len(k := c.get("top_k", [])) > 1]
        if margins:
            out["margin"] = min(margins)
        if out["confidence"] < .60 or (margins and min(margins) < .20):
            # Force the read for the margin arm while keeping the original rendering evidence.
            evidence = [dict(chars[0], conf=0), *chars[1:]]
            (alt, status), out["retry_ms"] = measure(retry_name, im, box, evidence, original, folder)
            if status in ("unavailable", "missing"):
                raise RuntimeError(status)
            out["alternative"] = alt
        return "", "off"

    with patch.object(main, "run_meiki_with_topk", return_value=raw), patch.object(main, "retry_name", probe):
        plugin.config.update(enable_textspot_names=False, enable_vocr6_retry=False)
        base = plugin._run_meiki_detailed(path, "crop")
        plugin.config.update(enable_textspot_names=True, enable_vocr6_retry=True)
        result = plugin._run_meiki_detailed(path, "crop")
    for key in ("speaker", "text", "chars"):
        if base[key] != result[key]:
            raise AssertionError((image.name, key))
    if result["detector_status"] in ("missing", "unavailable"):
        raise RuntimeError(result["detector_status"])
    out.update(split=result["speaker"], proposal=result["speaker_candidate"], retained=len(base["text"]),
               pilot_detector_ms=result["detector_ms"], eligible=result["detector_status"] != "off")
    bounds = plugin._result_box_bounds
    regions, out["spot_ms"] = measure(sc.name_regions, rgb, MODELS / SPOTTER)
    for key, boxes in [("full", regions), ("meiki", [])]:
        features, out[key + "_ms"] = measure(extract_frame_candidates, rgb, raw, boxes, bounds)
        out[key] = [(name, vec.tolist()) for _, _, name, vec in features]
    rows = [(bounds(r), r["text"], min(float(c.get("conf", 1)) for c in r["chars"]))
            for r in raw if r.get("chars") and not r.get("is_vertical")]
    out["menu"] = sc._looks_like_menu_or_status(rows)
    if out["eligible"]:
        def read(box):
            x, y, r, b = box
            return read_name(rgb[y:b, x:r], MODELS / MODEL)
        with patch.object(sc, "_looks_like_menu_or_status", return_value=False):
            out["rank"] = sc.rank_names(regions, rows, read)
            out["inline"] = sc._inline_or_beside_candidate(rows)
        expected = "" if out["menu"] else out["rank"] or out["inline"]
        if expected != out["proposal"]:
            raise AssertionError((image.name, "pilot mismatch"))
    return out


def inputs(root, fresh):
    if fresh:
        for item in json.loads((fresh / "manifest.json").read_text()):
            yield fresh / "images" / item["image"], canonical_group(item["image"], item["vn_id"])
        return
    with (root / "test_runs/pr9/speaker-audit.csv").open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            yield root / "test_images" / r["image"], canonical_group(r["image"])
    for r in json.loads((root / "test_runs/unseen/manifest.json").read_text()):
        yield root / "test_runs/unseen/images" / r["image"], canonical_group(r["image"], r["vn_id"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--fresh", type=Path)
    args = parser.parse_args()
    main.meiki_ocr_engine = MeikiOCR(provider="CPUExecutionProvider")
    with tempfile.TemporaryDirectory() as tmp, args.output.open("x") as out:
        Path(tmp, "models").mkdir()
        Path(tmp, "models/vocr6").symlink_to(MODELS, target_is_directory=True)
        p = main.Plugin()
        p.data_dir = tmp
        p.config = json.loads((ROOT / "defaults/config.json").read_text())
        p.config["ocr_mode"] = "bottom_40"
        for image, group in inputs(args.root, args.fresh):
            row = replay(p, image, str(Path(tmp, "frame.png")))
            print(json.dumps(dict(row, group=group), ensure_ascii=False), file=out, flush=True)
