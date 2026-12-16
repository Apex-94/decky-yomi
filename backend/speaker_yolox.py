"""Optional conditional YOLOX-Nano 960x256 FP32 speaker detector and adaptive VOCR6 consensus."""
from collections import Counter
import hashlib
from functools import lru_cache
from pathlib import Path
import re
import tempfile
import unicodedata
import urllib.request

import numpy as np

from backend.speaker_candidates import (
    _is_backlog_screen, _is_dialogue_text, _label, _looks_like_menu_or_status, _overlap,
)
from backend.speaker_classifier import norm
from backend.speaker_ocr import MODEL, deskew, read_name, stroke_angle

YOLOX_V3_MODEL = "yolox_nano_960x256_lite.onnx"
YOLOX_MODEL = "yolox_nano_960x256_v5_lite.onnx"
YOLOX_VERSION = "v5-lite"
YOLOX_INPUT_WH = (960, 256)
ASSETS = {
    YOLOX_V3_MODEL: (3653876, "1ead48c76027ccde82749a0e25a61e127b73d26935606711475135f5b20f5c24"),
    YOLOX_MODEL: (3653877, "3e156927986c6738f8fb136dcfcd9db7b6f3ae7ec1b7b2ddd10edd76edb6be95"),
}
MODEL_RELEASE = "https://github.com/Apex-94/decky-yomi/releases/download/yolox-models/"

_GRID_CACHE: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]] = {}


def _grid_and_strides(target_w: int, target_h: int) -> tuple[np.ndarray, np.ndarray]:
    key = (target_w, target_h)
    if key not in _GRID_CACHE:
        grids, strides = [], []
        for s in (8, 16, 32):
            gh, gw = target_h // s, target_w // s
            yv, xv = np.meshgrid(np.arange(gh), np.arange(gw), indexing="ij")
            g = np.stack((xv, yv), axis=2).reshape(-1, 2).astype(np.float32)
            grids.append(g)
            strides.append(np.full((len(g), 1), float(s), dtype=np.float32))
        _GRID_CACHE[key] = (np.concatenate(grids, axis=0), np.concatenate(strides, axis=0))
    return _GRID_CACHE[key]


@lru_cache(maxsize=1)
def _load_yolox(path: Path, mtime: int, size: int):
    import onnxruntime as ort
    expected_size, expected_sha = ASSETS[path.name]
    if size != expected_size:
        raise ValueError("Invalid YOLOX model size")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha:
        raise ValueError("Invalid YOLOX model digest")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 3
    options.inter_op_num_threads = 1
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    return ort.InferenceSession(data, options, providers=["CPUExecutionProvider"])


def load_yolox_session(path: Path):
    """Load and SHA-256 verify YOLOX-Nano ONNX session."""
    stat = path.stat()
    return _load_yolox(path, stat.st_mtime_ns, stat.st_size)


def clear_caches():
    """Release cached YOLOX ONNX session to free RAM or reload updated weights."""
    _load_yolox.cache_clear()


def detector_path(data_dir: str | Path) -> Path:
    """Keep existing offline installations working until an explicit upgrade."""
    folder = Path(data_dir, "models", "yolox")
    current = folder / YOLOX_MODEL
    legacy = folder / YOLOX_V3_MODEL
    return current if current.is_file() or not legacy.is_file() else legacy


def yolox_model_status(data_dir: str | Path, asset: str | None = None) -> dict:
    """Return installation and SHA-256 verification status for YOLOX-Nano."""
    if asset is None:
        asset = detector_path(data_dir).name
    expected_size, expected_sha = ASSETS[asset]
    path = Path(data_dir, "models", "yolox", asset)
    status = {
        "model": asset,
        "version": "v3-lite" if asset == YOLOX_V3_MODEL else YOLOX_VERSION,
        "latest_version": YOLOX_VERSION,
        "installed": False,
        "verified": False,
        "update_available": False,
        "size": expected_size,
        "sha256": expected_sha,
        "path": str(path),
        "error": "",
    }
    if not path.is_file():
        status["error"] = "missing"
        return status
    status["installed"] = True
    try:
        actual_size = path.stat().st_size
        if actual_size != expected_size:
            status["error"] = "invalid_size"
            return status
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha:
            status["error"] = "invalid_digest"
            return status
    except OSError:
        status["error"] = "unreadable"
        return status
    status["verified"] = True
    status["update_available"] = asset != YOLOX_MODEL
    return status


