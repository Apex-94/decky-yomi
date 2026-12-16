"""Use the existing Speaker Lite detections to cross-check horizontal OCR labels."""
import re
import unicodedata

from backend.speaker_candidates import (
    _is_backlog_screen, _is_dialogue_text, _is_resource_grid, _label, _overlap, _VN_CONTROLS,
)
from backend.speaker_ocr import matching_read
from backend.speaker_workflow import _box_containment


def _key(text):
    return unicodedata.normalize("NFKC", text).strip(" 【】〔〕[]・◆◇")


def _linked(box, other):
    """Allow a tab above the line or immediately to its left."""
    x, y, r, b = box
    left, top, right, bottom = other
    h = max(1, b - y)
    return ((0 <= top - b <= 4 * h and left - 5 * h <= x <= right + h)
            or (0 <= left - r <= 5 * h and min(b, bottom) - max(y, top) >= .3 * h))


def _anonymous(rows, speakers, dialogue, read):
    """Preserve literal question marks as display-only evidence of an unnamed voice."""
    quoted = [b for b, text, _ in rows if text.startswith(("「", "『"))]
    for box, text, _ in rows:
        value = _key(text)
        inline = re.fullmatch(r"(\?{2,4})[「『].+[」』]", value)
        if inline and any(_overlap(box, b) >= .5 for b in dialogue):
            return inline[1]
        if re.fullmatch(r"\?{1,4}", value):
            if any(_linked(b, d) for b in speakers if _overlap(box, b) >= .4 for d in dialogue + quoted):
                return value
        elif (re.search(r"\?{2,4}", value) and any(_linked(box, q) for q in quoted)
              and not re.search("[ぁ-ゖァ-ヺ一-龯]", value)):
            marker = _key(read(box, 0, .2))
            if re.fullmatch(r"\?{2,4}", marker) and marker in value:
                return marker
    return ""


def _inline(row, bounds, speakers, dialogue, read):
    """Keep the body intact, even when a bracket or a voice icon is misread."""
    box, text, chars = row
    if len(text) != len(chars):
        return ""
    in_dialogue = any(_overlap(box, d) >= .4 for d in dialogue)
    lost = re.fullmatch(r"「([ぁ-ゖァ-ヺ一-龯]{1,5})「.+", text)
    if lost and in_dialogue:
        prefix = bounds({"chars": chars[:lost.end(1)]})
        label = _key(read(prefix, .1, .2)) if prefix else ""
        if len(label) == lost.end(1) and label[1:] == lost[1]:
            return _label(label)
        return ""
    match = re.fullmatch(r"([【〔〈\[(]?)([ぁ-ゖァ-ヺ一-龯々ー・]{1,10})([】〕〉\])0-9]?)(.+)", text)
    if not match:
        return ""
    mark, name, tail, body = match.groups()
    if not _label(name):
        return ""
    prefix = bounds({"chars": chars[:match.end(3)]})
    anchor = next((b for b in speakers if prefix and _overlap(prefix, b) >= .5), None)
    if anchor and tail in ("】", "〕", "〉", "]", ")") and (mark or len(body) >= 4):
        return name
    if not body.startswith(("「", "『", "(", "（")) or not re.search("[ぁ-ゖァ-ヺ一-龯]", body):
        return ""
    if anchor:
        if tail.isdigit() and _key(read(anchor, 0, .2)) != name:
            return ""
        return name
    if (not in_dialogue or not body.startswith(("「", "『")) or tail.isdigit()
            or re.search("[」』][ぁ-ゖァ-ヺ一-龯、。]", body)):
        return ""
    if mark in ("【", "〔", "〈", "[") or (mark == "(" and tail):
        return name
    # Without a separate tab, only accept short hiragana prefixes before direct speech.
    if (not tail and re.fullmatch("[ぁ-ゖ]{2,4}", name) and _label(name, allow_particle=False)
            and not name.endswith(("て", "た", "る", "だ", "く", "う"))
            and re.fullmatch(r"「[^「」]{3,}」?", body)):
        return name
    return ""


