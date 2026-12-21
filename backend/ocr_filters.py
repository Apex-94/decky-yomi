"""HUD/UI noise filtering, vertical layout detection, cursor trimming, and line joining."""
from __future__ import annotations

import re
from typing import Any, Optional

UI_LABEL_STOPLIST = frozenset({
    "auto", "skip", "save", "load", "q.save", "q.load", "qsave", "qload",
    "log", "backlog", "memory", "menu", "config", "system", "option", "options",
    "voice", "v.spd", "a.skip", "close", "hide", "next", "back", "title", "exit", "help", "history",
    "hp", "mp", "sp", "bp", "lv", "lvl", "exp", "gold", "ap", "tp", "atk", "def",
    "メニュー", "セーブ", "ロード", "オート", "スキップ", "バックログ", "オプション",
    "コンフィグ", "システム", "システムメニュー", "タイトル", "クイックセーブ",
    "クイックロード", "オートモード", "オートモード切替", "次へ",
    "ウィンドウ消去", "ウインドウ消去", "法廷記録", "ストーリー", "所持金", "進行度",
})

_UI_PUNCT_RE = re.compile(r"[\[\]()（）【】<>《》|｜・:：]")
_UI_STAT_PATTERN = re.compile(
    r"^(?:hp|mp|sp|bp|lv\.?|exp|gold|g|ap|tp)?\s*[\d,./:%+\-]+\s*(?:hp|mp|sp|g|pt|pts|円|%)?$",
    re.IGNORECASE,
)

_UI_INLINE_KEYWORDS = (
    "バックログ", "バックロ", "システムメニュー", "システムメニュ",
    "オートモード", "オートモー", "ウィンドウ消去", "ウインドウ消去",
    "advメニュー", "q.save", "q.load", "法廷記録", "オプション",
    "ページ順送り", "ページ巻き戻し", "文字領域の消去", "しおりをはさむ", "しおりから再開", "しおりから読む",
)

_SENTENCE_END_CHARS = frozenset("」』。！!？?")
_VALID_CLOSING_CHARS = frozenset("」』）)。！!？?…―ー")


def japanese_char_ratio(text: str) -> float:
    """Return ratio of hiragana/katakana/kanji characters among non-whitespace chars."""
    non_space = [ch for ch in text if not ch.isspace()]
    if not non_space:
        return 0.0
    jp = sum(
        1 for ch in non_space
        if ("\u3040" <= ch <= "\u30ff") or ("\u4e00" <= ch <= "\u9fff")
    )
    return jp / len(non_space)


def is_ui_hud_label(text: str) -> bool:
    """Return True if text matches common VN/RPG UI buttons or numeric HUD counters."""
    cleaned = _UI_PUNCT_RE.sub("", (text or "").strip())
    if not cleaned:
        return True
    low = cleaned.lower()
    if low in UI_LABEL_STOPLIST or _UI_STAT_PATTERN.match(cleaned):
        return True
    parts = low.split()
    if len(parts) >= 2 and all(
        p in UI_LABEL_STOPLIST or p in {"esc", "tab", "start", "select"} or len(p) <= 2 or p.isdigit()
        for p in parts
    ):
        return True
    kw_hits = sum(1 for kw in _UI_INLINE_KEYWORDS if kw in low)
    return (kw_hits >= 2 and len(cleaned) <= 90) or (kw_hits >= 1 and len(cleaned) <= 14)


def box_bounds(item: dict) -> Optional[list[int]]:
    """Return [x1, y1, x2, y2] bounds for an OCR result item."""
    if item.get("bbox") and len(item["bbox"]) == 4:
        return [int(v) for v in item["bbox"]]
    chars = item.get("chars") or []
    bboxes = [c["bbox"] for c in chars if c.get("bbox") and len(c["bbox"]) == 4]
    if not bboxes:
        return None
    return [
        int(min(b[0] for b in bboxes)),
        int(min(b[1] for b in bboxes)),
        int(max(b[2] for b in bboxes)),
        int(max(b[3] for b in bboxes)),
    ]