def install_detector(data_dir: str | Path, url: str | None = None, progress_cb=None, asset: str = YOLOX_MODEL) -> dict:
    """Download and SHA-256 verify YOLOX-Nano ONNX weights before atomic placement."""
    from backend.local_ai import build_ssl_context

    status = yolox_model_status(data_dir, asset=asset)
    if status["verified"]:
        if progress_cb:
            progress_cb(100, status["size"], status["size"])
        return {**status, "already_installed": True}

    source_url = (url or MODEL_RELEASE + asset).strip()
    if not source_url.startswith("https://"):
        raise ValueError("YOLOX download URL must use https://")

    expected_size, expected_sha = ASSETS[asset]
    path = Path(status["path"])
    chunks = []
    downloaded = 0
    with urllib.request.urlopen(source_url, timeout=60, context=build_ssl_context()) as response:
        while True:
            chunk = response.read(65536)
            if not chunk:
                break
            downloaded += len(chunk)
            if downloaded > expected_size + 1:
                raise ValueError("YOLOX download exceeded expected size")
            chunks.append(chunk)
            if progress_cb and expected_size > 0:
                progress_cb(min(99, int(downloaded * 100 / expected_size)), downloaded, expected_size)

    data = b"".join(chunks)
    if len(data) != expected_size or hashlib.sha256(data).hexdigest() != expected_sha:
        raise ValueError("YOLOX download failed SHA-256 verification")

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        pending = Path(out.name)
        try:
            out.write(data)
            out.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)
    _load_yolox.cache_clear()
    if progress_cb:
        progress_cb(100, expected_size, expected_size)
    return {**yolox_model_status(data_dir, asset=asset), "already_installed": False}


def detect_regions(
    bgr: np.ndarray, model_path: Path, conf: float = 0.20, nms: float = 0.45, *,
    proposals_out: list | None = None, quoted_boxes=(),
) -> list[tuple[int, float, tuple[int, int, int, int]]]:
    """Return class, score and crop-pixel boxes. Optionally collect weak speaker proposals separately."""
    import cv2

    H, W = bgr.shape[:2]
    if H <= 0 or W <= 0:
        return []
    tw, th = YOLOX_INPUT_WH
    scale = min(tw / W, th / H)
    nw, nh = max(1, min(tw, round(W * scale))), max(1, min(th, round(H * scale)))
    resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((th, tw, 3), 114, dtype=np.uint8)
    canvas[:nh, :nw] = resized
    arr = canvas.transpose(2, 0, 1).astype(np.float32)[None]

    sess = load_yolox_session(model_path)
    inp_name = sess.get_inputs()[0].name
    pred = sess.run(None, {inp_name: arr})[0][0]

    grid, st = _grid_and_strides(tw, th)
    cx = (pred[:, 0:1] + grid[:, 0:1]) * st
    cy = (pred[:, 1:2] + grid[:, 1:2]) * st
    bw = np.exp(np.clip(pred[:, 2:3], -10, 10)) * st
    bh = np.exp(np.clip(pred[:, 3:4], -10, 10)) * st
    scores = pred[:, 4:5] * pred[:, 5:]
    cls_ids = scores.argmax(axis=1)
    cls_scores = scores[np.arange(len(scores)), cls_ids]
    keep = cls_scores >= conf
    if not np.any(keep):
        return []

    centers = np.concatenate((cx, cy), axis=1)
    sizes = np.concatenate((bw, bh), axis=1)
    xy, wh = centers[keep], sizes[keep]
    cls_ids, cls_scores = cls_ids[keep], cls_scores[keep]
    boxes_xyxy = np.concatenate((xy - 0.5 * wh, xy + 0.5 * wh), axis=1)
    sx, sy = nw / W, nh / H

    out = []
    for c in range(pred.shape[1] - 5):
        mask = cls_ids == c
        if not np.any(mask):
            continue
        bc, sc_arr = boxes_xyxy[mask], cls_scores[mask]
        idxs = cv2.dnn.NMSBoxes(
            np.stack([bc[:, 0], bc[:, 1], bc[:, 2] - bc[:, 0], bc[:, 3] - bc[:, 1]], axis=1).tolist(),
            sc_arr.tolist(),
            conf,
            nms,
        )
        if len(idxs) > 0:
            for i in np.array(idxs).reshape(-1):
                x1, y1, x2, y2 = bc[i]
                ox1 = max(0, min(W, round(x1 / sx)))
                oy1 = max(0, min(H, round(y1 / sy)))
                ox2 = max(0, min(W, round(x2 / sx)))
                oy2 = max(0, min(H, round(y2 / sy)))
                if ox2 > ox1 and oy2 > oy1:
                    out.append((int(c), float(sc_arr[i]), (ox1, oy1, ox2, oy2)))
    # A quoted line can look like a name above the next line. Reject it
    # before it suppresses genuine weak proposals in this same forward pass.
    def quoted(box):
        return any(_overlap(box, rect) >= .30 for rect in quoted_boxes)

    if quoted_boxes:
        out = [d for d in out if d[0] != 0 or not quoted(d[2])]
    if proposals_out is not None and not any(c == 0 and s >= .35 for c, s, _ in out):
        from backend.speaker_rescore import proposals
        weak = proposals(pred, centers, sizes, (sx, sy), (H, W), out)
        proposals_out.extend((box, vec) for box, vec in weak if not quoted(box))
    return out


