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


def filter_dialogue_extras(lines, bounds, height):
    """Discard isolated decorations and parallel translations in a lower dialogue block."""
    if len(lines) < 2 or any(line.get("is_vertical") for line in lines):
        return lines
    boxes = [bounds(line) for line in lines]
    if not all(boxes) or min(b[1] for b in boxes) < height / 2:
        return lines
    omit = set()
    for i, (x, y, right, bottom) in enumerate(boxes):
        text = lines[i]["text"]
        h = bottom - y
        if h <= 0:
            continue
        # A long all-Han row aligned beneath completed kana-rich subtitles.
        # Keep short compounds, headings and unpaired Chinese/Japanese text.
        if (i and len(re.findall("[一-龯]", text)) >= 14 and not re.search("[ぁ-ゖァ-ヺ]", text)
                and re.search("[,，。！？…]", text)
                and re.search("[。！？!?」』]$", lines[i-1]["text"])
                and 0 <= y - boxes[i-1][3] < h
                and abs(x - boxes[i-1][0]) < h
                and len(re.findall("[ぁ-ゖァ-ヺ]", "".join(row["text"] for row in lines[max(0, i-2):i]))) >= 8):
            omit.add(i)
            continue
        chars = lines[i].get("chars", [])
        if not chars or len(text) > 8 or sum(c.get("conf", 1) for c in chars) >= .7 * len(chars):
            continue
        # A faint logo beside two aligned rows, or a small control beneath
        # oversized captions. Require both rows to be spatially distinct.
        anchors = [b for j, b in enumerate(boxes) if i != j and len(lines[j]["text"]) >= 6]
        if len(anchors) < 2:
            continue
        a, b = anchors[-2:]
        size = a[3] - a[1]
        if not (0 < size and .8 * size <= b[3] - b[1] <= 1.2 * size and 0 < b[1]-a[3] < size):
            continue
        if (abs(a[0]-b[0]) < size and right + size < min(a[0], b[0])
                and y < b[3] and bottom > a[1] and h > 1.25 * size):
            omit.add(i)
        elif (size > .08 * height and h < .65 * size and y > .85 * height
              and y > b[3] + .5 * size and right-x < (b[2]-b[0]) / 3):
            omit.add(i)
    return [line for i, line in enumerate(lines) if i not in omit]


