"""Conservative fallback for horizontal nameplates. Never modifies dialogue rows."""
from pathlib import Path
import re
import unicodedata

from backend.speaker_ocr import MODEL, SPOTTER, load_session, read_name


def name_regions(rgb, model):
    """Decode only horizontal name regions from the pinned TextSpot8 INT8 head.

    Layout and units follow bee-san/vita-vn-ocr v0.5.1-onnx.2 (vocr_onnx.py).
    OpenCV handles 4-connected text components. No external Python is loaded.
    """
    import cv2
    import numpy as np

    height, width = rgb.shape[:2]
    if max(height, width) > 2048 or min(height, width) < 8:
        return []
    session, _ = load_session(model)
    r, g, b = rgb.astype(np.uint16).transpose(2, 0, 1)
    grey = (77*r + 150*g + 29*b) >> 8
    scale = 2 if width > 480 else 1
    if scale == 2:
        padded = np.pad(grey, ((0, height % 2), (0, width % 2)), mode="edge")
        pixels = padded.reshape(padded.shape[0]//2, 2, -1, 2)
        grey = (pixels.sum(axis=(1, 3), dtype=np.uint16) + 2) // 4
    raw = session.run(["head"], {"grey": grey.astype(np.uint8)[None, None]})[0][0]
    # Two groups of four 2x2 subcells, each with four channels. Grid stride is 4.
    _, h, w = raw.shape
    maps = raw.reshape(2, 2, 2, 4, h, w).transpose(0, 3, 4, 1, 5, 2).reshape(8, h*2, w*2)
    maps = maps[:, :(grey.shape[0]+3)//4, :(grey.shape[1]+3)//4]
    count, ids, stats, _ = cv2.connectedComponentsWithStats((maps[0] > 0).astype(np.uint8), connectivity=4)
    regions = []
    for index in range(1, count):
        left, top, cols, rows, size = map(int, stats[index])
        if size < 2:
            continue
        ys, xs = np.where(ids[top:top+rows, left:left+cols] == index)
        ys += top
        xs += left
        cells = maps[:, ys, xs].astype(np.int64)
        if cells[0].sum() < size or cells[1].sum() > 0:
            continue
        # Dialogue has a zero baseline. Compare name against choice, UI and scene.
        scores = cells[4:].sum(axis=1)
        margin = int(scores[0]) - max(0, int(max(scores[1:])))
        if margin <= 0:
            continue
        centers = 8*ys + 3
        y = int((centers-cells[2]).sum()) * scale // (2*size)
        end = -(-int((centers+cells[3]).sum()) * scale // (2*size))
        if end-y < 4*scale:
            continue
        pad = max(2, (18*(end-y)+50)//100)
        box = (max(0, left*4*scale-pad), max(0, y-pad),
               min(width, (left+cols)*4*scale+pad), min(height, end+pad))
        if box[2] > box[0] and box[3] > box[1]:
            regions.append((box, margin // size))
    return sorted(regions, key=lambda pair: pair[1], reverse=True)[:8]


_PARTICLES = ("は", "が", "の", "に", "と", "を", "で", "も", "や", "へ")
_STATUS_RE = re.compile(r"^\d+/\d+$|^Lv\.?\d+$|^\d+$", re.IGNORECASE)
_BACKLOG_HEADERS = {"BACKLOG", "HISTORY", "LOG"}
_VN_CONTROL_EXACT = {
    "load", "save", "q.load", "q.save", "skip", "auto", "menu", "config", "voice",
    "back", "log", "backlog", "history", "repeat", "title", "exit", "hide",
    "data", "map", "next", "close", "open", "help", "about", "system", "return",
    "continue", "start", "options", "status", "quick", "quickload", "quicksave",
    "window", "choice", "hold", "lock",
    "credits", "previous", "option", "save.", "load.", "q.save.", "q.load.",
    "rq.save", "rq.load", "lsave", "lload", "oskip", "o.skip", "o.save", "o.load",
    "ahold", "hhold", "hoice", "hidew", "ddskip", "ffont", "config.",
    "自動", "履歴", "速読", "早送り", "自動再生", "バックログ", "スキップ", "オートモード",
    "セーブ", "ロード", "コンフィグ", "システム", "表示", "つぎ", "もど", "タイトル",
}


def _is_vn_control(text):
    """True for VN quickbar labels, including garbled single-glyph prefixes."""
    t = text.strip().lower()
    t = re.sub(r"[\s.·・]+$", "", t)
    if t in _VN_CONTROL_EXACT:
        return True
    # Strip decoration and one or two garbled prefix glyphs, then re-check.
    bare = re.sub(r"^[^a-zぁ-ゖァ-ヺ一-龯]*", "", t)
    bare = re.sub(r"[\W_&!。・\s]+$", "", bare)
    if bare in _VN_CONTROL_EXACT:
        return True
    if any(word in t for word in ("セーブ", "ロード", "コンフィグ", "バックログ", "オート", "スキップ", "履歴", "システム")):
        return True
    if not bare.isascii():
        return False
    letters = re.sub(r"[^a-z]", "", bare)
    if not letters or len(letters) > 16:
        return False
    # Quickbar stems survive with one missing or extra glyph from OCR noise.
    for stem in ("load", "save", "skip", "auto", "config", "menu", "back", "log",
                 "exit", "hide", "next", "data", "map", "help", "open", "close"):
        if letters == stem:
            return True
        if len(letters) == len(stem) + 1 and letters[0] in stem:
            if sum(a != b for a, b in zip(letters[1:], stem)) <= 1:
                return True
    return False


def _label(text, *, allow_particle=True):
    text = text.strip()
    marked = re.fullmatch(r"[【\[〔〈<]([^】〕\]〉>]+)[】〕\]〉>][^\w]*[0-9*]*", text)
    if not marked:
        paren = re.fullmatch(r"[(\（]([^()\（\）]{1,12})[)\）]", text)
        if paren:
            marked = paren
    name = (marked[1] if marked else text).strip("・◆◇ 】〕]")
    if not marked:
        if name.startswith("[") and "]" not in name:
            name = name[1:].strip()
        if name.endswith("]") and "[" not in name:
            name = name[:-1].strip()
        if name.endswith(")") and "(" not in name:
            name = name[:-1].strip()
        if name.endswith("》") and "《" not in name:
            name = name[:-1].strip()
    if _is_vn_control(name):
        return ""
    if not allow_particle and not marked and name.endswith(_PARTICLES):
        return ""
    if not marked and re.fullmatch(r"[ぁ-ゖー・]+", name) and (len(name) > 4 or "を" in name):
        return ""
    return name if re.fullmatch(
        r"[ぁ-ゖァ-ヺ一-龯々ー・][ぁ-ゖァ-ヺ一-龯々ー・0-9A-Za-z&＆?？]{0,11}|[A-Z][a-z]{1,15}",
        name,
    ) else ""


def _related_reading(first, retry):
    """Limit moderate-confidence changes to voicing or a single 1/I in a code."""
    def unvoiced(text):
        return unicodedata.normalize("NFD", text).replace("\u3099", "").replace("\u309a", "")

    if unvoiced(first) == unvoiced(retry):
        return True
    if len(first) != len(retry) or not re.search("[A-Za-z]", first):
        return False
    changes = [(a, b) for a, b in zip(first, retry) if a != b]
    return changes == [("1", "I")] or changes == [("I", "1")]


def _is_dialogue_text(text):
    text = text.strip()
    if len(text) < 4:
        return False
    if text.startswith(("「", "『")) and len(text) >= 5 and re.search(r"[.…・0oO|ー―]{3,}", text):
        return True
    if not re.search(r"[ぁ-ゖァ-ヺ一-龯]", text):
        return False
    if _STATUS_RE.search(text):
        return False
    kana = len(re.findall(r"[ぁ-ゖァ-ヺ]", text))
    core = text.rstrip(")） ")
    return (
        kana >= 4
        or (len(text) >= 4 and kana >= 2 and text.endswith(("。", "！", "？", "」", "』")))
        or (len(text) >= 6 and (
            text.startswith(("「", "『"))
            or text.endswith(("。", "！", "？", "!", "?", "…", "」", "』"))
            or (core != text and core.endswith(("。", "！", "？", "!", "?", "…", "」", "』")))
        ))
    )


def _is_backlog_screen(rows):
    texts = [t.strip() for _, t, _ in rows if t.strip()]
    if not texts:
        return True
    if texts[0].upper() in _BACKLOG_HEADERS:
        return True
    # Multi-entry backlog screen (3+ separate quoted/bracketed dialogue turns)
    return sum(1 for t in texts if t.startswith(("「", "『", "【")) and len(t) >= 4) >= 3 and len(texts) >= 6


def _has_dialogue_sentence(rows):
    for _, text, _ in rows:
        s = text.strip()
        if not _is_dialogue_text(s):
            continue
        if (
            len(s) >= 12
            or s.startswith(("「", "『", "("))
            or s.endswith(("」", "』", ")", "。", "！", "？", "!", "?", "…"))
            or "」" in s
            or "』" in s
        ):
            return True
    return False


def _is_resource_grid(rows):
    return len(rows) >= 8 and sum(bool(re.search(r"\d+/\d+", text)) for _, text, _ in rows) >= 2


def _looks_like_menu_or_status(rows):
    texts = [t.strip() for _, t, _ in rows if t.strip()]
    if not texts:
        return True
    if _is_backlog_screen(rows):
        return True
    has_quoted = any(t.startswith(("「", "『")) or t.endswith(("」", "』")) for t in texts)
    status_hits = sum(
        1 for t in texts
        if _STATUS_RE.search(t) or (t.isascii() and len(t) <= 16 and not _is_vn_control(t))
    )
    if status_hits >= 2 and not has_quoted:
        return True
    if any(_is_dialogue_text(t) and (len(t) >= 12 or t.startswith(("「", "『")) or t.endswith(("」", "』"))) for t in texts):
        return False
    short_menu = sum(
        1 for t in texts
        if len(t) <= 12 and not _is_vn_control(t)
        and not t.endswith(("。", "！", "？", "…", "」", "』"))
    )
    return short_menu >= 3


def _overlap(a, b):
    area = max(0, min(a[2], b[2])-max(a[0], b[0])) * max(0, min(a[3], b[3])-max(a[1], b[1]))
    return area / max(1, (a[2]-a[0])*(a[3]-a[1]) + (b[2]-b[0])*(b[3]-b[1]) - area)


def _inline_or_beside_candidate(rows, box_out=None):
    if _looks_like_menu_or_status(rows):
        return ""
    texts = [t.strip() for _, t, _ in rows if t.strip()]
    has_quoted = any(t.startswith(("「", "『")) or t.endswith(("」", "』")) for t in texts)
    found = []
    boxes = {}
    # 1. Same-height label to the left of a wider Japanese dialogue row.
    for (x, y, right, bottom), text, _ in rows:
        height = bottom - y
        name = _label(text, allow_particle=has_quoted)
        if not name or height <= 0 or right - x > 14 * height:
            continue
        beside = [
            d_text for (l, t, r, b), d_text, _ in rows
            if (l, t, r, b) != (x, y, right, bottom)
            and 0 <= l - right <= 4.5 * height
            and min(b, bottom) - max(t, y) >= 0.35 * height
            and 0.45 * height <= b - t <= 2.0 * height
            and r - l >= max(3 * (b - t), right - x)
            and _is_dialogue_text(d_text)
            and (has_quoted or d_text.startswith(("「", "『")) or len(rows) <= 4)
        ]
        if beside:
            found.append(name)
            boxes.setdefault(name, [int(x), int(y), int(right), int(bottom)])
    # 2. Single-line bracketed or pre-quote prefixes.
    for (x, y, right, bottom), text, _ in rows:
        s = text.strip()
        m_br = re.fullmatch(r"(?:【([^】〕]{1,12})[】〕]|[\[\「]([^\]」]{1,12})\][:：]?|[〈<]([^〉>]{1,12})[〉>][:：]?)\s*(.+)", s)
        if m_br:
            inner = m_br[1] or m_br[2] or m_br[3]
            name = _label(inner)
            body = m_br[4].strip()
            if name and len(body) >= 4 and re.search(r"[ぁ-ゖァ-ヺ一-龯]", body):
                found.append(name)
                px2 = min(right, x + int((right - x) * (len(inner) + 2) / max(1, len(s))))
                boxes.setdefault(name, [int(x), int(y), int(px2), int(bottom)])
                continue
        m_q = re.fullmatch(r"([ぁ-ゖァ-ヺ一-龯々ー・]{1,8})([「『].+)", s)
        if m_q:
            name = _label(m_q[1], allow_particle=False)
            body = m_q[2].strip()
            if (name and re.search(r"[ァ-ヺ一-龯]", name)
                    and not name.endswith(("た", "だ", "て", "る", "い", "う", "く", "す", "つ", "ぬ", "む", "ぶ", "ぐ"))
                    and len(body) >= 4 and re.search(r"[ぁ-ゖ]", body)
                    and not re.search(r"[」』][ぁ-ゖァ-ヺ一-龯、。]{2,}", body)):
                found.append(name)
                px2 = min(right, x + int((right - x) * len(m_q[1]) / max(1, len(s))))
                boxes.setdefault(name, [int(x), int(y), int(px2), int(bottom)])
    unique = list(dict.fromkeys(found))
    if len(unique) == 1:
        if box_out is not None and unique[0] in boxes:
            box_out.append(boxes[unique[0]])
        return unique[0]
    return ""


def rank_names(proposals, rows, read, box_out=None):
    """Compare a few well-positioned proposals. Scores are ranks, not probabilities."""
    if _looks_like_menu_or_status(rows):
        return ""
    ranked = {}
    boxes = {}
    for box, margin in proposals:
        x, y, right, bottom = box
        height = bottom-y
        if right-x < .65*height or right-x > 14*height:
            continue
        # Require independent evidence of a wider dialogue row below or beside.
        below = [text for (l, t, r, b), text, _ in rows
                 if -.2*height <= t-bottom <= 4*height and .32*height <= b-t <= 2*height
                 and r-l >= max(3*(b-t), right-x) and l-4*height <= x <= r
                 and _is_dialogue_text(text)]
        beside = [text for (l, t, r, b), text, _ in rows
                  if 0 <= l-right <= 4.5*height and min(b, bottom)-max(t, y) >= .35*height
                  and .45*height <= b-t <= 2*height and r-l >= max(3*(b-t), right-x)
                  and _is_dialogue_text(text)]
        nearby = below or beside
        if not nearby:
            continue
        iou, text, conf = max(((_overlap(box, rect), text, conf)
                              for rect, text, conf in rows), default=(0, "", 0))
        matched = iou >= .22
        quoted = any(t.startswith(("「", "『")) or t.endswith(("」", "』")) for t in nearby)
        label = _label(text, allow_particle=quoted or margin >= 40) if matched else ""
        if not label and (y == 0 or margin < 20 or not quoted):
            continue
        # Re-read unmatched regions, low-confidence labels, or possible missing dakuten on kana.
        needs_dakuten_check = bool(label and conf < .85 and re.search(r"[ぁ-ゖァ-ヺ]", label))
        second = _label(read(box), allow_particle=quoted or margin >= 40) if not label or conf < .60 or needs_dakuten_check else ""
        if label and second and second != label and conf >= .60 and not _related_reading(label, second):
            # A dangling angle mark may be a voice icon merged with the name.
            if text.rstrip().endswith("》") and "《" not in text:
                continue
            second = ""
        name = second or label
        if not name or (not matched and name.isascii()):
            continue
        score = min(margin, 60)/60 + float(quoted)
        if matched:
            score += 2*iou + conf
        elif len(name) >= 2 and not name.isascii():
            score += 0.6
        if label and second == label:
            score += 1
        if score >= 1.8:
            if score >= ranked.get(name, 0):
                ranked[name] = score
                boxes[name] = [int(x), int(y), int(right), int(bottom)]
    best = sorted(ranked, key=ranked.get, reverse=True)
    if not best or (len(best) > 1 and ranked[best[0]] - ranked[best[1]] < .5):
        return ""
    if box_out is not None and best[0] in boxes:
        box_out.append(boxes[best[0]])
    return best[0]


def _verify_mixed_script(name, box, original, bounds, rgb, path):
    """Resolve a doubtful Latin glyph between Japanese characters in a proposed label."""
    if not re.fullmatch(r"[ぁ-ゖァ-ヺ一-龯々ー・]{3,12}", name):
        return name
    for row in original:
        chars = row.get("chars") or ()
        if (len(chars) != len(name) or row.get("is_vertical")
                or not (rect := bounds(row)) or _overlap(rect, box) < .5):
            continue
        for i, ch in enumerate(chars[1:-1], 1):
            choices = ch.get("top_k") or ()
            if (float(ch.get("conf", 1)) >= .40 or not re.fullmatch("[A-Za-z]", ch.get("char", ""))
                    or chars[i-1].get("char") != name[i-1] or chars[i+1].get("char") != name[i+1]):
                continue
            kanji = [v for v, _ in choices if re.fullmatch("[一-龯]", v)]
            if name[i] not in kanji[1:]:
                continue
            # The line reader selected a lower-ranked kanji. Prefer Meiki's first
            # kanji only when natural and binarized versions of the padded line agree.
            target = name[:i] + kanji[0] + name[i+1:]
            x, y, r, b = box
            pad = max(1, round(.04 * (b - y)))
            crop = rgb[max(0, y-pad):b+pad, max(0, x-pad):r+pad]
            try:
                import cv2
                if read_name(crop, path) != target:
                    return name
                gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
                _, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
                return target if read_name(cv2.cvtColor(mask, cv2.COLOR_GRAY2RGB), path) == target else name
            except Exception:
                return name
    return name


def suggest_name(rgb, original, bounds, data_dir, *, hybrid=False, yolox=False,
                 cached_speaker_roi=None, confirmed_names=None, box_out=None, dets_out=None,
                 proposals=None):
    """Use original pre-filter text for comparison, including Latin-script names."""
    folder = Path(data_dir, "models", "vocr6")
    try:
        rows = [(rect, row.get("text") or "", min(float(c.get("conf", 1)) for c in row["chars"]))
                for row in original if row.get("chars") and not row.get("is_vertical")
                and (rect := bounds(row))]
        if not rows:
            return "", "empty"
        # Party and inventory screens often have a quoted message over several
        # health/resource counters. The quotation alone cannot establish a name.
        if _is_resource_grid(rows):
            return "", "abstained"
        readings = {}

        def read(box):
            key = tuple(box)
            if key not in readings:
                x, y, r, b = box
                readings[key] = read_name(rgb[y:b, x:r], folder / MODEL)
            return readings[key]

        # Both ranking paths reject menu/status screens. Skip TextSpot8 ONNX call,
        # and only allow conditional YOLOX when MeikiOCR shows a real non-backlog dialogue sentence.
        if _looks_like_menu_or_status(rows):
            if yolox and not _is_backlog_screen(rows) and _has_dialogue_sentence(rows):
                from backend.speaker_yolox import detect_speaker
                return detect_speaker(rgb, original, bounds, data_dir, read_fn=read,
                                      cached_speaker_roi=cached_speaker_roi,
                                      confirmed_names=confirmed_names, box_out=box_out,
                                      dets_out=dets_out, proposals=proposals)
            return "", "abstained"
        regions = name_regions(rgb, folder / SPOTTER)

        boxes = box_out if box_out is not None else []
        name = rank_names(regions, rows, read, box_out=boxes)
        if name and yolox and boxes:
            name = _verify_mixed_script(name, boxes[-1], original, bounds, rgb, folder / MODEL)
        if not name:
            name = _inline_or_beside_candidate(rows, box_out=box_out)
        if not name and hybrid:
            # Reuse the exact same detector pass and crop reads. This is
            # suggestion-only and cannot remove a row or replace a split.
            from backend.speaker_classifier import classify
            try:
                name = classify(rgb, original, regions, bounds, read, box_out=box_out)
            except (OSError, ValueError, KeyError, TypeError):
                return "", "classifier_unavailable"
            if name:
                if confirmed_names:
                    from backend.speaker_yolox import _match_confirmed_name
                    name = _match_confirmed_name(name, confirmed_names, meiki_agrees=False, m_conf=0.0)
                return name, "hybrid_suggested"
        if not name and yolox:
            from backend.speaker_yolox import detect_speaker
            return detect_speaker(rgb, original, bounds, data_dir, read_fn=read,
                                  cached_speaker_roi=cached_speaker_roi,
                                  confirmed_names=confirmed_names, box_out=box_out,
                                  dets_out=dets_out, proposals=proposals)
        if name and confirmed_names:
            from backend.speaker_yolox import _match_confirmed_name
            m_conf = max((c for rect, t, c in rows if t.strip() == name or (box_out and _overlap(box_out[0], rect) >= 0.3)), default=0.0)
            name = _match_confirmed_name(name, confirmed_names, meiki_agrees=False, m_conf=m_conf)
        return name, "suggested" if name else "abstained"
    except FileNotFoundError:
        rows = [(rect, row.get("text") or "", min(float(c.get("conf", 1)) for c in row["chars"]))
                for row in original if row.get("chars") and not row.get("is_vertical")
                and (rect := bounds(row))]
        name = _inline_or_beside_candidate(rows, box_out=box_out) if rows else ""
        if not name and yolox and rows:
            from backend.speaker_yolox import detect_speaker
            return detect_speaker(rgb, original, bounds, data_dir,
                                  cached_speaker_roi=cached_speaker_roi,
                                  confirmed_names=confirmed_names, box_out=box_out,
                                  dets_out=dets_out, proposals=proposals)
        return name, "suggested" if name else "missing"
    except Exception:
        return "", "unavailable"
