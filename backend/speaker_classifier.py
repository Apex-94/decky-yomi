"""Optional Bottom 40% suggestions. Keep the version-1 feature order fixed."""
import hashlib
import json
from functools import lru_cache
from pathlib import Path
import re
import unicodedata

import numpy as np

from backend.speaker_candidates import _is_dialogue_text, _overlap, _PARTICLES, _STATUS_RE, _VN_CONTROLS

MODEL_PATH = Path(__file__).resolve().parents[1] / "defaults" / "speaker-v1.json"
MODEL_SHA256 = "e848ca633e843b4ac85086946165d8491740809458f04b78d7c27d3e5b582ea0"


@lru_cache(maxsize=1)
def load_classifier(path, modified_ns):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
        raise ValueError("Invalid speaker classifier digest")
    model = json.loads(data)
    if model["version"] != 1 or len(model["w"]) != 26:
        raise ValueError("Incompatible speaker classifier")
    return model


def classify(rgb, original, regions, bounds, read, box_out=None):
    model = load_classifier(MODEL_PATH, MODEL_PATH.stat().st_mtime_ns)
    candidates = extract_frame_candidates(rgb, original, regions, bounds, read)
    name, score, gap = rank([(name, vec) for _, _, name, vec in candidates], model)
    if score >= .60 and gap >= .20 and name:
        if box_out is not None:
            for box, _, cname, _ in candidates:
                if cname == name:
                    box_out.append(list(map(int, box)))
                    break
        return name
    return ""


def sigmoid(z):
    return 1 / (1 + np.exp(-np.clip(z, -30, 30)))


def rank(candidates, model):
    if not candidates:
        return "", 0., 0.
    w = np.asarray(model["w"])
    x = np.asarray([v[:len(w)] for _, v in candidates])
    scores = sigmoid(x @ w + model["bias"])
    # Repeated proposals for the same label do not represent competing names.
    names = {}
    for (name, vec), score in zip(candidates, scores):
        if name and (name not in names or score > names[name][0]):
            names[name] = (float(score), bool(vec[19]))  # txt_nearby_quoted
    if not names:
        return "", 0., 0.
    ordered = sorted(names, key=lambda n: -names[n][0])
    best = ordered[0]
    score, quoted = names[best]
    second = names[ordered[1]][0] if len(ordered) > 1 else 0.
    # The original OCR prefix can include voice icons, sentence fragments
    # or an anonymous placeholder. Never promote a lower-ranked label instead.
    plausible = re.fullmatch(r"[ぁ-ゖァ-ヺ一-龯々ー・][ぁ-ゖァ-ヺ一-龯々ー・0-9A-Za-z&＆]{0,11}|[A-Z][a-z]{1,15}", best)
    return best if quoted and plausible else "", score, score - second


def norm(s):
    s = unicodedata.normalize("NFKC", s or "")
    return re.sub(r"\s+", "", s).strip("【】〔〕・◆◇()（）「」『』[]").lower()