def filter_hud_and_ui_boxes(
    results: list[dict],
    img_w: int = 0,
    img_h: int = 0,
    min_jp_ratio: float = 0.25,
) -> list[dict]:
    """Drop RPG/VN HUD sidebars, numeric counters, and button labels while keeping dialogue."""
    if not results:
        return results

    kept = []
    for item in results:
        text = (item.get("text") or "").strip()
        if not text or is_ui_hud_label(text) or japanese_char_ratio(text) < min_jp_ratio:
            continue
        kept.append(item)

    if len(kept) <= 1 or img_h <= 0:
        return kept or results

    # If there is substantial dialogue in the bottom 45% band, suppress tiny isolated
    # non-dialogue fragments pinned to the extreme top/right RPG HUD sidebar.
    bottom_chars = 0
    for item in kept:
        bounds = box_bounds(item)
        if bounds and ((bounds[1] + bounds[3]) * 0.5) >= img_h * 0.55:
            bottom_chars += len((item.get("text") or "").strip())

    if bottom_chars >= 8 and img_w > 0:
        def _avg_char_h(it: dict) -> float:
            cs = it.get("chars") or []
            hs = [c["bbox"][3] - c["bbox"][1] for c in cs if c.get("bbox") and len(c["bbox"]) == 4]
            if hs:
                return sum(hs) / len(hs)
            b = box_bounds(it)
            return float(b[3] - b[1]) if b else 0.0

        bottom_heights = [
            _avg_char_h(it) for it in kept
            if (box_bounds(it) or [0, 0, 0, 0])[1] >= img_h * 0.50
            and len((it.get("text") or "").strip()) >= 6
        ]
        dominant_h = max(bottom_heights, default=0.0)

        refined = []
        for item in kept:
            bounds = box_bounds(item)
            txt = (item.get("text") or "").strip()
            if bounds:
                cy = (bounds[1] + bounds[3]) * 0.5
                cx = (bounds[0] + bounds[2]) * 0.5
                ch_h = _avg_char_h(item)
                in_top_hud = cy < img_h * 0.16 and len(txt) <= 10
                in_right_sidebar = (
                    (cx > img_w * 0.82 and cy < img_h * 0.65 and len(txt) <= 10)
                    or (dominant_h >= 18.0 and bounds[0] >= img_w * 0.74 and 0 < ch_h < dominant_h * 0.76)
                )
                in_bottom_toolbar = (
                    dominant_h >= 16.0
                    and cy >= img_h * 0.92
                    and 0 < ch_h < dominant_h * 0.75
                    and len(txt) <= 16
                )
                if in_top_hud or in_right_sidebar or in_bottom_toolbar:
                    continue
            refined.append(item)
        if refined:
            return refined

    return kept or results


def is_vertical_layout(results: list[dict], aspect_ratio_threshold: float = 1.8) -> bool:
    """Detect vertical dialogue frames from explicit flags or tall box aspect ratios."""
    if not results:
        return False
    vertical_count = 0
    horizontal_count = 0
    for item in results:
        if item.get("is_vertical"):
            vertical_count += 1
            continue
        bounds = box_bounds(item)
        if not bounds:
            continue
        bw = max(1, bounds[2] - bounds[0])
        bh = max(1, bounds[3] - bounds[1])
        if (bh / bw) >= aspect_ratio_threshold and len((item.get("text") or "").strip()) >= 2:
            vertical_count += 1
        else:
            horizontal_count += 1
    return vertical_count >= 2 or (vertical_count >= 1 and horizontal_count == 0)


def strip_trailing_cursor_artifact(
    results: list[dict[str, Any]],
    max_cursor_conf: float = 0.55,
) -> list[dict[str, Any]]:
    """Trim low-confidence single-char page-advance cursor icons after 」/』/。/!/？."""
    if not results:
        return results
    cleaned = []
    for item in results:
        txt = item.get("text") or ""
        chars = list(item.get("chars") or [])
        if len(txt) >= 2 and len(chars) == len(txt):
            last_ch = txt[-1]
            prev_ch = txt[-2]
            last_conf = float(chars[-1].get("conf", 1.0))
            if (
                prev_ch in _SENTENCE_END_CHARS
                and last_ch not in _VALID_CLOSING_CHARS
                and last_conf < max_cursor_conf
            ):
                cleaned.append({**item, "text": txt[:-1], "chars": chars[:-1]})
                continue
        cleaned.append(item)
    return cleaned


def join_ocr_lines_with_chars(results: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Join OCR boxes while guaranteeing len(text) == len(chars) and separating speaker nameplates."""
    parts: list[str] = []
    aligned_chars: list[dict[str, Any]] = []
    prev_meta: Optional[dict[str, Any]] = None

    for item in results:
        raw_txt = item.get("text") or ""
        raw_chars = list(item.get("chars") or [])
        if not raw_txt.strip():
            continue

        l_idx = 0
        while l_idx < len(raw_txt) and raw_txt[l_idx].isspace():
            l_idx += 1
        r_idx = len(raw_txt)
        while r_idx > l_idx and raw_txt[r_idx - 1].isspace():
            r_idx -= 1
        txt = raw_txt[l_idx:r_idx]
        if len(raw_chars) == len(raw_txt):
            box_chars = raw_chars[l_idx:r_idx]
        else:
            confs = [float(c["conf"]) for c in raw_chars if "conf" in c]
            fallback_conf = (sum(confs) / len(confs)) if confs else 1.0
            box_chars = [{"char": ch, "conf": fallback_conf} for ch in txt]

        bounds = box_bounds(item)
        is_vert = bool(item.get("is_vertical", False))

        # Insert a space between a short speaker nameplate box above a non-bracketed dialogue box
        if prev_meta is not None and not is_vert and not prev_meta["is_vert"]:
            prev_txt = prev_meta["text"]
            prev_bounds = prev_meta["bounds"]
            looks_like_nameplate = (
                1 <= len(prev_txt) <= 10
                and prev_txt[0] not in "「『（("
                and prev_txt[-1] not in "。、！!？?」』…―"
                and txt[0] not in "「『（(【"
                and prev_bounds is not None
                and bounds is not None
                and prev_bounds[3] <= bounds[1] + max(6, (bounds[3] - bounds[1]) * 0.35)
                and len(parts) == 1
            )
            if looks_like_nameplate:
                parts.append(" ")
                aligned_chars.append({"char": " ", "conf": 1.0})

        parts.append(txt)
        aligned_chars.extend(box_chars)
        prev_meta = {"text": txt, "bounds": bounds, "is_vert": is_vert}

    return "".join(parts), aligned_chars
