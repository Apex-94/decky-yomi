"""Optional offline VOCR6.2 Large name retry. No downloaded code is executed."""
import hashlib
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

MODEL = "VOCR6.2_L_fast.onnx"
SHA256 = "3084fb3bd1332832c872009d869d267d5acd1bd69d26c80f742aa2f31a80c938"


SPOTTER = "textspot8_int8.onnx"
ASSETS = {
    MODEL: (2525242, SHA256),
    SPOTTER: (95060, "b4c062bf5c7767efa7cfad3114e67d921826c65f943eb78e3d254f314bc5f0ad"),
}


@lru_cache(maxsize=2)
def _load(path, mtime, size):
    import onnxruntime as ort
    expected, digest = ASSETS[path.name]
    if size != expected:
        raise ValueError("Invalid VOCR6 size")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Invalid VOCR6 digest")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    session = ort.InferenceSession(data, options, providers=["CPUExecutionProvider"])
    metadata = session.get_modelmeta().custom_metadata_map
    return session, json.loads(metadata["vocr.vocab"]) if path.name == MODEL else metadata


def load_session(path):
    stat = path.stat()
    return _load(path, stat.st_mtime_ns, stat.st_size)


def read_name(crop, path):
    """Decode the pinned horizontal line model, using its CTC blank at index 0."""
    import cv2
    import numpy as np
    h, w = crop.shape[:2]
    if h <= 0 or w <= 0:
        return ""
    session, vocab = load_session(path)
    r, g, b = crop.astype(np.uint16).transpose(2, 0, 1)
    gray = ((77*r + 150*g + 29*b) >> 8).astype(np.uint8)
    border = np.concatenate([gray[0], gray[-1], gray[:, 0], gray[:, -1]])
    bg = int(np.median(border))
    low, high = np.percentile(gray, [2, 98])
    delta = max(16, int(high-low)//4)
    if np.count_nonzero(gray < bg-delta) > 8*np.count_nonzero(gray > bg+delta):
        gray = 255 - gray
    width = min(1024, max(8, round(32*w/h)))
    line = cv2.resize(gray, (width, 32), interpolation=cv2.INTER_LINEAR)
    inputs = {"grey": np.pad(line, ((0, 0), (0, -width % 8)), mode="edge")[None, None]}
    if any(i.name == "head_sections" for i in session.get_inputs()):
        inputs["head_sections"] = np.array(True)
    best = session.run(["best"], inputs)[0].ravel()
    return "".join(vocab[int(v)] for i, v in enumerate(best) if v and (not i or v != best[i-1]))


def matching_read(rgb, box, data_dir, *pads):
    """Return a VOCR6 reading only if every requested crop is distinct and agrees.

    Scalar padding expands each edge by a fraction of line height. A (vertical,
    horizontal) pair adds extra room for a clipped first or last character.
    """
    x, y, r, b = map(int, box)
    height, width = rgb.shape[:2]
    path = Path(data_dir, "models", "vocr6", MODEL)
    seen = set()
    label = ""
    for pad in pads:
        vertical, horizontal = pad if isinstance(pad, tuple) else (pad, pad)
        px, py = round((b - y) * horizontal), round((b - y) * vertical)
        rect = max(0, x - px), max(0, y - py), min(width, r + px), min(height, b + py)
        left, top, right, bottom = rect
        if rect in seen or left >= right or top >= bottom:
            return ""
        seen.add(rect)
        try:
            current = read_name(rgb[top:bottom, left:right], path).strip()
        except Exception:
            # The optional reader can fail to load or run on this device.
            return ""
        if not current or (label and label != current):
            return ""
        label = current
    return label


def needs_retry(chars, use_margin=False):
    if use_margin:
        margins = []
        for ch in chars:
            choices = ch.get("top_k") or []
            if len(choices) >= 2:
                margins.append(float(choices[0][1]) - float(choices[1][1]))
        if margins:
            return min(margins) < .20
    return any(float(ch.get("conf", 1)) < .60 for ch in chars)


def retry_name(rgb, bounds, chars, original, data_dir, *, use_margin=False):
    """Return a suggestion only. Never change the original label or the body."""
    if not needs_retry(chars, use_margin):
        return "", "confident"
    x, y, r, b = map(int, bounds)
    pad = round((b-y)*.12)
    crop = rgb[max(0, y-pad):b+pad, max(0, x-pad):r+pad]
    try:
        text = read_name(crop, Path(data_dir, "models", "vocr6", MODEL))
    except FileNotFoundError:
        return "", "missing"
    except Exception:
        return "", "unavailable"
    name = text.strip(" 【】〔〕◆◇・")
    original = original.strip(" 【】〔〕◆◇・")
    if name == original:
        return "", "agreed"
    if not re.fullmatch(r"[ぁ-ゖァ-ヺ一-龯々ー・]{1,10}", name):
        return "", "rejected"
    # A weak character elsewhere can trigger a retry that clips a strong
    # suffix. Only compare positions when the evidence aligns with the label.
    if (original.startswith(name) and "".join(c.get("char", "") for c in chars) == original
            and any(float(c.get("conf", 1)) >= .60 for c in chars[len(name):])):
        return "", "rejected"
    return name, "suggested"


def retry_line(rgb, bounds, chars, original, data_dir, *, use_margin=False):
    """Retry a low-confidence horizontal dialogue line with VOCR6 Large."""
    if not original or not needs_retry(chars, use_margin):
        return "", "confident"
    x, y, r, b = map(int, bounds)
    pad = max(2, round((b - y) * 0.12))
    crop = rgb[max(0, y - pad):min(rgb.shape[0], b + pad), max(0, x - pad):min(rgb.shape[1], r + pad)]
    if crop.shape[0] <= 0 or crop.shape[1] <= 0:
        return "", "unavailable"
    try:
        text = read_name(crop, Path(data_dir, "models", "vocr6", MODEL))
    except FileNotFoundError:
        return "", "missing"
    except Exception:
        return "", "unavailable"
    cleaned = text.strip()
    if not cleaned or len(cleaned) > 200 or cleaned == original.strip():
        return "", "agreed" if cleaned == original.strip() else "rejected"
    if not re.search(r"[ぁ-ゖァ-ヺ一-龯々ーA-Za-z0-9]", cleaned):
        return "", "rejected"
    return cleaned, "retried"


def clear_caches():
    """Release cached ONNX sessions to free RAM or reload updated weights."""
    _load.cache_clear()


def verify_split_correction(rgb, bounds, chars, original, suggestion, data_dir, *, dets=()):
    """Verify an isolated nameplate without changing any dialogue row."""
    raw = "".join(c.get("char", "") for c in chars)
    if not original or raw.strip("・◆◇ ") != original or len(raw) != len(chars):
        return ""
    if raw == original:
        if dets and (label := _check_split_box(rgb, bounds, chars, original, data_dir, dets)):
            return label
        if len(original) >= 3 and (label := _strip_button_pair(rgb, bounds, chars, data_dir)):
            return label
    if suggestion:
        start = raw.index(original)
        target = _verify_suggestion(rgb, bounds, chars[start:start + len(original)],
                                    original, suggestion, data_dir, start)
        if target:
            return target
    # A confident first pass can still misread an ornament or rotated glyph.
    # Only use character positions when they cover the complete crop.
    if raw != original:
        return ""
    return (_refine_kana_split(rgb, bounds, chars, original, data_dir)
            or _recover_colored_label(rgb, bounds, chars, original, data_dir))


def _check_split_box(rgb, bounds, chars, name, data_dir, dets):
    """Check segmentation against a single overlapping Speaker Lite detection."""
    from backend.speaker_candidates import _overlap

    anchors = [b for k, score, b in dets if k == 0 and score >= .8 and _overlap(b, bounds) >= .5]
    if len(anchors) != 1:
        return ""
    box = anchors[0]
    x, y, r, b = bounds
    low = min(float(c.get("conf", 1)) for c in chars)
    if len(name) == 1 or (len(name) == 2 and r - x < 1.4 * (b - y)):
        # A single complex character can be segmented into its two radicals.
        if low < .75 and re.fullmatch("[一-龯]{1,2}", name):
            label = matching_read(rgb, bounds, data_dir, .2, .3)
            if (label != name and re.fullmatch("[一-龯]", label)
                    and matching_read(rgb, box, data_dir, .12, .2) == label):
                return label
    elif (re.fullmatch("[ァ-ヺー]{3,}", name) and float(chars[0].get("conf", 1)) < .75
          and all(c.get("conf", 1) >= .8 for c in chars[1:])):
        # A microphone pictogram can look like a kana. A genuine first
        # character should still be present in the tight detector box.
        if matching_read(rgb, box, data_dir, 0, .04) == name[1:]:
            tail = (chars[1]["bbox"][0], y, r, b)
            if matching_read(rgb, tail, data_dir, .08, .2) == name[1:]:
                return name[1:]
    elif box[3] - box[1] > 1.4 * (b - y) and low < .4:
        # The first OCR line may contain only the bottom half of the ink.
        label = matching_read(rgb, box, data_dir, 0, .12, .25)
        if label != name and re.fullmatch("[ぁ-ゖァ-ヺ一-龯々ー・]{2,10}", label):
            return label
    elif re.search("[A-Za-z]", name) and re.search("[ぁ-ゖァ-ヺ一-龯]", name):
        # Latin suffixes are outside the Japanese-only retry grammar.
        if "&&" in name:
            label = matching_read(rgb, box, data_dir, .12, .2)
            if (re.fullmatch(r"[ぁ-ゖァ-ヺ一-龯々ー・]+[A-Z](?:&[A-Z]){2,}", label)
                    and re.sub("&[A-Z]&", "&&", label, count=1) == name):
                return label
        elif "1" in name:
            label = matching_read(rgb, bounds, data_dir, 0, .04, .12)
            if (label != name and label.replace("I", "1") == name and len(label) == len(chars)
                    and all(a == v or v in dict(c.get("top_k") or ()) for a, v, c in zip(name, label, chars))):
                return label
    return ""


def _strip_button_pair(rgb, bounds, chars, data_dir):
    """Two adjacent outlined square buttons are sometimes decoded as kanji."""
    import cv2
    import numpy as np

    x, y, r, b = bounds
    h = b - y
    if h < 14 or r - x < h * 3 or not 0 <= x < r <= rgb.shape[1] or not 0 <= y < b <= rgb.shape[0]:
        return ""
    # Locate a pair of smaller, aligned square borders before the actual text.
    mask = (np.min(rgb[y:b, x:min(r, x + 3 * h)], axis=2) > 160).astype(np.uint8)
    icons = []
    for left, top, w, height, area in cv2.connectedComponentsWithStats(mask)[2][1:].tolist():
        if not (.5 * h <= w <= .85 * h and abs(w - height) <= 2 and area < .6 * w * height):
            continue
        patch = mask[top:top + height, left:left + w]
        if min(patch[0].mean(), patch[-1].mean(), patch[:, 0].mean(), patch[:, -1].mean()) >= .8:
            icons.append((left, top, w))
    if len(icons) != 2:
        return ""
    (left, top, w), (later, ty, size) = sorted(icons)
    if left > .35 * h or abs(top - ty) > .15 * h or abs(w - size) > 2 or not w < later - left < 2 * w:
        return ""
    suffix = [c for c in chars if c.get("bbox") and c["bbox"][0] >= x + later + size]
    if not 2 <= len(suffix) < len(chars):
        return ""
    tail = suffix[0]["bbox"][0], y, r, b
    label = matching_read(rgb, tail, data_dir, .12, .2)
    if (len(label) == len(suffix) and re.fullmatch("[ぁ-ゖァ-ヺ一-龯々ー・]+", label)
            and all(c["char"] == v or v in dict(c.get("top_k") or ()) for c, v in zip(suffix, label))):
        return label
    return ""


def _recover_colored_label(rgb, bounds, chars, original, data_dir):
    """Check whether a nameplate rule in a blank gap was read as a horizontal stroke."""
    marks = [i for i in range(1, len(original) - 1) if original[i] in "一ー"]
    if len(marks) != 1 or not re.fullmatch(r"[ぁ-ゖァ-ヺ一-龯々ー・]{3,12}", original):
        return ""
    import numpy as np

    i = marks[0]
    x, y, r, b = bounds
    if b - y < 12 or not (0 <= x < r <= rgb.shape[1] and 0 <= y < b <= rgb.shape[0]):
        return ""
    crop = rgb[y:b, x:r]
    colors = []
    for j in (i - 1, i, i + 1):
        if not chars[j].get("bbox"):
            return ""
        left, _, end, _ = chars[j]["bbox"]
        if not x <= left < end <= r or end - left < .5 * (b - y):
            return ""
        patch = crop[:, left-x:end-x]
        # Saturated ink must be common to both flanks and absent in the gap.
        mask = np.ptp(patch, axis=2) >= 128
        if j == i:
            if mask.mean() > .005:
                return ""
        else:
            if mask.mean() < .10:
                return ""
            colors.append(np.median(patch[mask], axis=0))
    if np.max(np.abs(colors[0] - colors[1])) > 32:
        return ""
    # Verify both with the ink isolated and in a wider unmodified crop.
    # A real 一 or ー in another color can survive the second read.
    color = np.mean(colors, axis=0)
    contrast = (255 - np.max(np.abs(crop - color), axis=2)).astype(np.uint8)
    pad = round(.20 * (b - y))
    padded = rgb[max(0, y-pad):b+pad, max(0, x-pad):r+pad]
    target = original[:i] + original[i+1:]
    model = Path(data_dir, "models", "vocr6", MODEL)
    try:
        if (read_name(np.repeat(contrast[:, :, None], 3, axis=2), model) == target
                and read_name(padded, model) == target):
            return target
    except Exception:
        return ""
    return ""


def _verify_suggestion(rgb, bounds, chars, original, suggestion, data_dir, start):
    """Require a specific segmentation error or close runner-up and fresh crop agreement."""
    conf = [float(c.get("conf", 1)) for c in chars]
    x, y, r, b = bounds
    target = ""
    if len(original) == 1:
        if len(suggestion) == 1 and conf[0] < .60:
            choices = chars[0].get("top_k") or []
            if (len(choices) >= 2 and choices[1][0] == suggestion[0]
                    and float(choices[0][1]) - float(choices[1][1]) < .20):
                target = suggestion
        pads = (.20, .30)
    elif (len(original) >= 5 and max(conf[0], conf[-1]) < .50 and min(conf[1:-1]) >= .60
            and original[1:-1] in suggestion and len(suggestion) < len(original)):
        # Matching ornaments at the ends of a nameplate can decode as letters.
        # Confirm the interior independently before dropping both ends.
        target = original[1:-1]
        x, r = chars[1]["bbox"][0], chars[-2]["bbox"][2]
        pads = (0., .08)
    elif len(suggestion) == len(original):
        # A long-vowel bar at the start of an all-kanji reading can
        # be the same stroke as the original numeral.
        bar = original.startswith("一") and re.fullmatch("ー[一-龯]+", suggestion)
        if bar:
            suggestion = "一" + suggestion[1:]
        changed = [i for i, c in enumerate(original) if c != suggestion[i]]
        if len(changed) != 1:
            return ""
        i = changed[0]
        support = dict(chars[i].get("top_k") or ()).get(suggestion[i], 0)
        # Two readers must agree on all other positions. Allow an uncertain
        # kanji or a close alternate, even if it was the third choice.
        close = support and conf[i] < .8 and conf[i] - float(support) < .2
        kana = re.fullmatch("[ァ-ヺ]{2}", original[i] + suggestion[i])
        if not (conf[i] < .50 or close or (conf[i] < .6 and kana)):
            return ""
        target = suggestion
        pads = (.25 if bar else .08 if conf[i] >= .50 else .20, .30)
    else:
        i = conf.index(min(conf))
        if conf[i] >= .50 or min(conf[:i] + conf[i+1:]) < .60:
            return ""
        if original[:i] + original[i+1:] == suggestion:
            # A duplicate overlaps both neighbors. A stray ornament tends
            # to be narrow or paired with an explicit marker on the other side.
            left, _, right, _ = chars[i]["bbox"]
            duplicate = (0 < i < len(chars)-1 and left < chars[i-1]["bbox"][2]
                         and right > chars[i+1]["bbox"][0])
            ornament = (i == len(chars)-1 and conf[i] < .35 and
                        (start > 0 or right-left < .8 * (b-y)))
            separator = 0 < i < len(chars)-1 and original[i] == "・" and conf[i] < .2
            if duplicate or ornament or separator:
                target = suggestion
        pads = (.20, .30)
    min_len = 1 if len(original) == 1 else 2
    if not target or not re.fullmatch(rf"[ぁ-ゖァ-ヺ一-龯々ー・]{{{min_len},10}}", target):
        return ""
    path = Path(data_dir, "models", "vocr6", MODEL)
    # Count distinct crops only. The first retry already used a 12% border.
    def rect(ratio):
        p = round((b-y) * ratio)
        return max(0, x-p), max(0, y-p), min(rgb.shape[1], r+p), min(rgb.shape[0], b+p)

    boxes = [rect(k) for k in pads]
    if boxes[0] == boxes[1] or (x == bounds[0] and rect(.12) in boxes):
        return ""
    try:
        for left, top, right, bottom in boxes:
            if read_name(rgb[top:bottom, left:right], path).strip(" 【】〔〕◆◇・") != target:
                return ""
    except Exception:
        return ""
    return target


def stroke_angle(crop):
    """Estimate tilt by pooling horizontal and vertical stroke edges modulo 90°."""
    import cv2
    import numpy as np

    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1)
    magnitude, direction = cv2.cartToPolar(gx, gy)
    weight = magnitude ** 2
    # Four times the angle puts perpendicular edges in the same direction.
    # The magnitude of the mean is small when the strokes disagree.
    moment = np.sum(weight * np.exp(4j * direction)) / max(1., weight.sum())
    return float(np.rad2deg(np.angle(moment)) / 4), float(abs(moment))


