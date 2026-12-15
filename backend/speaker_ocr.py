"""Optional offline VOCR6.2 Large name retry. No downloaded code is executed."""
import hashlib
import json
import re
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


def verify_split_correction(rgb, bounds, chars, original, suggestion, data_dir):
    """Require a specific segmentation error or close runner-up and fresh crop agreement."""
    if not suggestion or not original:
        return ""
    # split_nameplate removes edge markers before exposing the name.
    raw = "".join(c.get("char", "") for c in chars)
    if raw.strip("・◆◇ ") != original or len(raw) != len(chars):
        return ""
    start = raw.index(original)
    chars = chars[start:start + len(original)]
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
            if duplicate or ornament:
                target = suggestion
        elif (len(suggestion) == len(original) and original[:i] == suggestion[:i]
              and original[i+1:] == suggestion[i+1:]):
            choices = chars[i].get("top_k") or []
            if ((len(choices) >= 2 and choices[1][0] == suggestion[i]
                    and float(choices[0][1]) - float(choices[1][1]) < .20)
                    or conf[i] < .35):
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
