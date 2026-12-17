"""Second-stage speaker scoring for small, low-objectness YOLOX detections."""
import hashlib
import json
from functools import lru_cache
from pathlib import Path

import numpy as np

from backend.speaker_candidates import _overlap
from backend.speaker_classifier import sigmoid

MODEL_PATH = Path(__file__).resolve().parents[1] / "defaults" / "speaker-v4.json"
MODEL_SHA256 = "0af91b031b57081e5a8b181c1ad42aff10f8dcdbe7a0ac970ac9efe9d49d22a3"
FEATURES = ("speaker", "dialogue", "ui", "log_objectness", "support", "mean_speaker",
            "aspect", "relative_height", "left_offset", "vertical_gap", "dialogue_score")


def proposals(pred, centers, sizes, scale, shape, detections):
    """Group overlapping anchors above a wider dialogue row. Reuse the same ONNX pass."""
    dialogue = [(s, b) for c, s, b in detections if c == 1 and s >= .35]
    if not dialogue:
        return
    h, w = shape
    confidence = pred[:, 4] * pred[:, 5]
    indices = np.flatnonzero((pred[:, 5] >= .20) & (confidence >= .001))
    if not len(indices):
        return
    # A bounded shortlist is enough for several proposals even on cluttered screens.
    idx = indices[np.argsort(-confidence[indices])[:64]]
    xy, wh = centers[idx], sizes[idx]
    boxes = np.concatenate((xy - .5 * wh, xy + .5 * wh), axis=1)
    boxes = np.rint(boxes / (*scale, *scale)).clip(0, (w, h, w, h)).astype(int)
    taken = np.zeros(len(idx), dtype=bool)
    for i, k in enumerate(idx):
        if taken[i]:
            continue
        x, y, r, b = box = tuple(map(int, boxes[i]))
        bh, bw = b - y, r - x
        if bh < 8 or not .7 * bh <= bw <= 12 * bh or y <= 0:
            continue
        linked = [(s, rect) for s, rect in dialogue
                  if 0 <= rect[1] - b <= 3 * bh and abs(x - rect[0]) <= 4 * bh
                  and .5 * bh <= rect[3] - rect[1] <= 2 * bh and rect[2] - rect[0] >= bw]
        if not linked or any(c == 2 and s >= .4 and _overlap(box, ub) >= .3 for c, s, ub in detections):
            continue
        score, (left, top, _, bottom) = max(linked)
        support = [j for j in range(i, len(idx)) if not taken[j] and _overlap(box, boxes[j]) >= .55]
        taken[support] = True
        if len(support) < 2:
            continue
        obj, spk, dlg, ui = pred[k, 4:8]
        yield box, np.array([spk, dlg, ui, np.log(obj), min(12, len(support)),
                             pred[idx[support], 5].mean(), bw / bh, bh / (bottom - top),
                             abs(x - left) / bh, (top - b) / bh, score])


@lru_cache(maxsize=1)
def load_model():
    data = MODEL_PATH.read_bytes()
    if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
        raise ValueError("Invalid speaker rescoring model digest")
    model = json.loads(data)
    if model["version"] != 4 or tuple(model["features"]) != FEATURES:
        raise ValueError("Incompatible speaker rescoring model")
    return model


def rank(candidates, model):
    return sorted(((float(sigmoid(vec @ model["w"] + model["bias"])), box)
                   for box, vec in candidates), reverse=True)