def deskew(crop, angle):
    """Rotate the label into the reader's horizontal frame."""
    import cv2

    h, w = crop.shape[:2]
    transform = cv2.getRotationMatrix2D((w // 2, h // 2), angle, 1)
    return cv2.warpAffine(crop, transform, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


_FULL_SIZE_KANA = str.maketrans("ァィゥェォッャュョヮヵヶ", "アイウエオツヤユヨワカケ")


def _base_kana(kana):
    return unicodedata.normalize("NFD", kana)[0].translate(_FULL_SIZE_KANA)


def _refine_kana_split(rgb, bounds, chars, original, data_dir):
    """Check ambiguous kana on an already separated label, using at most two reads."""
    if not re.fullmatch(r"[ァ-ヺー・]{2,12}", original):
        return ""
    # Only allow substitutions already supported by this frame's recognition head.
    alternatives = {
        i: {v for v, p in c.get("top_k") or () if float(p) >= .10
            and v != original[i] and re.fullmatch("[ァ-ヺ]", v)}
        for i, c in enumerate(chars) if float(c.get("conf", 1)) < .80 and re.fullmatch("[ァ-ヺ]", original[i])
    }
    weak = [
        i for i, opts in alternatives.items()
        if opts and (float(chars[i]["conf"]) < .70
                     or any(v in opts and float(p) >= .4 for v, p in chars[i]["top_k"]))
    ]
    if not weak:
        return ""
    path = Path(data_dir, "models", "vocr6", MODEL)

    def crop(box, ratio):
        x, y, r, b = box
        p = round((b-y) * ratio)
        return rgb[max(0, y-p):b+p, max(0, x-p):r+p]

    try:
        # Decorative fonts can rotate one glyph independently from the line.
        for i in weak:
            box = chars[i].get("bbox")
            if not box or box[3] - box[1] < 16:
                continue
            tight = crop(box, .10)
            angle, strength = stroke_angle(tight)
            if not (12 <= abs(angle) <= 32 and strength >= .30):
                continue
            wide = crop(box, .20)
            if tight.shape == wide.shape:
                return ""
            glyph = read_name(deskew(tight, angle), path)
            if glyph in alternatives[i] and read_name(deskew(wide, angle), path) == glyph:
                return original[:i] + glyph + original[i+1:]
            return ""

        # A tight line crop preserves small kana and voicing marks that disappear
        # on downsampling. Allow no other changes, even when both reads agree.
        if not any(_base_kana(v) == _base_kana(original[i]) for i in weak for v in alternatives[i]):
            return ""
        tight, wide = crop(bounds, .04), crop(bounds, .08)
        if tight.shape == wide.shape:
            return ""
        label = read_name(tight, path)
        if len(label) != len(original) or label == original:
            return ""
        changed = [i for i, v in enumerate(label) if v != original[i]]
        if (len(changed) > 2 or not any(i in weak for i in changed)
                or any(label[i] not in alternatives.get(i, ()) or _base_kana(label[i]) != _base_kana(original[i])
                       for i in changed)):
            return ""
        return label if read_name(wide, path) == label else ""
    except Exception:
        return ""


def install_reader(data_dir, asset=MODEL):
    """Only called by the explicit settings action. Verify before atomic replacement."""
    import tempfile
    import urllib.request
    from backend.local_ai import build_ssl_context

    size, digest = ASSETS[asset]
    path = Path(data_dir, "models", "vocr6", asset)
    if path.is_file() and path.stat().st_size == size and hashlib.sha256(path.read_bytes()).hexdigest() == digest:
        return
    url = "https://github.com/bee-san/vita-vn-ocr/releases/download/v0.5.1-onnx.2/" + asset
    with urllib.request.urlopen(url, timeout=60, context=build_ssl_context()) as response:
        data = response.read(size + 1)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("VOCR6 download failed verification")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        pending = Path(out.name)
        try:
            out.write(data)
            out.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)
