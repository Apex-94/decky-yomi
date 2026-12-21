"""OCR image preparation, region splitting, filtering, and MeikiOCR / MangaOCR execution."""
from __future__ import annotations

from collections import deque
from typing import Any, Optional

try:
    from backend.local_ai import boxes_to_ocr_crops, select_dialogue_region
    from backend.ocr_dakuten import enhance_faint_line_clahe, recover_dakuten_2x
    from backend.ocr_filters import (
        box_bounds,
        filter_hud_and_ui_boxes,
        is_vertical_layout,
        join_ocr_lines_with_chars,
        strip_trailing_cursor_artifact,
    )
    from backend.ocr_layout import (
        filter_dialogue_extras,
        filter_menu_groups,
        recover_next_reply,
        split_nameplate,
        vertical_split,
    )
    from backend.ocr_recognition import recover_clipped_rows, run_meiki_with_topk
except ImportError:
    from local_ai import boxes_to_ocr_crops, select_dialogue_region
    from ocr_dakuten import enhance_faint_line_clahe, recover_dakuten_2x
    from ocr_filters import (
        box_bounds,
        filter_hud_and_ui_boxes,
        is_vertical_layout,
        join_ocr_lines_with_chars,
        strip_trailing_cursor_artifact,
    )
    from ocr_layout import (
        filter_dialogue_extras,
        filter_menu_groups,
        recover_next_reply,
        split_nameplate,
        vertical_split,
    )
    from ocr_recognition import recover_clipped_rows, run_meiki_with_topk


def load_bgr_image(image_path: str):
    """Load an image file as an OpenCV-compatible BGR uint8 ndarray."""
    import numpy as np
    from PIL import Image

    with Image.open(image_path) as im:
        rgb = np.array(im.convert("RGB"))
    return rgb[:, :, ::-1].copy()


def _slice_wide_crop(crop) -> list:
    """Split a wide horizontal crop into overlapping chunks for ViT OCR."""
    cw, ch = crop.size
    if cw <= ch * 3.8:
        return [crop]
    chunk_w = max(240, int(ch * 3.5))
    step = max(120, int(chunk_w * 0.85))
    crops = []
    cx = 0
    while cx < cw:
        cx1 = min(cw, cx + chunk_w)
        crops.append(crop.crop((cx, 0, cx1, ch)))
        if cx1 >= cw:
            break
        cx += step
    return crops


