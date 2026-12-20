from __future__ import annotations

import re
from typing import Any, Callable, Optional

if __package__:
    from .ocr_dakuten import DAKUTEN_VARIANTS, DIACRITIC_CLASS
else:
    from ocr_dakuten import DAKUTEN_VARIANTS, DIACRITIC_CLASS


# ─── Track 2 (Novel #1 / E4): Top-K Logit Confusion Gating ─────────────────


def _distinct_detections(boxes):
    """Suppress near-identical regions before recognition, preserving reading order."""
    kept = []
    for box in boxes:
        x, y, right, bottom = box["bbox"]
        area = (right - x) * (bottom - y)
        if right <= x or bottom <= y:
            continue
        for previous in kept:
            lft, top, end, base = previous["bbox"]
            overlap_w = min(right, end) - max(x, lft)
            overlap_h = min(bottom, base) - max(y, top)
            if overlap_w <= 0 or overlap_h <= 0:
                continue
            intersection = overlap_w * overlap_h
            union = area + (end - lft) * (base - top) - intersection
            if intersection >= .9 * union:
                break
        else:
            kept.append(box)
    return kept


def run_meiki_with_topk(
    meiki_engine: Any,
    bgr_image: Any,
    det_threshold: float = 0.5,
    rec_threshold: float = 0.1,
    cand_threshold: float = 0.05,
    punct_conf_factor: float = 1.0,
    select_boxes_fn: Optional[Callable[[list[dict], int, int], list[dict]]] = None,
) -> list[dict[str, Any]]:
    """Run meikiocr preserving pre-NMS overlapping top-K character candidates per slot."""
    if not (
        hasattr(meiki_engine, "run_detection")
        and hasattr(meiki_engine, "_preprocess_for_recognition")
        and hasattr(meiki_engine, "_run_recognition_inference")
    ):
        return list(meiki_engine.run_ocr(bgr_image) or [])

    h_img, w_img = bgr_image.shape[:2]
    text_boxes = meiki_engine.run_detection(bgr_image, det_threshold) or []
    if not text_boxes:
        return []
    if select_boxes_fn is not None and len(text_boxes) > 1:
        filtered = select_boxes_fn(text_boxes, w_img, h_img)
        if filtered:
            text_boxes = filtered

    return _recognize_boxes(meiki_engine, bgr_image, _distinct_detections(text_boxes),
                            rec_threshold, cand_threshold, punct_conf_factor)