def _contradicted(name, box, rows, dialogue, supported):
    """Veto menus, competing turns and fragments of an OCR sentence."""
    texts = [text for _, text, _ in rows]
    inside = any(_box_containment(box, d) >= .6 for d in dialogue)
    if inside and any(_box_containment(box, b) >= .6 and t.endswith(("」", "』", "。"))
                      and not re.search(r"[「『【〔〈\[(]", t) for b, t, _ in rows):
        return True
    if not supported:
        if len(rows) >= 8 and sum(bool(re.search(r"[0-9]{2,}", t)) for t in texts) >= 3:
            return True
        if inside and any(_overlap(box, b) > .6 and sum(c.get("conf", 1) < .5 for c in chars) >= 2
                          for b, _, chars in rows):
            return True
        if dialogue and box[3] - box[1] > 1.6 * max(d[3] - d[1] for d in dialogue):
            return True
    if any(re.search("[「」『』]", t) for t in texts):
        return False
    # Two title cards side by side, or an extra caption between lines of narration.
    if texts.count(name) > 1 and any(b[0] > box[2] and b[1] < box[3] for b, _, _ in rows):
        return True
    if not supported and any(d[3] < box[1] for d in dialogue) and any(d[1] >= box[3] for d in dialogue):
        return True
    if (any(d[3] < box[1] for d in dialogue)
            and all(d[0] > box[2] and d[1] < box[3] for d in dialogue)):
        return True
    # A pair of aligned verb phrases is likely a choice menu.
    return bool(len(rows) == 2 and re.fullmatch("[ぁ-ゖ]+[うくぐすつぬぶむる]", name)
                and all(t.endswith(tuple("うくぐすつぬぶむる")) for t in texts)
                and abs(rows[0][0][0] - rows[1][0][0]) < box[3] - box[1])


def _nearby_quote(box, read):
    """Check a small area for short utterances that both layout passes can miss."""
    x, y, r, b = box
    h = b - y
    below = (x, b, r + 5 * h, b + round(1.5 * h))
    beside = (r, y, r + 9 * h, b)
    return any(re.fullmatch("[「『].{2,}[」』]", read(region, .12)) for region in (below, beside))


def _latin_label(name, chars, box, read):
    if not re.fullmatch(r"[A-Z]{1,16}|[0-9]{1,2}人", name):
        return ""
    if name in (_key(read(box, 0)), _key(read(box, .3))):
        return name
    if not re.fullmatch("[A-Z]{3,16}", name) or len(chars) != len(name):
        return ""
    for pads in ((.2, .3), ((.12, .6), (.2, 1.15))):
        label = _key(read(box, *pads))
        if (len(label) == len(name) and label.isascii() and label.isalpha()
                and all(a == b or b in dict(c.get("top_k") or ()) for a, b, c in zip(name, label, chars))):
            return label
    return ""


def _recover(box, rows, dialogue, read):
    """Use an isolated detector box when the first OCR pass declined to split."""
    x, y, r, b = box
    h = b - y
    overlap, raw, chars = max(((_overlap(rect, box), t, c) for rect, t, c in rows), key=lambda a: a[0])
    quotes = [rect for rect, t, _ in rows if t.startswith(("「", "『"))]
    linked = any(_linked(box, d) for d in quotes + dialogue)
    if overlap < .3:
        if linked:
            label = _key(read(box, 0, .2))
            if re.fullmatch(r"\?{2,4}", label):
                return label
            # A voice control can merge with a lone glyph. Confirm the glyph
            # both at the edge of the strip and in two wider views.
            if quotes and 2 * h <= r - x <= 4 * h:
                last = (r - h, y, r, b)
                glyph = read(last, 0, .15)
                if re.fullmatch("[一-龯]", glyph) and read(box, .3, (.1, .5)) == glyph:
                    return glyph
        elif not dialogue and not quotes and _nearby_quote(box, read):
            return _label(read(box, (.12, .25), (.1, .5)))
        return ""
    name = _key(raw)
    if raw.startswith(("「", "『")) or name.lower() in _VN_CONTROLS:
        return ""
    footer = any(0 <= y - q[3] <= 7 * h and any(_overlap(q, d) >= .4 for d in dialogue)
                 for q in quotes)
    low = min(float(c.get("conf", 1)) for c in chars)
    if not linked and not footer:
        if (re.fullmatch("[A-Z]{10,16}", name) and low >= .5 and dialogue
                and all(d[3] < y for d in dialogue) and any(_is_dialogue_text(t) for _, t, _ in rows)):
            return name
        if dialogue:
            return ""
        if (re.fullmatch(r"[\(【][ぁ-ゖァ-ヺ一-龯]{1,8}」", raw)
                and any(_linked(box, rect) and t.startswith("(") and t.endswith(")") for rect, t, _ in rows)
                and read(box, 0, .2) == "【" + raw[1:]):
            return _label(raw[1:-1])
        if not _nearby_quote(box, read):
            return ""
    first = _key(read(box, 0))
    if name.isascii() and low < .4 and re.fullmatch("[一-龯]", first) and quotes and read(box, .2, .3) == first:
        return first
    if name.lower().startswith("voice") and first and name.endswith(first):
        name = first
    if _label(name) and name == first:
        return name
    return _latin_label(name, chars, box, read)