def extract_frame_candidates(rgb: np.ndarray, raw_rows: list, ts_regions: list, bounds_fn, read):
    """Build candidate feature vectors and readable candidate text strings for one frame."""
    H, W = rgb.shape[:2]
    rows = []
    for r in raw_rows:
        rect = bounds_fn(r)
        if not rect or r.get("is_vertical"):
            continue
        t = (r.get("text") or "").strip()
        if not t:
            continue
        chars = r.get("chars") or []
        confs = [float(c.get("conf", 1.0)) for c in chars] or [1.0]
        rows.append((rect, t, sum(confs) / len(confs), min(confs)))

    # Identify dialogue anchor lines for relational features
    dlg_rows = [(rect, t) for rect, t, _, _ in rows if _is_dialogue_text(t)]
    if dlg_rows:
        anchor_rect, _ = max(dlg_rows, key=lambda x: (x[0][2] - x[0][0]) * (1 + int(x[1].startswith(("「", "『")))))
        dlg_h = max(1, anchor_rect[3] - anchor_rect[1])
    else:
        dlg_h = max(12, int(H * 0.05))

    short_menu = sum(1 for _, t, _, _ in rows if len(t) <= 12 and not t.endswith(("。", "！", "？", "…", "」", "』")))
    menu_density = short_menu / max(1, len(rows))

    candidates = []
    seen_boxes = []

    def add_cand(box, text, mean_c, min_c, matched, det_iou, det_margin):
        x1, y1, x2, y2 = box
        bw, bh = max(1, x2 - x1), max(1, y2 - y1)
        s = text.strip()
        if not s or len(s) > 14 or s.lower().lstrip("*・") in _VN_CONTROLS or _STATUS_RE.search(s):
            return
        below = [
            (r, dt) for r, dt in dlg_rows
            if r != box and -0.2 * bh <= r[1] - y2 <= 4.5 * bh and r[2] - r[0] >= max(2.5 * (r[3] - r[1]), bw)
        ]
        beside = [
            (r, dt) for r, dt in dlg_rows
            if r != box and 0 <= r[0] - x2 <= 5.0 * bh and min(r[3], y2) - max(r[1], y1) >= 0.3 * bh
            and r[2] - r[0] >= max(2.5 * (r[3] - r[1]), bw)
        ]
        ref_dlg = (below or beside or dlg_rows)
        if ref_dlg:
            dr, dt = ref_dlg[0]
            dh = max(1, dr[3] - dr[1])
            dw = max(1, dr[2] - dr[0])
            gap_h = (dr[1] - y2) / dh if below else (dr[0] - x2) / dh
            h_ratio = bh / dh
            w_ratio = bw / dw
            x_align = (x1 - dr[0]) / dh
            nearby_quoted = float(any(d.startswith(("「", "『")) or d.endswith(("」", "』")) for _, d in (below or beside)))
        else:
            gap_h, h_ratio, w_ratio, x_align, nearby_quoted = 5.0, bh / dlg_h, bw / max(1, W), 0.0, 0.0

        clean = norm(s)
        n_ch = max(1, len(clean))
        has_br = float(s.startswith("【") or s.endswith(("】", "〕")))
        kanji_f = len(re.findall(r"[一-龯々]", clean)) / n_ch
        kata_f = len(re.findall(r"[ァ-ヺー]", clean)) / n_ch
        hira_f = len(re.findall(r"[ぁ-ゖ]", clean)) / n_ch
        ascii_only = float(clean.isascii())
        ends_part = float(clean.endswith(_PARTICLES))

        vec = np.array([
            x1 / W, y1 / H, bw / W, bh / H, min(20.0, bw / bh),
            float(bool(below)), float(bool(beside)), np.clip(gap_h, -3.0, 6.0), np.clip(h_ratio, 0.0, 4.0),
            np.clip(w_ratio, 0.0, 2.0), np.clip(x_align, -8.0, 8.0), menu_density,
            min(15, len(clean)) / 15.0, has_br, kanji_f, kata_f, hira_f, ascii_only, ends_part, nearby_quoted,
            mean_c, min_c, float(matched),
            det_iou, min(100, det_margin) / 100.0, float(det_margin > 0),
        ], dtype=np.float32)
        candidates.append((box, s, clean, vec))
        seen_boxes.append(box)

    # 1. MeikiOCR row candidates (+ prefix splits before 「/『/【)
    for rect, text, mean_c, min_c in rows:
        best_iou, best_margin = 0.0, 0
        for tbox, tm in ts_regions:
            ov = _overlap(rect, tbox)
            if ov > best_iou:
                best_iou, best_margin = ov, tm
        add_cand(rect, text, mean_c, min_c, True, best_iou, best_margin)
        m_br = re.fullmatch(r"【([^】〕]{1,8})[】〕]\s*(.+)", text)
        m_q = re.fullmatch(r"([ぁ-ゖァ-ヺ一-龯々ー・]{1,8})([「『].+)", text)
        if m_br and len(m_br[2].strip()) >= 4:
            px2 = min(rect[2], rect[0] + int((rect[2] - rect[0]) * (len(m_br[1]) + 2) / max(1, len(text))))
            add_cand((rect[0], rect[1], px2, rect[3]), f"【{m_br[1]}】", mean_c, min_c, True, best_iou, best_margin)
        elif m_q and len(m_q[2].strip()) >= 4:
            px2 = min(rect[2], rect[0] + int((rect[2] - rect[0]) * len(m_q[1]) / max(1, len(text))))
            add_cand((rect[0], rect[1], px2, rect[3]), m_q[1], mean_c, min_c, True, best_iou, best_margin)

    # 2. Unmatched TextSpot8 proposals (with VOCR6 crop read)
    for tbox, tm in ts_regions:
        if any(_overlap(tbox, sb) >= 0.22 for sb in seen_boxes):
            continue
        x1, y1, x2, y2 = tbox
        if x2 <= x1 or y2 <= y1:
            continue
        vtxt = read(tbox)
        if vtxt:
            add_cand(tbox, vtxt, 0.7, 0.7, False, 1.0, tm)

    return candidates