def adaptive_read(rgb: np.ndarray, box: tuple[int, int, int, int], read_fn, *, m_lbl: str = "", allow_particle: bool = False,
                  confirmed_norms: set[str] | tuple[str, ...] | list[str] | None = None) -> tuple[str, dict]:
    """Run orig+sym VOCR6 first; expand left/right/wide only on disagreement or clipping risk."""
    H, W = rgb.shape[:2]
    x, y, r, b = map(int, box)
    h = max(4, b - y)

    def clip_rect(lx: int, ty: int, rx: int, by: int) -> tuple[int, int, int, int]:
        return (max(0, lx), max(0, ty), min(W, rx), min(H, by))

    p12 = round(0.12 * h)
    raw_orig = read_fn(clip_rect(x, y, r, b))
    raw_sym = read_fn(clip_rect(x - p12, y - p12, r + p12, b + p12))
    if raw_orig.lstrip().startswith(("「", "『")) or raw_sym.lstrip().startswith(("「", "『")):
        return "", {"rejected_quote": True, "views_used": 2, "agree": 0}

    v_orig = _label(raw_orig, allow_particle=allow_particle)
    v_sym = _label(raw_sym, allow_particle=allow_particle)
    n_orig, n_sym = norm(v_orig), norm(v_sym)

    need_left = (not v_orig or not v_sym or n_orig != n_sym or len(n_orig) <= 4 or (m_lbl and norm(m_lbl) != n_orig) or x <= 12)
    need_full = (not v_orig or not v_sym or n_orig != n_sym or len(n_orig) <= 1 or (m_lbl and norm(m_lbl) != n_orig) or x <= 12 or r >= W - 12)
    readings = [("orig", v_orig), ("sym", v_sym)]
    views_used = 2

    if need_left and x > p12:
        left_rect = clip_rect(x - round(1.15 * h), y - round(0.25 * h), r + p12, b + p12)
        if left_rect[2] > left_rect[0] and left_rect[3] > left_rect[1]:
            raw_l = read_fn(left_rect)
            views_used += 1
            if not raw_l.lstrip().startswith(("「", "『")):
                v_l = _label(raw_l, allow_particle=allow_particle)
                readings.append(("left_exp", v_l))
                nv_l = norm(v_l)
                if nv_l and n_orig and len(nv_l) > len(n_orig) and nv_l.endswith(n_orig):
                    # Corroborate a left-edge prefix extension with a wider left/top crop.
                    lw_rect = clip_rect(x - round(1.65 * h), y - round(0.35 * h), r + p12, b + p12)
                    if lw_rect != left_rect and lw_rect[2] > lw_rect[0] and lw_rect[3] > lw_rect[1]:
                        raw_lw = read_fn(lw_rect)
                        views_used += 1
                        if not raw_lw.lstrip().startswith(("「", "『")):
                            v_lw = _label(raw_lw, allow_particle=allow_particle)
                            readings.append(("left_wide", v_lw))
                            if norm(v_lw) != nv_l:
                                need_full = True

    if need_full:
        exp_rects = (
            ("right_exp", clip_rect(x - p12, y - round(0.10 * h), r + round(0.85 * h), b + p12)),
            ("both_exp", clip_rect(x - round(0.95 * h), y - round(0.18 * h), r + round(0.75 * h), b + round(0.18 * h))),
            ("wide_exp", clip_rect(x - round(0.50 * h), y - round(0.20 * h), r + round(0.50 * h), b + round(0.20 * h))),
        )
        for tag, rect in exp_rects:
            if rect[2] <= rect[0] or rect[3] <= rect[1]:
                continue
            raw_v = read_fn(rect)
            views_used += 1
            if raw_v.lstrip().startswith(("「", "『")):
                continue
            readings.append((tag, _label(raw_v, allow_particle=allow_particle)))

    valid = [(tag, val) for tag, val in readings if val]
    if not valid:
        return "", {"views_used": views_used, "agree": 0}

    confirmed_set = {norm(n) for n in (confirmed_norms or ()) if norm(n)}
    for tag, val in valid:
        nv = norm(val)
        if nv in confirmed_set and (nv == n_orig or (len(n_orig) >= 2 and n_orig in nv)):
            other_ext = sum(1 for _, ov in valid if norm(ov) == nv)
            return val, {"views_used": views_used, "agree": other_ext, "meiki_agrees": bool(m_lbl and norm(m_lbl) == nv), "extended": len(nv) > len(n_orig), "confirmed_hit": True}

    for tag, val in valid:
        nv = norm(val)
        if tag in ("left_exp", "left_wide", "right_exp", "both_exp", "wide_exp") and len(nv) > len(n_orig) and n_orig and (nv.endswith(n_orig) or nv.startswith(n_orig) or (len(n_orig) >= 2 and n_orig in nv)):
            other_ext = sum(1 for _, ov in valid if norm(ov) == nv)
            if other_ext >= 2 or (m_lbl and norm(m_lbl) == nv):
                return val, {"views_used": views_used, "agree": other_ext, "meiki_agrees": bool(m_lbl and norm(m_lbl) == nv), "extended": True}

    best_val, best_cnt = Counter(val for _, val in valid).most_common(1)[0]
    meiki_agrees = bool(m_lbl and norm(m_lbl) == norm(best_val))
    info = {
        "views_used": views_used,
        "agree": best_cnt,
        "meiki_agrees": meiki_agrees,
        "extended": False,
    }
    if meiki_agrees or (n_orig and n_orig == n_sym and best_cnt >= 2) or best_cnt >= 3:
        return best_val, info
    return "", info