def _detached_header(rows, dialogue, dets, read):
    """Check a separate header when the dialogue panel is offset from its tab."""
    box, raw, chars = rows[0]
    if not re.fullmatch("[、一-龯][一-龯]{1,2}", raw) or len(chars) != len(raw):
        return ""
    x, y, r, b = box
    h = b - y
    if len(rows) == 1 and not dialogue:
        # A short quoted pause sometimes gets classified as a button.
        for kind, score, d in dets:
            if (kind == 1 and score >= .3 and 0 <= d[1] - b <= 3 * h and abs(x - d[0]) <= 5 * h
                    and re.fullmatch("[「『][.…・]{2,}[」』]", read(d, .12))
                    and _label(raw) and read(box, 0, .2) == raw):
                return raw
        return ""
    lines = [rect for rect, text, _ in rows
             if rect[1] > b and _is_dialogue_text(text) and any(_overlap(rect, d) >= .6 for d in dialogue)]
    if not lines or lines[0][1] - b > 3 * h:
        return ""
    if raw.startswith("、") and chars[0].get("conf", 1) < .4 and len(raw) == 3:
        if 0 < x - lines[0][2] <= 10 * h:
            label = read(box, 0, .12, .2)
            if re.fullmatch("[一-龯]{3}", label) and label[1:] == raw[1:]:
                return label
    if (len(lines) >= 3 and r < lines[0][0] <= r + 8 * h
            and all(abs(rect[0] - lines[0][0]) <= h and rect[2] - rect[0] > 8 * h for rect in lines[:3])
            and all(c.get("conf", 1) >= .85 for c in chars) and _label(raw)
            and read(box, .12, .2) == raw):
        return raw
    return ""


def _check_reading(name, box, rows, anchors, read):
    """Reconcile the proposed region with its original OCR row and a separate detector box."""
    anchor = next((a for a in anchors if _box_containment(box, a) >= .5
                   or _box_containment(a, box) >= .7), None)
    if anchor:
        width, height = anchor[2] - anchor[0], anchor[3] - anchor[1]
        if width > box[2] - box[0] + .6 * height:
            longer = read(anchor, (.12, .25), (.1, .5))
            if longer.startswith(name) and len(longer) > len(name) and _label(longer):
                return longer, anchor
        if re.fullmatch("[一-龯]", name) and not any(_overlap(box, b) >= .3 for b, _, _ in rows):
            if box[3] - box[1] > 1.6 * height:
                longer = read(anchor, (.12, .6), (.2, 1.15))
                if longer.startswith(name) and len(longer) == 2 and _label(longer):
                    return longer, anchor
            else:
                new = read(anchor, .08, .18)
                if new != name and re.fullmatch("[一-龯]", new) and read(box, (.12, .25), (.1, .5)) == new:
                    return new, anchor
    for rect, raw, chars in rows:
        if _box_containment(box, rect) < .35 and _box_containment(rect, box) < .6:
            continue
        full = _key(raw)
        if (len(name) >= 6 and full.startswith(name) and raw.endswith(("】", "〕", "]"))
                and re.fullmatch("[ぁ-ゖァ-ヺ一-龯々ー・]{13,32}", full)
                and _key(read(rect, .12, .25)) == full):
            return full, rect
        if len(name) <= 2 and raw.startswith(("[", "【", "「")):
            fresh = read(box, .12, .2)
            candidate = _key(fresh)
            if (fresh.startswith(("[", "【")) and fresh.endswith(("]", "】"))
                    and len(candidate) == len(name) + 1 and candidate.endswith(name) and _label(candidate)):
                return candidate, box
        # Some game skins draw a flourish beside the tab. Only remove
        # non-text symbols if the two OCR passes agree on the remaining name.
        ornament = re.fullmatch(r"([^ぁ-ゖァ-ヺ一-龯].{0,2}[*♪☆◆])([ぁ-ゖァ-ヺ一-龯ー]{2,})", raw)
        if anchor and ornament and name.endswith(ornament[2]) and len(chars) == len(raw):
            cut = ornament.end(1)
            if max(c.get("conf", 1) for c in chars[:cut]) < .45:
                tail = (chars[cut]["bbox"][0], *rect[1:])
                if read(tail, 0, .2) == ornament[2]:
                    return ornament[2], tail
        if (len(name) >= 3 and raw[1:] == name[1:] and len(chars) == len(name)
                and (raw[0].isdigit() or chars[0].get("conf", 1) < .4)):
            # A musical note or voice button may attach to the first glyph.
            if raw[0].isdigit() or read(rect, .12).startswith(("♪", "♫", "♬")):
                tail = (chars[1]["bbox"][0], *rect[1:])
                if _label(name[1:]) and _key(read(tail, .08, .2)) == name[1:]:
                    return name[1:], tail
        if (name.isascii() and full.lower() == name[:-1].lower() and anchor
                and _label(name[:-1]) and read(anchor, .12, .2) == name[:-1]):
            return name[:-1], anchor
        if full == name and len(name) == len(chars) and len(name) >= 2:
            opts = {i: dict(c["top_k"]) for i, c in enumerate(chars)
                    if float(c.get("conf", 1)) < .8 and len(c.get("top_k") or ()) > 1}
            if opts:
                new = _key(read(rect, .12, .2))
                if len(new) == len(name) and _label(new):
                    changes = [i for i, v in enumerate(new) if v != name[i]]
                    if len(changes) == 1:
                        i = changes[0]
                        if opts.get(i, {}).get(new[i], 0) >= .15 and (not anchor or read(anchor, .12) == new):
                            return new, box
    return name, box