def detect_text_boxes_2d(img) -> list:
    """Find tight text-region crops in large/fullscreen captures using gradient connected components."""
    import numpy as np
    from PIL import Image, ImageFilter

    w, h = img.size
    arr = np.array(img.convert("L"), dtype=np.int16)
    gx = np.abs(np.diff(arr, axis=1, prepend=arr[:, :1]))
    gy = np.abs(np.diff(arr, axis=0, prepend=arr[:1, :]))
    mask = (np.maximum(gx, gy) > 18).astype(np.uint8) * 255

    m_img = Image.fromarray(mask).filter(ImageFilter.MaxFilter(9))
    dw, dh = max(1, w // 4), max(1, h // 4)
    small = np.array(m_img.resize((dw, dh), Image.NEAREST)) > 0
    dilated = small.copy()
    for shift in (1, 2):
        dilated[:, shift:] |= small[:, :-shift]
        dilated[:, :-shift] |= small[:, shift:]

    vis = np.zeros_like(dilated, dtype=bool)
    boxes = []
    for y in range(dh):
        for x in range(dw):
            if dilated[y, x] and not vis[y, x]:
                q = deque([(y, x)])
                vis[y, x] = True
                y0 = y1 = y
                x0 = x1 = x
                cnt = 0
                while q:
                    cy, cx = q.popleft()
                    cnt += 1
                    if cy < y0:
                        y0 = cy
                    if cy > y1:
                        y1 = cy
                    if cx < x0:
                        x0 = cx
                    if cx > x1:
                        x1 = cx
                    for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                        ny, nx = cy + dy, cx + dx
                        if 0 <= ny < dh and 0 <= nx < dw and dilated[ny, nx] and not vis[ny, nx]:
                            vis[ny, nx] = True
                            q.append((ny, nx))
                bx0, by0, bx1, by1 = x0 * 4, y0 * 4, (x1 + 1) * 4, (y1 + 1) * 4
                bw, bh = bx1 - bx0, by1 - by0
                if 36 <= bw <= w * 0.85 and 20 <= bh <= 180 and cnt >= 24:
                    boxes.append((bx0, by0, bx1, by1))

    boxes.sort(key=lambda b: (b[1] // 24, b[0]))
    crops = []
    pad = 8
    for bx0, by0, bx1, by1 in boxes[:8]:
        crop = img.crop((max(0, bx0 - pad), max(0, by0 - pad), min(w, bx1 + pad), min(h, by1 + pad)))
        crops.extend(_slice_wide_crop(crop))
    return crops


def _merge_line_bands(energy_bool_or_vals, threshold: float, max_gap: int, min_h: int, pad: int, h: int) -> list[tuple[int, int]]:
    bands = []
    in_band = False
    start_y = 0
    for y, val in enumerate(energy_bool_or_vals):
        active = val >= threshold
        if active and not in_band:
            in_band = True
            start_y = y
        elif not active and in_band:
            in_band = False
            bands.append((start_y, y))
    if in_band:
        bands.append((start_y, h))

    merged = []
    for s, e in bands:
        if merged and s - merged[-1][1] <= max_gap:
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    return [(max(0, s - pad), min(h, e + pad)) for s, e in merged if (e - s) >= min_h]


def split_ocr_regions(img, meiki_engine=None) -> list:
    """Split wide, multi-line, or fullscreen captures into compact crops for manga-ocr (224x224 ViT)."""
    from PIL import Image, ImageFilter

    w, h = img.size
    if w <= 0 or h <= 0 or (w <= h * 3.8 and h <= 160):
        return [img]

    if h > 360:
        if meiki_engine is not None and hasattr(meiki_engine, "run_detection"):
            try:
                import numpy as np
                bgr = np.array(img.convert("RGB"))[:, :, ::-1].copy()
                boxes = meiki_engine.run_detection(bgr, conf_threshold=0.45) or []
                ai_crops = boxes_to_ocr_crops(img, boxes)
                if ai_crops:
                    return ai_crops
            except Exception:
                pass
        try:
            crops_2d = detect_text_boxes_2d(img)
            if crops_2d:
                return crops_2d
        except Exception:
            pass

    try:
        import numpy as np

        arr = np.array(img.convert("L"), dtype=np.int16)
        gx = np.abs(np.diff(arr, axis=1, prepend=arr[:, :1]))
        strokes = gx >= 38
        row_trans = np.abs(np.diff(strokes.astype(np.int8), axis=1, prepend=0)).sum(axis=1)
        line_boxes = _merge_line_bands(row_trans, threshold=16, max_gap=2, min_h=12, pad=5, h=h)

        if line_boxes and len(line_boxes) <= 6:
            regions = []
            for y0, y1 in line_boxes:
                col_energy = (gx[y0:y1, :] >= 38).sum(axis=0)
                win = np.convolve(col_energy > 0, np.ones(16, dtype=int), mode="same")
                active = np.where((col_energy > 0) & (win >= 5))[0]
                if len(active) == 0:
                    continue
                x0 = max(0, int(active[0]) - 8)
                x1 = min(w, int(active[-1]) + 8)
                bw, bh = x1 - x0, y1 - y0
                if bw <= 10 or bh <= 10:
                    continue
                if bw <= bh * 3.8:
                    regions.append(img.crop((x0, y0, x1, y1)))
                    continue

                chunk_w = max(220, int(bh * 3.5))
                overlap = max(24, int(bh * 0.7))
                cx = x0
                while cx < x1:
                    target_end = min(x1, cx + chunk_w)
                    if target_end < x1:
                        s0 = max(cx + 80, target_end - 24)
                        s1 = min(x1, target_end + 16)
                        end_x = s0 + int(np.argmin(col_energy[s0:s1])) if s1 > s0 else target_end
                    else:
                        end_x = x1
                    regions.append(img.crop((cx, y0, end_x, y1)))
                    if end_x >= x1:
                        break
                    n0 = max(x0, end_x - overlap)
                    n1 = max(n0 + 1, end_x - 8)
                    next_x = n0 + int(np.argmin(col_energy[n0:n1])) if n1 > n0 else n0
                    cx = max(cx + 60, next_x)
            if regions:
                return regions
    except Exception:
        pass

    edges = img.convert("L").filter(ImageFilter.FIND_EDGES)
    small_edges = edges.resize((1, h), Image.BOX)
    row_energy = list(
        small_edges.get_flattened_data()
        if hasattr(small_edges, "get_flattened_data")
        else small_edges.getdata()
    )
    peak = max(row_energy) if row_energy else 0
    line_boxes = _merge_line_bands(row_energy, threshold=max(4.0, peak * 0.18), max_gap=8, min_h=14, pad=8, h=h)
    if not line_boxes or len(line_boxes) > 6:
        line_boxes = [(0, h)]

    regions = []
    for y0, y1 in line_boxes:
        regions.extend(_slice_wide_crop(img.crop((0, y0, w, y1))))
    return regions or [img]


def merge_ocr_chunks(chunks: list[str]) -> str:
    """Merge overlapping OCR chunk strings without duplicating boundary characters."""
    merged = ""
    for chunk in chunks:
        part = (chunk or "").strip()
        if not part:
            continue
        if not merged:
            merged = part
            continue
        overlap = 0
        for k in range(min(len(merged), len(part), 6), 0, -1):
            if merged.endswith(part[:k]):
                overlap = k
                break
        merged += part[overlap:]
    return merged


def has_japanese_chars(text: str) -> bool:
    """Return True if text contains hiragana, katakana, kanji, or CJK punctuation."""
    return any(
        "\u3040" <= ch <= "\u30ff"
        or "\u4e00" <= ch <= "\u9fff"
        or "\u3000" <= ch <= "\u303f"
        or ch in "！？"
        for ch in text
    )


def filter_background_noise(results: list[dict]) -> list[dict]:
    """Drop low-confidence, non-Japanese, and tiny background photo/sign detections."""
    if not results or len(results) < 2:
        return results

    parsed = []
    for item in results:
        text = (item.get("text") or "").strip()
        chars = item.get("chars") or []
        confs = [float(c["conf"]) for c in chars if "conf" in c]
        mean_conf = (sum(confs) / len(confs)) if confs else 1.0
        is_vert = bool(item.get("is_vertical", False))
        sizes = [
            (c["bbox"][2] - c["bbox"][0]) if is_vert else (c["bbox"][3] - c["bbox"][1])
            for c in chars
            if c.get("bbox")
        ]
        parsed.append({
            "item": item,
            "has_jp": has_japanese_chars(text),
            "mean_conf": mean_conf,
            "size": (sum(sizes) / len(sizes)) if sizes else 0.0,
        })

    jp_items = [p for p in parsed if p["has_jp"]]
    if not jp_items:
        return results

    hi_jp = [p for p in jp_items if p["mean_conf"] >= 0.72]
    dominant_size = max((p["size"] for p in hi_jp if p["size"] > 0), default=0.0)

    kept = [
        p["item"] for p in parsed
        if p["has_jp"]
        and not (hi_jp and p["mean_conf"] < 0.50)
        and not (dominant_size > 0 and 0 < p["size"] < dominant_size * 0.45)
    ]
    return kept or results


def is_kana_only(text: str) -> bool:
    """Return True if text has >=1 char and all non-punctuation chars are hiragana/katakana."""
    has_kana = False
    for ch in text:
        if ch in " \t\r\n、。.,!！?？・…「」『』()（）":
            continue
        if "\u3040" <= ch <= "\u30ff":
            has_kana = True
        else:
            return False
    return has_kana


def filter_furigana_boxes(results: list[dict]) -> list[dict]:
    """Drop small kana-only ruby furigana lines positioned adjacent to a larger base line."""
    if not results or len(results) < 2:
        return results

    parsed = []
    for idx, item in enumerate(results):
        text = (item.get("text") or "").strip()
        chars = item.get("chars") or []
        if not text or not chars:
            parsed.append(None)
            continue
        is_vert = bool(item.get("is_vertical", False))
        sizes = [(c["bbox"][2] - c["bbox"][0]) if is_vert else (c["bbox"][3] - c["bbox"][1]) for c in chars]
        parsed.append({
            "x1": min(c["bbox"][0] for c in chars),
            "y1": min(c["bbox"][1] for c in chars),
            "x2": max(c["bbox"][2] for c in chars),
            "y2": max(c["bbox"][3] for c in chars),
            "size": sum(sizes) / len(sizes) if sizes else 0.0,
            "is_vert": is_vert,
            "kana_only": is_kana_only(text),
        })

    filtered = []
    for idx, item in enumerate(results):
        meta = parsed[idx]
        if meta is None or not meta["kana_only"]:
            filtered.append(item)
            continue

        is_ruby = False
        for j, other in enumerate(parsed):
            if j == idx or other is None or other["is_vert"] != meta["is_vert"]:
                continue
            if meta["size"] >= other["size"] * 0.58:
                continue
            if not meta["is_vert"]:
                h_overlap = min(meta["x2"], other["x2"]) > max(meta["x1"], other["x1"])
                v_adjacent = (other["y1"] - other["size"] * 0.7) <= meta["y1"] and meta["y2"] <= (other["y1"] + other["size"] * 0.35)
                if h_overlap and v_adjacent:
                    is_ruby = True
                    break
            else:
                v_overlap = min(meta["y2"], other["y2"]) > max(meta["y1"], other["y1"])
                h_adjacent = (other["x2"] - other["size"] * 0.35) <= meta["x1"] and meta["x2"] <= (other["x2"] + other["size"] * 0.7)
                if v_overlap and h_adjacent:
                    is_ruby = True
                    break

        if not is_ruby:
            filtered.append(item)
    return filtered


def order_vertical_boxes(results: list[dict]) -> list[dict]:
    """Order nearby vertical columns right-to-left while keeping other blocks in slot order."""
    columns = {}
    for i, item in enumerate(results):
        boxes = [c["bbox"] for c in item.get("chars", [])] if item.get("is_vertical") else []
        if boxes:
            columns[i] = (
                min(b[0] for b in boxes), min(b[1] for b in boxes),
                max(b[2] for b in boxes), max(b[3] for b in boxes),
            )
    ordered = list(results)
    remaining = set(columns)
    while remaining:
        group = [remaining.pop()]
        for i in group:
            left, top, right, bottom = columns[i]
            for j in list(remaining):
                other_left, other_top, other_right, other_bottom = columns[j]
                gap = max(left - other_right, other_left - right, 0)
                overlap = min(bottom, other_bottom) - max(top, other_top)
                width = max(right - left, other_right - other_left)
                height = min(bottom - top, other_bottom - other_top)
                if gap <= 3 * width and overlap >= height / 2:
                    group.append(j)
                    remaining.remove(j)
        reading_order = sorted(group, key=lambda k: (-columns[k][0], columns[k][1], k))
        for slot, source in zip(sorted(group), reading_order):
            ordered[slot] = results[source]
    return ordered


def run_meiki_on_bgr(meiki_engine: Any, bgr, config: dict, with_layout: bool = False) -> dict:
    """Run MeikiOCR + post-detection filtering/layout on an in-memory BGR image."""
    img_h, img_w = bgr.shape[:2]
    results = run_meiki_with_topk(meiki_engine, bgr)
    results = filter_background_noise(results)
    if config.get("enable_hud_filter", True):
        results = filter_hud_and_ui_boxes(results, img_w=img_w, img_h=img_h)
    if config.get("enable_native_2x_dakuten", False):
        results = recover_dakuten_2x(meiki_engine, bgr, results)

    if config.get("ocr_mode") == "auto" and len(results) > 1:
        box_entries = []
        for idx, item in enumerate(results):
            bounds = box_bounds(item)
            if bounds:
                box_entries.append((idx, {"bbox": bounds}))
        if box_entries:
            region = select_dialogue_region([b for _, b in box_entries], img_w, img_h)
            if region:
                rx1 = img_w * (region["x"] / 100.0)
                ry1 = img_h * (region["y"] / 100.0)
                rx2 = img_w * ((region["x"] + region["w"]) / 100.0)
                ry2 = img_h * ((region["y"] + region["h"]) / 100.0)
                kept = [
                    results[idx] for idx, box in box_entries
                    if (rx1 <= (box["bbox"][0] + box["bbox"][2]) * 0.5 <= rx2
                        and ry1 <= (box["bbox"][1] + box["bbox"][3]) * 0.5 <= ry2)
                ]
                if kept:
                    results = kept

    results = filter_furigana_boxes(results)
    results = order_vertical_boxes(results)
    speaker = ""
    if with_layout and config.get("ocr_mode") == "auto":
        results = recover_next_reply(
            results, box_bounds, bgr,
            lambda row: run_meiki_with_topk(meiki_engine, row),
        )
        results = filter_menu_groups(results, box_bounds, img_h)
        if config.get("enable_hud_filter", True):
            results = filter_dialogue_extras(results, box_bounds, img_h)
        results = recover_clipped_rows(
            meiki_engine, bgr, results, config.get("enable_mecab_dakuten_fix", True)
        )
        speaker, results = split_nameplate(results, box_bounds, img_h)

    results = strip_trailing_cursor_artifact(results)
    joined_text, all_chars = join_ocr_lines_with_chars(results)
    confs = [float(ch["conf"]) for ch in all_chars if "conf" in ch and ch.get("char") != " "]
    mean_conf = (sum(confs) / len(confs)) if confs else 1.0
    min_conf = min(confs) if confs else 1.0
    return {
        "text": joined_text,
        "speaker": speaker,
        "mean_conf": round(mean_conf, 3),
        "min_conf": round(min_conf, 3),
        "box_count": len(results),
        "chars": all_chars,
        "is_vertical": is_vertical_layout(results),
        "results": results,
        "img_w": img_w,
        "img_h": img_h,
        "bgr": bgr,
    }


def run_meiki_clahe_retry_bgr(meiki_engine: Any, bgr, config: dict, with_layout: bool = False) -> Optional[dict]:
    """Retry MeikiOCR in-memory on a CLAHE luminance-enhanced BGR array."""
    enhanced_bgr = enhance_faint_line_clahe(bgr)
    return run_meiki_on_bgr(meiki_engine, enhanced_bgr, config, with_layout=with_layout)


def run_manga_ocr_sync(image_path: str, engine: Any, config: dict, split_fn=None) -> tuple[str, int]:
    """Run MangaOCR over an image file (splitting wide/fullscreen captures into regions)."""
    from PIL import Image, ImageEnhance

    with Image.open(image_path) as raw_img:
        img = raw_img.convert("RGB")
    regions = split_fn(img) if split_fn else split_ocr_regions(img)
    if config.get("ocr_preprocess", True):
        enhanced = []
        for r in regions:
            try:
                enhanced.append(ImageEnhance.Contrast(r).enhance(1.3))
            except Exception:
                enhanced.append(r)
        regions = enhanced
    if len(regions) == 1:
        return engine(regions[0]), 1

    chunks = []
    for sub_img in regions:
        cleaned = (engine(sub_img) or "").strip()
        if cleaned and not all(c in "・．.。、,，!！?？ー-―… " for c in cleaned):
            chunks.append(cleaned)
    sep = " " if img.size[1] > 360 else ""
    text = sep.join(chunks) if sep else merge_ocr_chunks(chunks)
    return text, len(regions)


def run_manga_on_boxes(image_path: str, boxes: list[dict], engine: Any, config: dict) -> tuple[str, int]:
    """Run manga-ocr only on tight cropped boxes (avoids full-screen background noise)."""
    from PIL import Image, ImageEnhance

    with Image.open(image_path) as raw_img:
        img = raw_img.convert("RGB")
    w, h = img.size
    chunks = []
    used = 0
    for item in boxes:
        bounds = box_bounds(item) or item.get("bbox")
        if not bounds or len(bounds) != 4:
            continue
        detected = item.get("detected_bbox")
        if item.get("is_vertical") and detected:
            bounds[1] = min(bounds[1], detected[1])
            bounds[3] = max(bounds[3], detected[3])
        x1 = max(0, int(bounds[0]) - 6)
        y1 = max(0, int(bounds[1]) - 6)
        x2 = min(w, int(bounds[2]) + 6)
        y2 = min(h, int(bounds[3]) + 6)
        if x2 <= x1 or y2 <= y1:
            continue
        scores = [c["conf"] for c in item.get("chars", []) if "conf" in c]
        original = item.get("text", "")
        if original and "\ufffd" not in original and scores and sum(scores) / len(scores) >= 0.85:
            chunks.append(original)
            continue
        cut = vertical_split(item, bounds[1], bounds[3])
        spans = [(y1, cut), (cut, y2)] if cut else [(y1, y2)]
        parts = []
        for start, end in spans:
            crop = img.crop((x1, start, x2, end))
            if config.get("ocr_preprocess", True):
                crop = ImageEnhance.Contrast(crop).enhance(1.3)
            chunk = (engine(crop) or "").strip()
            used += 1
            if chunk and not all(c in "・．.。、,，!！?？ー-―… " for c in chunk):
                parts.append(chunk)
        chunks.append("".join(parts) if len(parts) == len(spans) else original)
    return "".join(chunks), used