def _recognize_boxes(meiki_engine, bgr_image, text_boxes, rec_threshold=.1, cand_threshold=.05,
                     punct_conf_factor=1.0):
    import unicodedata
    import numpy as np

    results: list[dict[str, Any]] = [{"text": "", "chars": [], "is_vertical": False} for _ in range(len(text_boxes))]
    h_indices, v_indices = [], []
    for i, tb in enumerate(text_boxes):
        x1, y1, x2, y2 = tb["bbox"]
        if x2 > x1 and y2 > y1:
            (v_indices if (y2 - y1) > (x2 - x1) else h_indices).append(i)

    max_batch = int(getattr(meiki_engine, "max_batch_size", 8) or 8)
    for indices, is_vertical in ((h_indices, False), (v_indices, True)):
        if not indices:
            continue
        rec_batch, valid_indices, crop_metadata = meiki_engine._preprocess_for_recognition(
            bgr_image, text_boxes, indices, is_vertical
        )
        if rec_batch is None:
            continue

        all_l, all_b, all_s = [], [], []
        for i in range(0, len(rec_batch), max_batch):
            chunk = rec_batch[i:i + max_batch]
            lc, bc, sc = meiki_engine._run_recognition_inference(chunk, is_vertical)
            all_l.append(lc)
            all_b.append(bc)
            all_s.append(sc)
        labels_batch = np.concatenate(all_l, axis=0)
        boxes_batch = np.concatenate(all_b, axis=0)
        scores_batch = np.concatenate(all_s, axis=0)

        candidates_by_idx: dict[int, list[dict[str, Any]]] = {}
        for i, (labels, boxes, scores) in enumerate(zip(labels_batch, boxes_batch, scores_batch)):
            orig_idx = valid_indices[i]
            meta = crop_metadata[i]
            gx1, gy1, gx2, gy2 = meta["orig_bbox"]
            crop_w, crop_h = gx2 - gx1, gy2 - gy1
            candidates_by_idx.setdefault(orig_idx, [])

            for lbl, box, scr in zip(labels, boxes, scores):
                scr_f = float(scr)
                if scr_f < cand_threshold:
                    continue
                char = chr(int(lbl))
                rx1, ry1, rx2, ry2 = box
                if not is_vertical:
                    eff_w = meta["effective_w"]
                    if rx1 >= eff_w:
                        continue
                    rx1, rx2 = min(rx1, eff_w), min(rx2, eff_w)
                    cx1, cx2 = (rx1 / eff_w) * crop_w, (rx2 / eff_w) * crop_w
                    cy1, cy2 = (ry1 / 32.0) * crop_h, (ry2 / 32.0) * crop_h
                    gx1_c, gy1_c = gx1 + int(cx1), gy1 + int(cy1)
                    gx2_c, gy2_c = gx1 + int(cx2), gy1 + int(cy2)
                    interval = (gx1_c, gx2_c)
                else:
                    eff_h = meta["effective_h"]
                    if ry1 >= eff_h:
                        continue
                    ry1, ry2 = min(ry1, eff_h), min(ry2, eff_h)
                    cx1, cx2 = (rx1 / 32.0) * crop_w, (rx2 / 32.0) * crop_w
                    cy1, cy2 = (ry1 / eff_h) * crop_h, (ry2 / eff_h) * crop_h
                    gx1_c, gy1_c = gx1 + int(cx1), gy1 + int(cy1)
                    gx2_c, gy2_c = gx1 + int(cx2), gy1 + int(cy2)
                    if gy2_c <= gy1_c:
                        continue
                    interval = (gy1_c, gy2_c)

                candidates_by_idx[orig_idx].append({
                    "char": char,
                    "bbox": [gx1_c, gy1_c, gx2_c, gy2_c],
                    "conf": scr_f,
                    "interval": interval,
                })

        overlap_threshold = 0.4
        eps = 1e-6
        for orig_idx, candidates in candidates_by_idx.items():
            for cand in candidates:
                if cand["char"] != "\ufffd" and punct_conf_factor != 1.0 and unicodedata.category(cand["char"]).startswith("P"):
                    cand["conf"] *= punct_conf_factor

            # Keep real characters ahead of replacement glyphs during NMS without
            # dropping uncontested '\ufffd' below rec_threshold (needed to trigger manga-ocr fallback).
            candidates.sort(key=lambda c: (c["char"] != "\ufffd", c["conf"]), reverse=True)
            accepted = []
            for cand in candidates:
                if cand["conf"] < rec_threshold:
                    continue
                i1_c, i2_c = cand["interval"]
                len_c = i2_c - i1_c + eps
                is_overlap = False
                for acc in accepted:
                    i1_a, i2_a = acc["interval"]
                    if i1_c >= i2_a or i1_a >= i2_c:
                        continue
                    inter = max(0, min(i2_c, i2_a) - max(i1_c, i1_a))
                    if (inter / min(len_c, i2_a - i1_a + eps)) > overlap_threshold:
                        is_overlap = True
                        break
                if not is_overlap:
                    accepted.append(cand)

            for acc in accepted:
                i1_a, i2_a = acc["interval"]
                len_a = i2_a - i1_a + eps
                alt_map: dict[str, float] = {acc["char"]: acc["conf"]}
                for cand in candidates:
                    i1_c, i2_c = cand["interval"]
                    if i1_c >= i2_a or i1_a >= i2_c:
                        continue
                    inter = max(0, min(i2_c, i2_a) - max(i1_c, i1_a))
                    if (inter / min(len_a, i2_c - i1_c + eps)) > 0.35:
                        ch = cand["char"]
                        if cand["conf"] > alt_map.get(ch, 0.0):
                            alt_map[ch] = cand["conf"]
                acc["top_k"] = sorted(alt_map.items(), key=lambda kv: kv[1], reverse=True)[:3]

            accepted.sort(key=lambda c: c["interval"][0])
            result_chars = [
                {"char": c["char"], "bbox": c["bbox"], "conf": c["conf"], "top_k": c["top_k"]}
                for c in accepted
            ]
            text = "".join(c["char"] for c in result_chars)
            if hasattr(meiki_engine, "_fix_swapped_pairs"):
                text, result_chars = meiki_engine._fix_swapped_pairs(text, result_chars)
            results[orig_idx] = {
                "text": text, "chars": result_chars, "is_vertical": is_vertical,
                "detected_bbox": text_boxes[orig_idx]["bbox"],
            }

    return results