def review_label(rgb, original, bounds, dets, data_dir, name, status, boxes):
    """Recheck suggestions before the workflow can promote them to a split.

    A label without a dedicated box is display-only. It cannot remove a row
    from dialogue or teach the session a speaker region.
    """
    previous = name, status, boxes
    blank = "", "abstained", []
    rows = [(rect, row["text"].strip(), row["chars"]) for row in original
            if row.get("chars") and row.get("text") and not row.get("is_vertical")
            and (rect := bounds(row))]
    if not rows or _is_backlog_screen(rows) or _is_resource_grid(rows):
        return previous
    if sum(bool(re.match("^[^「『]{1,8}[「『]", t)) for _, t, _ in rows) >= 2:
        return blank
    ui = [b for k, s, b in dets if k == 2 and s >= .45]
    dialogue = [b for k, s, b in dets if k == 1 and s >= .55]
    anchors = [(s, b) for k, s, b in dets if k == 0 and s >= .3
               and not any(_overlap(b, u) >= .3 for u in ui)]
    speakers = [b for s, b in anchors if s >= .65]

    def read(box, *pads):
        return matching_read(rgb, box, data_dir, *pads)

    marker = _anonymous(rows, speakers, dialogue, read)
    if marker:
        return marker, "anonymous", []

    if name and boxes:
        box = boxes[0]
        # The same tab can score as both UI and speaker. A second positive
        # detection can corroborate an existing read, even below recovery threshold.
        supported = any(k == 0 and s >= .3 and (_overlap(b, box) >= .35 or _box_containment(b, box) >= .65)
                        for k, s, b in dets)
        if _contradicted(name, box, rows, dialogue, supported):
            return blank
        if not supported and any(_box_containment(box, u) >= .5 for u in ui):
            name, status, boxes = blank
        else:
            label, rect = _check_reading(name, box, rows, speakers, read)
            if label != name or supported or not speakers:
                return label, status, [rect]

    if not name:
        inline = {value for row in rows if (value := _inline(row, bounds, speakers, dialogue, read))}
        if len(inline) == 1:
            return inline.pop(), "inline_suggested", []
        for b, text, _ in rows:
            if text.startswith(("【", "〈", "〔")) and text.endswith(("】", "〉", "〕")):
                label = _label(text)
                if label and any(_linked(b, d) and d[1] >= b[3] for d in dialogue):
                    return label, "yolox_suggested", [b]
        if not anchors and (label := _detached_header(rows, dialogue, dets, read)):
            return label, "yolox_suggested", []
        if not speakers and len(anchors) == 1:
            score, box = anchors[0]
            below = any(d[3] < box[1] and d[0] < box[0] < d[2] for d in dialogue)
            if below or (score >= .55 and not dialogue):
                value = _recover(box, rows, dialogue, read)
                if value and (not below or _key(read(box, .2)) == value):
                    return value, "yolox_suggested", []
    if len(speakers) == 1:
        box = speakers[0]
        label = _recover(box, rows, dialogue, read)
        if re.fullmatch(r"\?{2,4}", label):
            return label, "anonymous", []
        if label:
            return label, "yolox_suggested", [box]
    return name, status, boxes