def _edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if abs(len(a) - len(b)) > 2:
        return 3
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            curr.append(min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = curr
    return prev[-1]


def _match_confirmed_name(
    name: str,
    confirmed_names: list[str] | tuple[str, ...] | None,
    *,
    meiki_agrees: bool = False,
    m_conf: float = 1.0,
) -> str:
    """Resolve an uncertain 3+ char near-miss against a unique confirmed speaker name."""
    nc = norm(name)
    if not nc or not confirmed_names:
        return name
    seen: dict[str, str] = {}
    for raw in confirmed_names:
        t = (raw or "").strip()
        nt = norm(t)
        if nt and nt not in seen:
            seen[nt] = t
    if nc in seen:
        return seen[nc]
    if len(nc) < 3:
        return name
    allow_sub = (not meiki_agrees) or m_conf < 0.85
    clip_matches, sub_matches = [], []
    for nt, orig in seen.items():
        if len(nt) < 3:
            continue
        if len(nt) == len(nc) + 1 and (nt.endswith(nc) or nt.startswith(nc)):
            clip_matches.append(orig)
        elif allow_sub and _edit_distance(nc, nt) == 1 and (nc[0] == nt[0] or nc[-1] == nt[-1]):
            sub_matches.append(orig)
    if len(clip_matches) == 1:
        return clip_matches[0]
    if not clip_matches and len(sub_matches) == 1:
        return sub_matches[0]
    return name


def _score_quality(feat: dict, quality_model: dict | None) -> float | None:
    if not quality_model:
        return None
    order = quality_model.get("features") or ()
    w = quality_model.get("w") or ()
    if len(order) != len(w) or not order:
        return None
    z = float(quality_model.get("bias", 0.0)) + sum(float(wi) * float(feat.get(k, 0.0)) for k, wi in zip(order, w))
    return float(1.0 / (1.0 + np.exp(-np.clip(z, -30.0, 30.0))))


def _confirm_fallback(rgb, box, read, rows, m_dlg, dlgs, uis, has_quoted, confirmed_names=None):
    """Validate uncertain geometry against this frame before suggesting a name."""
    x, y, r, b = box
    h = b - y
    linked = [text for (l, t, right, bottom), text in m_dlg
              if (0 <= t - b <= 4 * h and l - 4 * h <= x <= right)
              or (0 <= l - r <= 4 * h and min(b, bottom) - max(y, t) >= .3 * h)]
    if not linked or any(_overlap(box, ub) >= .3 for _, ub in uis):
        return ""
    if any(_overlap(box, db) >= .25 for _, db in dlgs):
        return ""
    overlap, text, m_conf = max(((_overlap(box, rect), text, conf) for rect, text, conf in rows), default=(0.0, "", 0.0))
    label = _label(text, allow_particle=has_quoted) if overlap >= .22 else ""
    if overlap >= .22 and not label:
        return ""
    if not label and not any(t.startswith(("「", "『")) or t.endswith(("」", "』")) for t in linked):
        return ""
    name, info = adaptive_read(rgb, box, read, m_lbl=label, allow_particle=has_quoted, confirmed_norms=confirmed_names)
    if name:
        name = _match_confirmed_name(name, confirmed_names, meiki_agrees=bool(info.get("meiki_agrees")), m_conf=m_conf)
    if not name or info.get("meiki_agrees") or info.get("confirmed_hit"):
        return name
    # Scene texture can decode as one glyph across several overlapping crops.
    # Short unsupported names need agreement from the expanded view as well.
    if len(norm(name).strip("ー・")) < 2 or info["agree"] < min(3, info["views_used"]):
        return ""
    # The original and symmetric views can agree on the same truncated name.
    # When multiple padded views recovered a clipped glyph, keep their
    # vertical margin for the final wide check, stopping before dialogue.
    pad = 0
    if info["extended"] and info["agree"] * 2 > info["views_used"]:
        gap = min((rect[1] - b for rect, _ in m_dlg if rect[1] >= b), default=h)
        pad = min(round(.12 * h), gap)
    wide = (max(0, x - h), max(0, y - pad), min(rgb.shape[1], r + h), min(rgb.shape[0], b + pad))
    expanded = _label(read(wide), allow_particle=has_quoted)
    matched_exp = _match_confirmed_name(expanded, confirmed_names, meiki_agrees=False, m_conf=m_conf)
    return name if norm(matched_exp) == norm(name) or norm(expanded) == norm(name) else ""


def _recover_drop_cap(rgb, box, name, original_rows, bounds, read):
    """Read a tall, colored initial separately when the two line readers clipped it."""
    import cv2

    x, y, r, b = box
    h = b - y
    if h < 16 or len(name) < 2 or not 2 * h <= r - x <= 10 * h:
        return name
    row = next((row for row in original_rows if row.get("text") == name and row.get("chars")
                and (rect := bounds(row)) and _overlap(box, rect) >= .5), None)
    if row is None:
        return name
    first = row["chars"][0]
    if not first.get("bbox"):
        return name
    left, _, right, _ = first["bbox"]
    # Search only the first two character widths and the space just to their left.
    x0, y0 = max(0, left - 2*h), max(0, y - h)
    patch = rgb[y0:b+h//3, x0:right+h//2]
    if not patch.size:
        return name
    hsv = cv2.cvtColor(patch, cv2.COLOR_RGB2HSV)
    mask = cv2.inRange(hsv, (0, 90, 150), (179, 255, 255))
    kernel = np.ones((2 * (h // 24) + 1,) * 2, np.uint8)
    joined = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    stats = cv2.connectedComponentsWithStats(joined)[2]
    for lx, ty, w, height, area in stats[1:].tolist():
        if not (1.25*h <= height <= 2*h and .7*height <= w <= 1.35*height
                and .12 <= area / (w * height) <= .65):
            continue
        l, t = x0 + lx, y0 + ty
        if abs(t + height - b) > .2*h or l >= left:
            continue
        if abs(l + w - left) <= .25*h:
            suffix = name
        elif abs(l + w - right) <= .25*h and float(first.get("conf", 1)) < .60:
            suffix = name[1:]
        else:
            continue
        # A connected shape can be an icon. Require two matching, isolated
        # single-character reads and never replace a confident first letter.
        glyphs = [read((max(0, l-p), max(0, t-p), min(rgb.shape[1], l+w+p),
                        min(rgb.shape[0], t+height+p))).strip() for p in (0, round(.08*height))]
        glyph = glyphs[0]
        if len(glyph) == 1 and glyph == glyphs[1] and "一" <= glyph <= "龯" and _label(glyph + suffix):
            return glyph + suffix
        break
    return name


def _read_footer(rgb, rows, spks, dlgs, uis, data_dir, box_out):
    """A sloped name strip may trail the dialogue instead of preceding it."""
    import cv2

    # Ignore UI detections. Require a wide dialogue line found by both engines.
    anchors = [db for score, db in dlgs if score >= .65 and
               any(_is_dialogue_text(t) and _overlap(db, rb) >= .5 for rb, t, _ in rows)]
    if not anchors or _is_backlog_screen(rows):
        return ""
    labels = []
    for box, text, _ in rows:
        x, y, r, b = box
        h = b - y
        if not (0 <= x < r <= rgb.shape[1] and 0 <= y < b <= rgb.shape[0]):
            continue
        if h < 12 or not 3 * h <= r - x <= 14 * h or len(re.findall("[ァ-ヺ]", text)) < 2:
            continue
        if (text.startswith(("「", "『")) or any(_overlap(box, ui) >= .25 for _, ui in uis)
                or any(_overlap(box, db) >= .25 for _, db in dlgs)):
            continue
        if any(0 <= y - bottom <= 3 * h and x >= end - h and end - left >= 2 * (r - x)
               for left, _, end, bottom in anchors):
            labels.append((box, text))
    if len(labels) != 1:
        return ""

    box, text = labels[0]
    x, y, r, b = box
    h = b - y
    angle, strength = stroke_angle(rgb[y:b, x:r])
    if strength < .5 or not 2 <= abs(angle) <= 15:
        return ""
    # Fit to the ink after rotation, excluding the edges of the strip.
    p = h // 2
    if p > y:
        return ""
    patch = deskew(rgb[y-p:b+p, max(0, x-p):r+p], round(angle))
    strip = patch[p-h//10:p+h+h//10]
    gray = cv2.cvtColor(strip, cv2.COLOR_RGB2GRAY)
    if gray.std() < 70:
        return ""
    if np.median(gray) < 128:
        gray = 255 - gray
        strip = 255 - strip
    left, top, width, height = cv2.boundingRect((gray < 128).astype(np.uint8))
    if not .5 * h <= height <= h or not .8 * (r - x) <= width <= 1.2 * (r - x):
        return ""
    ink = strip[top:top+height, left:left+width]
    path = Path(data_dir, "models", "vocr6", MODEL)

    def view(pixels, ratio):
        pad = round(ratio * height)
        crop = cv2.copyMakeBorder(pixels, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=(255, 255, 255))
        # A detached voicing mark can decode twice, once as a quote.
        raw = unicodedata.normalize("NFD", read_name(crop, path))
        cleaned = re.sub(r'(?<=\u3099)["“”]', '', raw)
        return _label(unicodedata.normalize("NFC", cleaned))

    name = view(ink, .25)
    if not re.fullmatch(r"[ァ-ヺー・]{3,12}", name):
        return ""
    # Without a matching detector box, require a shared run of characters
    # from the original row as independent support for the new reading.
    if not (any(_overlap(box, spk) >= .5 for _, spk in spks)
            or any(name[i:i+3] in text for i in range(len(name) - 2))):
        return ""
    # Require agreement after changing both the character aspect ratio and padding.
    wide = cv2.resize(ink, (round(1.2 * width), height))
    if view(wide, .35) != name:
        return ""
    if box_out is not None:
        box_out.append(list(box))
    return name


def detect_speaker(
    rgb: np.ndarray,
    original_rows: list,
    bounds,
    data_dir: str | Path,
    read_fn=None,
    *,
    cached_speaker_roi: dict | None = None,
    confirmed_names: list[str] | tuple[str, ...] | None = None,
    quality_model: dict | None = None,
    box_out: list | None = None,
    dets_out: list | None = None,
    proposals: list | None = None,
    spk_th: float = 0.35,
    dlg_th: float = 0.25,
) -> tuple[str, str]:
    """Run conditional YOLOX-Nano 960x256 FP32 + adaptive VOCR6 and optional speaker-region memory."""
    if rgb is None or not original_rows:
        return "", "empty"

    rows = []
    for r in original_rows:
        rect = bounds(r)
        if not rect or r.get("is_vertical"):
            continue
        t = (r.get("text") or "").strip()
        if not t:
            continue
        confs = [float(c.get("conf", 1.0)) for c in (r.get("chars") or [])] or [1.0]
        rows.append((rect, t, min(confs)))
    if not rows:
        return "", "empty"

    H, W = rgb.shape[:2]
    m_dlg = [(b, t) for b, t, _ in rows if _is_dialogue_text(t)]
    has_quoted = any(t.startswith(("「", "『")) or t.endswith(("」", "』")) for _, t in m_dlg)

    cache: dict[tuple[int, int, int, int], str] = {}

    def read(box: tuple[int, int, int, int]) -> str:
        if read_fn is not None:
            return read_fn(box)
        key = tuple(map(int, box))
        if key not in cache:
            x, y, r, b = key
            cache[key] = read_name(rgb[y:b, x:r], Path(data_dir, "models", "vocr6", MODEL))
        return cache[key]

    cached_px = None
    if isinstance(cached_speaker_roi, dict) and cached_speaker_roi.get("w", 0) > 0 and cached_speaker_roi.get("h", 0) > 0:
        cx1 = max(0, min(W, round(cached_speaker_roi["x"] * W / 100.0)))
        cy1 = max(0, min(H, round(cached_speaker_roi["y"] * H / 100.0)))
        cx2 = max(0, min(W, round((cached_speaker_roi["x"] + cached_speaker_roi["w"]) * W / 100.0)))
        cy2 = max(0, min(H, round((cached_speaker_roi["y"] + cached_speaker_roi["h"]) * H / 100.0)))
        if cx2 > cx1 and cy2 > cy1:
            cached_px = (cx1, cy1, cx2, cy2)

    yolox_path = detector_path(data_dir)
    bgr = rgb[:, :, ::-1]
    dets = list(dets_out) if dets_out else []
    yolox_status = "ok"
    safe_dialogue = bool(m_dlg) and not _looks_like_menu_or_status(rows)
    # An empty list means inference already ran and found no weak anchors.
    if not dets and proposals is None:
        proposals = [] if safe_dialogue else None
        try:
            quoted_boxes = [box for box, text in m_dlg if text.startswith(("「", "『"))]
            dets = detect_regions(bgr, yolox_path, conf=0.20, proposals_out=proposals, quoted_boxes=quoted_boxes)
            if dets_out is not None:
                dets_out.extend(dets)
        except FileNotFoundError:
            yolox_status = "missing"
        except Exception:
            yolox_status = "unavailable"

    spks = [(s, b) for c, s, b in dets if c == 0 and s >= spk_th]
    dlgs = [(s, b) for c, s, b in dets if c == 1 and s >= dlg_th]
    uis = [(s, b) for c, s, b in dets if c == 2 and s >= 0.40]

    if not spks and safe_dialogue:
        # Memory and rescored boxes are only hypotheses. Require nearby dialogue
        # and fresh crop agreement, and never feed expanded crops back to the cache.
        def confirm(box):
            return _confirm_fallback(rgb, box, read, rows, m_dlg, dlgs, uis, has_quoted, confirmed_names=confirmed_names)

        try:
            if cached_px and (name := confirm(cached_px)):
                return name, "memory_suggested"
            if proposals:
                from backend.speaker_rescore import load_model, rank
                model = load_model()
                score, box = rank(proposals, model)[0]
                if score >= model["threshold"] and (name := confirm(box)):
                    return name, "rescored_suggested"
                # A lone kanji often disappears from the unpadded crop.
                # Require a compact, high-ranked proposal above a quotation,
                # four distinct agreeing views and no overlapping UI or text.
                x, y, r, b = box
                h = b - y
                if (score >= max(.75, model["threshold"]) and h >= 16 and r - x <= 1.6 * h
                        and any(t.startswith(("「", "『")) and 0 < d[1] - b <= 3 * h
                                and abs(d[0] - x) <= 3 * h for d, t in m_dlg)
                        and not any(_overlap(box, other) >= .25 for _, other in dlgs + uis)
                        and not any(_overlap(box, rect) >= .2 for rect, _, _ in rows)):
                    from backend.speaker_ocr import matching_read
                    label = matching_read(rgb, box, data_dir, .06, .12, .20, .30)
                    if re.fullmatch("[一-龯]", label):
                        return label, "rescored_suggested"
        except FileNotFoundError:
            return "", "missing"
        except Exception:
            return "", "unavailable"

    if yolox_status != "ok":
        return "", yolox_status
    if not dlgs and not m_dlg:
        return "", "abstained"
    if uis and not dlgs and not has_quoted:
        return "", "abstained"

    best_name, best_score, best_box = "", 0.0, None
    for s_conf, s_box in sorted(spks, key=lambda x: -x[0]):
        if any(_overlap(s_box, ub) >= 0.5 and u_conf > s_conf and not (dlgs and s_conf >= 0.45 and u_conf < 0.80) for u_conf, ub in uis):
            continue
        s_w = max(1, s_box[2] - s_box[0])
        if any(_overlap(s_box, db) >= 0.5 and d_conf > s_conf and ((db[2] - db[0]) >= 2.2 * s_w or (d_conf >= 0.65 and d_conf > s_conf + 0.15)) for d_conf, db in dlgs):
            continue

        # Expand partial drop-cap speaker detections to include an overlapping MeikiOCR row of matching height.
        sx1, sy1, sx2, sy2 = s_box
        sh = max(1, sy2 - sy1)
        for mb, mt, _ in rows:
            mh = max(1, mb[3] - mb[1])
            mw = max(1, mb[2] - mb[0])
            if _overlap(s_box, mb) >= 0.25 and mh <= 1.8 * sh and mw <= 2.4 * s_w and not mt.lstrip().startswith(("「", "『")):
                sx1, sy1 = min(sx1, mb[0]), min(sy1, mb[1])
                sx2, sy2 = max(sx2, mb[2]), max(sy2, mb[3])
        s_box = (sx1, sy1, sx2, sy2)
        sh = max(1, sy2 - sy1)
        all_dlg_boxes = [b for _, b in dlgs] + [b for b, _ in m_dlg]
        linked = [
            (db[1] - sy2) / sh
            for db in all_dlg_boxes
            if (-0.3 * sh <= db[1] - sy2 <= 4.5 * sh and db[0] - 4 * sh <= sx1 <= db[2])
            or (0 <= db[0] - sx2 <= 5.0 * sh and min(db[3], sy2) - max(db[1], sy1) >= 0.3 * sh)
        ]
        if not linked:
            continue

        m_match = max(((_overlap(s_box, mb), mt, mc) for mb, mt, mc in rows), default=(0.0, "", 0.0))
        if m_match[0] >= 0.30 and m_match[1].lstrip().startswith(("「", "『")):
            continue
        m_lbl = _label(m_match[1], allow_particle=has_quoted or s_conf >= 0.55) if m_match[0] >= 0.22 else ""

        try:
            name, info = adaptive_read(rgb, s_box, read, m_lbl=m_lbl, allow_particle=has_quoted or s_conf >= 0.55,
                                       confirmed_norms=confirmed_names)
        except FileNotFoundError:
            return "", "missing"
        except Exception:
            return "", "unavailable"
        if not name:
            continue

        if info.get("meiki_agrees") and s_conf >= .55:
            try:
                name = _recover_drop_cap(rgb, s_box, name, original_rows, bounds, read)
            except (OSError, ValueError, RuntimeError):
                pass
        m_conf = float(m_match[2]) if m_match[0] >= 0.22 else 0.0
        name = _match_confirmed_name(name, confirmed_names, meiki_agrees=bool(info.get("meiki_agrees")), m_conf=m_conf)

        nv = norm(name)
        feat = {
            "yolo_spk_conf": float(s_conf),
            "yolo_dlg_conf": max((dc for dc, _ in dlgs), default=0.0),
            "meiki_min_conf": float(m_match[2]) if m_match[0] >= 0.22 else 0.0,
            "meiki_vocr_agree": float(bool(info.get("meiki_agrees"))),
            "view_agree_norm": min(5, int(info.get("agree", 1))) / 5.0,
            "views_used_norm": min(6, int(info.get("views_used", 2))) / 6.0,
            "edge_near": float(sx1 <= 12 or sx2 >= W - 12),
            "dlg_dist_h": float(np.clip(min(linked), -1.0, 5.0)),
            "has_quoted": float(has_quoted),
            "extended": float(bool(info.get("extended"))),
            "ends_small_kana": float(nv.endswith(("ゃ", "ゅ", "ょ", "ャ", "ュ", "ョ", "っ", "ッ", "ぁ", "ぃ", "ぅ", "ぇ", "ぉ", "ァ", "ィ", "ゥ", "ェ", "ォ"))),
            "len_norm": min(10, len(nv)) / 10.0,
            "cached_roi_iou": float(_overlap(s_box, cached_px)) if cached_px else 0.0,
        }
        q_prob = _score_quality(feat, quality_model)
        if q_prob is not None and q_prob < float(quality_model.get("threshold", 0.5)):
            continue
        score = q_prob if q_prob is not None else (s_conf + 0.1 * info.get("agree", 1) + (0.2 if info.get("meiki_agrees") else 0.0))
        if score > best_score:
            best_score, best_name, best_box = score, name, list(s_box)

    if best_name:
        if box_out is not None and best_box is not None:
            box_out.append(best_box)
        return best_name, "yolox_suggested"
    if quality_model or not dlgs:
        return "", "abstained"
    try:
        footer = _read_footer(rgb, rows, spks, dlgs, uis, data_dir, box_out)
    except FileNotFoundError:
        return "", "missing"
    except Exception:
        return "", "unavailable"
    return (footer, "yolox_suggested") if footer else ("", "abstained")
