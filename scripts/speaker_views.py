"""Collect label-free VOCR6 crop views for the PR9 speaker experiment."""
import argparse
import json
from pathlib import Path
from time import perf_counter

import cv2
from replay_hybrid import inputs, main, MeikiOCR, MODELS, sc, SPOTTER, MODEL, read_name
from backend.speaker_classifier import extract_frame_candidates


def views(rgb, box, read):
    x, y, r, b = map(int, box)
    h = b - y
    # The asymmetric views test missed suffixes and icons attached to the right edge.
    for pad, right in [(0, 0), (.12, .12), (.1, .8), (.08, -.8)]:
        p = round(h * pad)
        rect = (max(0, x-p), max(0, y-p), min(rgb.shape[1], r+round(h*right)), min(rgb.shape[0], b+p))
        yield read(rect) if rect[2] - rect[0] >= .5*h else ""


def collect(image):
    bgr = cv2.imread(str(image))
    bgr = bgr[len(bgr)*60//100:]
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    raw = main.run_meiki_with_topk(main.meiki_ocr_engine, bgr)
    regions = sc.name_regions(rgb, MODELS / SPOTTER)
    cache = {}

    def read(box):
        x, y, r, b = key = tuple(map(int, box))
        if key not in cache:
            cache[key] = read_name(rgb[y:b, x:r], MODELS / MODEL)
        return cache[key]

    candidates = extract_frame_candidates(rgb, raw, regions, main.Plugin()._result_box_bounds, read)
    rows = []
    for box, _, name, vec in candidates:
        start = perf_counter()
        values = list(views(rgb, box, read)) if vec[19] else []
        rows.append([name, vec.tolist(), values, (perf_counter()-start)*1000])
    return dict(image=image.name, rows=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    main.meiki_ocr_engine = MeikiOCR(provider="CPUExecutionProvider")
    with args.output.open("x") as out:
        for image, group in inputs(args.root, None):
            print(json.dumps(dict(collect(image), group=group), ensure_ascii=False), file=out, flush=True)
