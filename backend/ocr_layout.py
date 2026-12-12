"""Separate an isolated nameplate from dialogue before joining OCR boxes."""
import re


def filter_menu_groups(results, bounds, image_height):
    """Remove groups of small labels clearly outside a multi-line text block."""
    if len(results) < 5 or any(box.get("is_vertical") for box in results):
        return results
    boxes = [bounds(item) for item in results]
    if not all(boxes):
        return results
    # Anchor on a long lower-screen line and require another aligned line.
    lines = [box for box in boxes if box[1] >= image_height / 2
             and box[2] - box[0] >= 8 * (box[3] - box[1]) > 0]
    if len(lines) < 2:
        return results
    left, top, _, bottom = max(lines, key=lambda box: box[2] - box[0])
    h = bottom - top
    aligned = [box for box in lines if abs(box[0] - left) < 2 * h
               and abs(box[1] - top) < 5 * h and 0.8 * h <= box[3] - box[1] <= 1.2 * h]
    if len(aligned) < 2:
        return results
    right = max(box[2] for box in aligned)
    bottom = max(box[3] for box in aligned)
    side, footer = [], []
    for idx, (x, y, end, base) in enumerate(boxes):
        if base - y > 0.75 * h or end - x > 8 * h:
            continue
        if y > bottom + 1.5 * h and y >= image_height * 0.9:
            footer.append(idx)
        elif x > right + 3 * h:
            side.append(idx)
    omit = set()
    for group, axis in ((side, 0), (footer, 1)):
        if len(group) >= 3:
            positions = [boxes[i][axis] for i in group]
            if max(positions) - min(positions) <= h:
                omit.update(group)
    if not omit:
        return results
    kept = [box for i, box in enumerate(results) if i not in omit]
    # PR #9's cursor check, restricted to a final low-confidence glyph on
    # a dialogue screen with a detected group of controls.
    last = kept[-1]
    text, chars = last.get("text") or "", last.get("chars") or []
    if (len(chars) == len(text) >= 2 and text[-2] in "。！？!？」』"
            and text[-1] not in "。！？!?…」』）】" and float(chars[-1].get("conf", 1)) < 0.4):
        kept[-1] = {**last, "text": text[:-1], "chars": chars[:-1]}
    return kept


def split_nameplate(results, bounds, image_height):
    """Return the original label and body boxes, keeping uncertain lines intact."""
    if len(results) < 2 or any(box.get("is_vertical") for box in results[:2]):
        return "", results
    label, body = ((box.get("text") or "").strip() for box in results[:2])
    marked = label.startswith("【") and label.endswith("】")
    name = label[1:-1] if marked else label
    if len(body) < 7 or not re.fullmatch(r"[ぁ-ゖァ-ヺ一-龯々ー・]{1,8}", name):
        return "", results
    if not marked and (not re.search(r"[ァ-ヺ一-龯]", name)
                       or name.endswith(("は", "が", "の", "に", "と", "を", "で", "も"))):
        return "", results
    first, second = bounds(results[0]), bounds(results[1])
    if not first or not second:
        return "", results
    x, y, right, bottom = first
    bx, by, end, base = second
    h = base - by
    gap = by - bottom
    # Require horizontal boxes in the lower half of a full-screen capture.
    if (h <= 0 or y < image_height / 2 or not 0.45*h <= bottom-y <= 1.4*h
            or not 0.7*(bottom-y) <= right-x < (end-bx)/2 or end-bx < 4*h
            or not 0 < gap <= 1.8*h or not -3.2*h <= x-bx <= h):
        return "", results
    # A short first line alone could be part of a wrapped sentence.
    if (marked or body.startswith(("「", "『")) or bottom-y < 0.8*h
            or gap >= 0.9*h or (bx-x > 1.2*h and gap > 0.3*h)):
        return label, results[1:]
    return "", results
