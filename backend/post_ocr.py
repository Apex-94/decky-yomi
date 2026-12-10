"""Post-OCR Japanese dialogue filtering, dakuten recovery, and tiered reranking.

Implements the Steam Deck-safe post-OCR pipeline for Decky Yomi:
- Track 0 (E1/E2): HUD/UI noise filtering & per-game persistent Dialogue ROI cache
- Track 1 (E3): Deterministic MeCab span-merging & Viterbi path-cost dakuten fix
- Track 2 (E4): Pre-argmax top-K logit confusion gating
- Track 3 (E5): Optional compact KenLM + joint vision-LM reranking
- Track 4 (E6a/E6b): Native-pixel 2x Lanczos crop & optional ONNX Dakuten Micro-CNN
- Track 5 (E7a/E7b): Faint-line CLAHE enhancement & vertical-layout detection
- Track 7 (E9): Zero-hallucination two-tier Auto-Fix vs. Soft-Hint policy
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import math
import os
from pathlib import Path
import re
import threading
from typing import Any, Callable, Optional

try:
    from backend.ngram_lm import DialogueNgramLM
    from backend.dakuten_cnn import DakutenMicroCNN as _BaseDakutenMicroCNN
except ImportError:
    from ngram_lm import DialogueNgramLM
    from dakuten_cnn import DakutenMicroCNN as _BaseDakutenMicroCNN

# Bidirectional dakuten / handakuten confusion groups (Hiragana + Katakana)
_CONFUSION_GROUPS = (
    ("か", "が"), ("き", "ぎ"), ("く", "ぐ"), ("け", "げ"), ("こ", "ご"),
    ("さ", "ざ"), ("し", "じ"), ("す", "ず"), ("せ", "ぜ"), ("そ", "ぞ"),
    ("た", "だ"), ("ち", "ぢ"), ("つ", "づ"), ("て", "で"), ("と", "ど"),
    ("は", "ば", "ぱ"), ("ひ", "び", "ぴ"), ("ふ", "ぶ", "ぷ"), ("へ", "べ", "ぺ"), ("ほ", "ぼ", "ぽ"),
    ("う", "ゔ"),
    ("カ", "ガ"), ("キ", "ギ"), ("ク", "グ"), ("ケ", "ゲ"), ("コ", "ゴ"),
    ("サ", "ザ"), ("シ", "ジ"), ("ス", "ズ"), ("セ", "ゼ"), ("ソ", "ゾ"),
    ("タ", "ダ"), ("チ", "ヂ"), ("ツ", "ヅ"), ("テ", "デ"), ("ト", "ド"),
    ("ハ", "バ", "パ"), ("ヒ", "ビ", "ピ"), ("フ", "ブ", "プ"), ("ヘ", "ベ", "ペ"), ("ホ", "ボ", "ポ"),
    ("ウ", "ヴ"),
)

DAKUTEN_VARIANTS: dict[str, tuple[str, ...]] = {}
for _group in _CONFUSION_GROUPS:
    for _ch in _group:
        DAKUTEN_VARIANTS[_ch] = tuple(c for c in _group if c != _ch)

# Map each kana in a confusion group to its diacritic class: 0=none, 1=dakuten, 2=handakuten
DIACRITIC_CLASS: dict[str, int] = {}
for _group in _CONFUSION_GROUPS:
    DIACRITIC_CLASS[_group[0]] = 0
    DIACRITIC_CLASS[_group[1]] = 1
    if len(_group) == 3:
        DIACRITIC_CLASS[_group[2]] = 2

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


@dataclass
class CorrectionProposal:
    start: int
    end: int
    original: str
    replacement: str
    tier: str  # "auto" | "hint"
    reason: str
    score_delta: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ─── Track 0 (E1 & E2): HUD/UI Filtering & Per-Game Dialogue ROI Cache ─────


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
    cleaned = re.sub(r"[\[\]()（）【】<>《》|｜・:：]", "", (text or "").strip())
    if not cleaned:
        return True
    low = cleaned.lower()
    if low in UI_LABEL_STOPLIST:
        return True
    if _UI_STAT_PATTERN.match(cleaned):
        return True
    parts = [p for p in low.split() if p]
    if len(parts) >= 2 and all(p in UI_LABEL_STOPLIST or p in {"esc", "tab", "start", "select"} or len(p) <= 2 or p.isdigit() for p in parts):
        return True
    kw_hits = sum(1 for kw in _UI_INLINE_KEYWORDS if kw in low)
    if kw_hits >= 2 and len(cleaned) <= 90:
        return True
    if kw_hits >= 1 and len(cleaned) <= 14:
        return True
    return False


def _box_bounds(item: dict) -> Optional[list[int]]:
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
        if not text:
            continue
        if is_ui_hud_label(text):
            continue
        ratio = japanese_char_ratio(text)
        # Preserve very short Japanese interjections/punctuation if surrounded by dialogue,
        # but drop ASCII/digit-heavy HUD labels.
        if ratio < min_jp_ratio:
            continue
        # Drop narrow top-corner/edge HUD strips when a clear bottom ADV dialogue cluster exists
        kept.append(item)

    if len(kept) <= 1 or img_h <= 0:
        return kept or results

    # If there is substantial dialogue in the bottom 45% band, suppress tiny isolated
    # non-dialogue fragments pinned to the extreme top/right RPG HUD sidebar.
    bottom_chars = 0
    for item in kept:
        bounds = _box_bounds(item)
        if bounds and ((bounds[1] + bounds[3]) * 0.5) >= img_h * 0.55:
            bottom_chars += len((item.get("text") or "").strip())

    if bottom_chars >= 8 and img_w > 0:
        def _avg_char_h(it: dict) -> float:
            cs = it.get("chars") or []
            hs = [c["bbox"][3] - c["bbox"][1] for c in cs if c.get("bbox") and len(c["bbox"]) == 4]
            if hs:
                return sum(hs) / len(hs)
            b = _box_bounds(it)
            return float(b[3] - b[1]) if b else 0.0

        bottom_heights = [
            _avg_char_h(it) for it in kept
            if (_box_bounds(it) or [0, 0, 0, 0])[1] >= img_h * 0.50
            and len((it.get("text") or "").strip()) >= 6
        ]
        dominant_h = max(bottom_heights, default=0.0)

        refined = []
        for item in kept:
            bounds = _box_bounds(item)
            txt = (item.get("text") or "").strip()
            if bounds:
                cy = (bounds[1] + bounds[3]) * 0.5
                cx = (bounds[0] + bounds[2]) * 0.5
                ch_h = _avg_char_h(item)
                in_top_hud = cy < img_h * 0.16 and len(txt) <= 10
                in_right_sidebar = (
                    (cx > img_w * 0.82 and cy < img_h * 0.65 and len(txt) <= 10)
                    or (dominant_h >= 18.0 and bounds[0] >= img_w * 0.74 and ch_h > 0 and ch_h < dominant_h * 0.76)
                )
                in_bottom_toolbar = (
                    dominant_h >= 16.0
                    and cy >= img_h * 0.92
                    and ch_h > 0
                    and ch_h < dominant_h * 0.75
                    and len(txt) <= 16
                )
                if in_top_hud or in_right_sidebar or in_bottom_toolbar:
                    continue
            refined.append(item)
        if refined:
            return refined

    return kept or results


class DialogueROICache:
    """Per-Steam-app_id persistent Dialogue ROI learner and cache (Track 0 / E2)."""

    def __init__(self, cache_path: str | Path, min_observations: int = 2):
        self.cache_path = Path(cache_path)
        self.min_observations = max(1, int(min_observations))
        self._data: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if not self.cache_path.exists():
            return
        try:
            loaded = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self._data = loaded
        except (OSError, json.JSONDecodeError):
            self._data = {}

    def _save(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def get_roi(self, app_id: str) -> Optional[dict[str, float]]:
        entry = self._data.get(str(app_id))
        if not entry or not entry.get("locked"):
            return None
        return entry.get("roi")

    def reset_roi(self, app_id: str) -> bool:
        key = str(app_id)
        if key in self._data:
            del self._data[key]
            self._save()
            return True
        return False

    def set_manual_roi(self, app_id: str, roi: dict[str, float]) -> dict[str, float]:
        key = str(app_id)
        self._data[key] = {"roi": dict(roi), "locked": True, "manual": True, "observations": self.min_observations}
        self._save()
        return dict(roi)

    def update_from_capture(
        self,
        app_id: str,
        results: list[dict],
        img_w: int,
        img_h: int,
        pad_pct: float = 3.0,
    ) -> Optional[dict[str, float]]:
        """Update dynamic vs. static box statistics and auto-lock dialogue ROI."""
        if not app_id or img_w <= 0 or img_h <= 0:
            return None
        key = str(app_id)
        entry = self._data.get(key) or {"observations": 0, "prev_signatures": [], "dynamic_boxes": [], "locked": False}
        if entry.get("manual"):
            return entry.get("roi")

        prev_sigs = set(entry.get("prev_signatures") or [])
        curr_sigs = []
        changing_boxes = []
        all_jp_boxes = []

        for item in results:
            txt = (item.get("text") or "").strip()
            bounds = _box_bounds(item)
            if not txt or not bounds or is_ui_hud_label(txt) or japanese_char_ratio(txt) < 0.25:
                continue
            # Quantize coordinates to 2% grid so identical static HUD labels match across frames
            sig = f"{round(bounds[0] * 50 / img_w)}:{round(bounds[1] * 50 / img_h)}:{txt}"
            curr_sigs.append(sig)
            all_jp_boxes.append(bounds)
            if prev_sigs and sig not in prev_sigs:
                changing_boxes.append(bounds)

        entry["prev_signatures"] = curr_sigs
        entry["observations"] = int(entry.get("observations", 0)) + 1

        active_boxes = changing_boxes
        if active_boxes:
            entry.setdefault("dynamic_boxes", []).extend(active_boxes)
            # Keep bounded history
            entry["dynamic_boxes"] = entry["dynamic_boxes"][-24:]

        if entry["observations"] >= self.min_observations and entry.get("dynamic_boxes"):
            boxes = entry["dynamic_boxes"]
            x1 = max(0.0, (min(b[0] for b in boxes) / img_w) * 100.0 - pad_pct)
            y1 = max(0.0, (min(b[1] for b in boxes) / img_h) * 100.0 - pad_pct)
            x2 = min(100.0, (max(b[2] for b in boxes) / img_w) * 100.0 + pad_pct)
            y2 = min(100.0, (max(b[3] for b in boxes) / img_h) * 100.0 + pad_pct)
            entry["roi"] = {
                "x": round(x1, 2),
                "y": round(y1, 2),
                "w": round(max(1.0, x2 - x1), 2),
                "h": round(max(1.0, y2 - y1), 2),
                "unit": "percent",
            }
            entry["locked"] = True

        self._data[key] = entry
        self._save()
        return entry.get("roi") if entry.get("locked") else None