def _ambiguous_vowel_mark(chars, i):
    """Only reconsider a horizontal stroke between kana with visual support for ー."""
    return (0 < i < len(chars) - 1 and chars[i]["char"] in ("一", "―")
            and all(re.fullmatch("[ぁ-ゖァ-ヺ]", chars[j]["char"]) for j in (i-1, i+1))
            and dict(chars[i].get("top_k", [])).get("ー", 0) >= .2)


def recover_clipped_rows(engine, image, lines, allow_corrections=True):
    """Recheck squeezed or clipped horizontal rows without another detector pass."""
    height, width = image.shape[:2]
    requests, targets = [], []
    for i, line in enumerate(lines):
        box = line.get("detected_bbox")
        chars = line.get("chars", [])
        if not box or line.get("is_vertical") or len(chars) < 6:
            continue
        x, y, right, bottom = box
        h = bottom - y
        if h <= 0 or y < height / 2:
            continue
        # The horizontal model fits 30 square glyphs before shrinking the row.
        squeezed = right - x > 30 * h
        quote_gap = (line["text"].startswith(("「", "『"))
                     and chars[1]["bbox"][0] - chars[0]["bbox"][0] > h)
        large = h > height * .08 and right - chars[-1]["bbox"][2] < h * .1
        stroke = allow_corrections and any(_ambiguous_vowel_mark(chars, j) for j in range(len(chars)))
        if not (squeezed or quote_gap or large or stroke):
            continue
        confirm = allow_corrections and (squeezed or stroke)
        dx = round(h * .5) if squeezed or stroke else round(h * .25)
        left = max(0, x - (0 if large else dx))
        end = min(width, right + (h if large else dx))
        # Leave vertical space around thin strokes. Never treat identical
        # pixel crops as independent confirmation after rounding or clipping.
        padding = round(h * .15) if squeezed or stroke else 0
        pads = [padding]
        if confirm:
            pads.append(round(h * (.10 if stroke else .05)))
        start = len(requests)
        for dy in pads:
            crop = [left, max(0, y - dy), end, min(height, bottom + dy)]
            if len(requests) == start or crop != requests[start]["bbox"]:
                requests.append({"bbox": crop})
        targets.append((i, start, len(requests) == start + 2))
    if not requests:
        return lines
    retries = _recognize_boxes(engine, image, requests)
    out = list(lines)
    for i, j, confirm in targets:
        out[i] = _merge_row_evidence(lines[i], retries[j], retries[j+1] if confirm else None)
    return out