def split_nameplate(results, bounds, image_height, *, cropped=False):
    """Preserve possible speaker text separately so it can be restored."""
    if len(results) < 2 or any(box.get("is_vertical") for box in results[:2]):
        return "", results
    first, second = map(bounds, results[:2])
    if not first or not second:
        return "", results
    x, y, right, bottom = first
    bx, by, end, base = second
    h = base - by
    gap = by - bottom
    if (h <= 0 or (not cropped and y < image_height / 2) or not 0.45*h <= bottom-y <= 1.4*h
            or not 0 < gap <= 1.8*h):
        return "", results
    label, body = ((box.get("text") or "").strip() for box in results[:2])

    # A same-row name followed by an opening quote, with the next line
    # indented to the spoken text. Slice the character evidence with the text.
    inline = re.match(r"[ァ-ヺ一-龯々ー・]{1,8}(?=[「『])", label)
    chars = results[0].get("chars", [])
    if inline and len(chars) == len(label) and len(label) > inline.end() + 1:
        pos = inline.end()
        if (bx - x > h and abs(chars[pos+1]["bbox"][0] - bx) < h * .6
                and body.endswith(("」", "』"))):
            line = dict(results[0], text=label[pos:], chars=chars[pos:])
            return label[:pos], [line, *results[1:]]

    # Diamonds framing a tab often read as middle dots. Keep internal dots.
    label = label.strip("・◆◇ ")
    marked = label.startswith(("【", "[", "("))
    if label.startswith("[") and label.endswith("]"):
        name = label[1:-1].strip()
    elif label.startswith("(") and label.endswith(")"):
        name = label[1:-1].strip()
    else:
        name = label[1:].rstrip("】〕]") if marked else label
    if not re.fullmatch(r"[ぁ-ゖァ-ヺ一-龯々ー・][ぁ-ゖァ-ヺ一-龯々ー・0-9A-Za-z&＆?？]{0,11}|[A-Z][A-Za-z0-9]{1,15}[?？]?", name):
        return "", results
    opens = body.startswith(("「", "『"))
    closes = body.endswith(("」", "』"))
    quoted_ellipsis = opens and bool(re.search(r"[.…・0oO|ー―]{3,}", body))
    if not marked and (
            (not re.search(r"[ぁ-ゖァ-ヺ一-龯A-Z]", name)
             and not (quoted_ellipsis and 2 <= len(name) <= 6))
            or name.endswith(("は", "が", "の", "に", "と", "を", "で", "も"))):
        return "", results
    min_body_w = 2.5 * h if quoted_ellipsis else 3 * h
    if right-x < .7*(bottom-y) or end-bx < min_body_w:
        return "", results
    aligned = -4.0*h <= x-bx <= h
    # Centered name tabs and short quoted replies often violate width ratios.
    if (opens or closes) and (aligned or bx <= (x+right)/2 <= end or (opens and bx <= x <= end + 2*h and gap >= .4*h)):
        if len(body) >= 4 and (opens or gap >= .5*h) and (right-x < end-bx or quoted_ellipsis):
            return label, results[1:]
    # A tab offset to the left of a wrapped paragraph, or above an
    # ellipsis-led line. Require matching indentation in the next two rows.
    third = bounds(results[2]) if len(results) >= 3 and not results[2].get("is_vertical") else None
    if (third and abs(third[0]-bx) < h and 0 < third[1]-base < h
            and right-x < end-bx and -8*h <= x-bx <= h
            and (gap >= h or (gap >= .45*h and body.startswith(("…", "・"))))):
        return label, results[1:]
    # Quotation marks sometimes disappear in small type. Require a compact
    # name, a clear gap and a much wider, indented line of kana-rich speech.
    if (0 <= bx-x <= 1.5*h and gap >= .65*h and right-x < (end-bx)/3
            and re.fullmatch("[一-龯々ァ-ヺー]{1,4}", name)
            and len(re.findall("[ぁ-ゖ]", body)) >= 6):
        return label, results[1:]
    if (aligned and len(body) >= 7 and right-x < (end-bx)/2 and end-bx >= 4*h
            and (marked or bottom-y < .8*h or gap >= .9*h or (bx-x > 1.2*h and gap > .3*h))):
        return label, results[1:]
    return "", results


def vertical_split(item, top, bottom):
    """Split tall columns in the widest central gap to avoid squashing glyphs."""
    chars = item.get("chars", [])
    if not item.get("is_vertical") or len(chars) < 16:
        return None
    gaps = []
    center = (top + bottom) / 2
    for left, right in zip(chars, chars[1:]):
        end, start = left["bbox"][3], right["bbox"][1]
        cut = (end + start) // 2
        if start > end and abs(cut - center) <= (bottom - top) * 0.1:
            gaps.append((start - end, -abs(cut - center), cut))
    return max(gaps)[2] if gaps else None


def recover_next_reply(lines, bounds, image, recognize):
    """Probe one more row after wrapped, quoted dialogue near the top of a page."""
    if len(lines) < 2 or any(line.get("is_vertical") for line in lines):
        return lines
    if not lines[-1]["text"].endswith(("」", "』")):
        return lines
    prev, last = map(bounds, lines[-2:])
    if not prev or not last:
        return lines
    x, y, right, base = prev
    height = base - y
    top = last[3]
    if not (height > 0 and right - x >= image.shape[1] * 0.6
            and top < image.shape[0] / 2 and abs(last[0] - x) < height
            and base < last[1] < base + height):
        return lines
    for line in recognize(image[top:top + 2 * height]):
        text = line.get("text", "")
        if (line.get("is_vertical") or not text.startswith(("「", "『"))
                or not re.search("[ぁ-ゖァ-ヺ一-龯]", text)):
            continue
        box = bounds(line)
        if not box or abs(box[0] - x) >= height or not 0.6 * height < box[3] - box[1] < 1.4 * height:
            continue
        chars = line["chars"]
        if sum(c["conf"] for c in chars) < 0.65 * len(chars):
            continue
        for char in chars:
            x1, y1, x2, y2 = char["bbox"]
            char["bbox"] = [x1, y1 + top, x2, y2 + top]
        if line.get("detected_bbox"):
            x1, y1, x2, y2 = line["detected_bbox"]
            line["detected_bbox"] = [x1, y1 + top, x2, y2 + top]
        return [*lines, line]
    return lines