def _merge_row_evidence(line, retry, confirmation):
    """Keep original punctuation and coordinates except where new glyphs have evidence."""
    from difflib import SequenceMatcher

    def content(row):
        return [(i, c) for i, c in enumerate(row["chars"]) if c["char"].isalnum() or c["char"] == "―"]

    old, new = content(line), content(retry)
    before = "".join(c["char"] for _, c in old)
    after = "".join(c["char"] for _, c in new)
    if not before or before == after:
        return line
    check = content(confirmation) if confirmation else []
    confirmed = "".join(c["char"] for _, c in check) == after
    changes = [op for op in SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
               if op[0] != "equal"]
    if len(changes) > 2:
        return line
    chars = list(line["chars"])
    for kind, a, b, j, k in reversed(changes):
        if k != j + 1:
            return line
        candidate = new[j][1]
        if candidate["conf"] < .7 or not re.fullmatch("[ぁ-ゖァ-ヺ一-龯ー]", candidate["char"]):
            return line
        if kind == "insert":
            if candidate["char"] == "ー":
                return line
            idx = old[a][0] if a < len(old) else old[-1][0] + 1
            # A new character must occupy a real gap, including a clipped edge.
            x1, _, x2, _ = candidate["bbox"]
            center = (x1+x2)/2
            if idx and center <= chars[idx-1]["bbox"][2]:
                # An opening bracket can absorb part of its neighbor. Require
                # the second pass to resolve both before narrowing the bracket.
                if (idx != 1 or not retry["chars"] or chars[0]["char"] not in ("「", "『")
                        or retry["chars"][0]["char"] != chars[0]["char"]
                        or retry["chars"][0]["bbox"][2] >= center):
                    return line
                chars[0] = retry["chars"][0]
            if idx < len(chars) and center >= chars[idx]["bbox"][0]:
                return line
            chars.insert(idx, candidate)
        elif (kind == "replace" and b == a + 1 and confirmed and check[j][1]["conf"] >= .7
              and old[a][1]["conf"] < .9):
            idx = old[a][0]
            voiced = (after[j] in DAKUTEN_VARIANTS.get(before[a], ())
                      and DIACRITIC_CLASS[before[a]] == 0)
            if not voiced and not (after[j] == "ー" and _ambiguous_vowel_mark(line["chars"], idx)
                                   and candidate["conf"] > old[a][1]["conf"]):
                return line
            chars[idx] = candidate
        else:
            return line
    return dict(line, chars=chars, text="".join(c["char"] for c in chars))


def extract_uncertain_dakuten_positions(
    chars: list[dict[str, Any]],
    margin_threshold: float = 0.70,
    low_conf_threshold: float = 0.85,
) -> list[dict[str, Any]]:
    """Flag character positions where top-K logits or low confidence indicate dakuten ambiguity."""
    flagged = []
    for idx, ch_info in enumerate(chars):
        char = ch_info.get("char") or ch_info.get("text") or ""
        if len(char) != 1 or char not in DAKUTEN_VARIANTS:
            continue
        valid_alts = set(DAKUTEN_VARIANTS[char])
        top_k = ch_info.get("top_k") or ch_info.get("candidates")
        if top_k and len(top_k) >= 2:
            # Expect entries like (char, prob) or {"char": ..., "prob": ...}
            norm_top = []
            for entry in top_k[:3]:
                if isinstance(entry, dict):
                    norm_top.append((str(entry.get("char", "")), float(entry.get("prob", 0.0))))
                elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
                    norm_top.append((str(entry[0]), float(entry[1])))
            if len(norm_top) >= 2:
                p1 = norm_top[0][1]
                alt_probs = [(c, p) for c, p in norm_top[1:] if c in valid_alts]
                if alt_probs:
                    alt_char, p2 = max(alt_probs, key=lambda x: x[1])
                    if (p1 - p2) < margin_threshold:
                        flagged.append({
                            "index": idx,
                            "char": char,
                            "alternatives": [(alt_char, p2)],
                            "p1": p1,
                            "bbox": ch_info.get("bbox"),
                            "source": "top_k_margin",
                        })
                continue

        # Fallback when recognizer only exposes scalar top-1 conf
        conf = float(ch_info.get("conf", 1.0))
        if conf < low_conf_threshold:
            rem = max(1e-4, 1.0 - conf)
            alts = [(a, rem / len(valid_alts)) for a in DAKUTEN_VARIANTS[char]]
            flagged.append({
                "index": idx,
                "char": char,
                "alternatives": alts,
                "p1": conf,
                "bbox": ch_info.get("bbox"),
                "source": "low_conf",
            })
    return flagged
