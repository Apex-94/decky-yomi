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
import hashlib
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
        # Preserve very short Japanese interjections or quoted ellipsis lines,
        # but drop ASCII/digit-heavy HUD labels.
        is_quoted_ellipsis = text.startswith(("「", "『")) and len(text) >= 5 and bool(re.search(r"[.…・0oO|ー―]{3,}", text))
        if ratio < min_jp_ratio and not is_quoted_ellipsis:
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

    def __init__(self, cache_path: str | Path, min_observations: int = 3):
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

    def is_manual(self, app_id: str) -> bool:
        return bool(self._data.get(str(app_id), {}).get("manual"))

    @staticmethod
    def _speaker_region(boxes, width, height):
        """Keep the latest consistent name row, with padding relative to its glyphs."""
        if not boxes or width <= 0 or height <= 0:
            return None
        left, top, right, bottom = boxes[-1]
        h = bottom - top
        aligned = [b for b in boxes
                   if abs(b[1] - top) <= .5 * h and abs(b[3] - bottom) <= .5 * h
                   and min(right, b[2]) > max(left, b[0])]
        if len(aligned) < 2:
            return None
        # Speakers have different name lengths. Allow horizontal room for a longer
        # name but keep VOCR6's expanded views clear of the following dialogue.
        pad_y = max(2, round(.16 * h))
        x1 = max(0, min(b[0] for b in aligned) * 100 / width - 3)
        x2 = min(100, max(b[2] for b in aligned) * 100 / width + 3)
        y1 = max(0, (min(b[1] for b in aligned) - pad_y) * 100 / height)
        y2 = min(100, (max(b[3] for b in aligned) + pad_y) * 100 / height)
        return dict(x=round(x1, 2), y=round(y1, 2), w=round(x2-x1, 2),
                    h=round(y2-y1, 2), unit="percent")

    def get_speaker_region(self, app_id: str) -> Optional[dict]:
        entry = self._data.get(str(app_id))
        if not entry or not entry.get("locked") or entry.get("manual"):
            return None
        # Recompute from measured boxes so older v2 profiles lose their oversized margins.
        try:
            return self._speaker_region(entry.get("speaker_boxes"), *entry["screen"])
        except (KeyError, IndexError, TypeError, ValueError, OverflowError):
            return None

    def get_confirmed_names(self, app_id: str) -> list[str]:
        entry = self._data.get(str(app_id))
        if not entry:
            return []
        return [str(n) for n in (entry.get("confirmed_names") or []) if isinstance(n, str) and n]

    @staticmethod
    def _clean_confirmed_name(name: str) -> str:
        cleaned = (name or "").strip(" \t\r\n・◆◇【】[]()（）「」『』")
        if not cleaned or len(cleaned) > 20 or is_ui_hud_label(cleaned):
            return ""
        return cleaned

    def record_confirmed_name(self, app_id: str, name: str, limit: int = 32) -> list[str]:
        if not app_id:
            return []
        cleaned = self._clean_confirmed_name(name)
        if not cleaned:
            return self.get_confirmed_names(app_id)
        key = str(app_id)
        entry = self._data.setdefault(key, {"observations": 0, "prev_signatures": [], "dynamic_boxes": [], "locked": False})
        names = [str(n) for n in (entry.get("confirmed_names") or []) if isinstance(n, str) and n]
        if names and names[-1] == cleaned:
            return names
        names = [n for n in names if n != cleaned]
        names.append(cleaned)
        entry["confirmed_names"] = names[-max(1, int(limit)):]
        self._save()
        return list(entry["confirmed_names"])

    def capture_roi(self, app_id: str) -> Optional[dict]:
        """Relearn legacy auto crops once. Never widen a player's explicit crop."""
        entry = self._data.get(str(app_id), {})
        if self.is_manual(app_id) or entry.get("layout_version") == 2:
            return self.get_roi(app_id)
        return None

    def cached_result(self, app_id: str, *, readable: bool, width: int, height: int) -> None:
        entry = self._data.get(str(app_id))
        if not entry or entry.get("manual"):
            return
        roi = entry["roi"]
        w, h = entry["screen"]
        if width and height and (abs(width - w * roi["w"] / 100) > 2
                                 or abs(height - h * roi["h"] / 100) > 2):
            self.reset_automatic_roi(app_id)
            return
        # Narration is a valid hit even if no name is present.
        failures = 0 if readable else entry.get("failures", 0) + 1
        if failures >= 2:
            self.reset_automatic_roi(app_id)
        elif failures != entry.get("failures", 0):
            entry["failures"] = failures
            self._save()

    def reset_automatic_roi(self, app_id: str) -> bool:
        if self._data.get(str(app_id), {}).get("manual"):
            return False
        return self.reset_roi(app_id)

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

        if entry.get("screen") != [img_w, img_h] or entry.get("layout_version") != 2:
            confirmed = [str(n) for n in (entry.get("confirmed_names") or []) if isinstance(n, str) and n]
            entry = {"screen": [img_w, img_h], "layout_version": 2}
            if confirmed:
                entry["confirmed_names"] = confirmed
        prev_sigs = set(entry.get("prev_signatures") or [])
        curr_sigs = []
        changing_boxes = []

        for item in results:
            txt = (item.get("text") or "").strip()
            bounds = _box_bounds(item)
            if bounds and item.get("speaker"):
                x, y, r, b = bounds
                if not (0 <= x < r <= img_w and 0 <= y < b <= img_h
                        and r - x <= .4 * img_w and b - y <= .12 * img_h):
                    continue
                # A repeated label is static even while the dialogue changes.
                entry["speaker_box"] = list(bounds)
                sboxes = list(entry.get("speaker_boxes") or [])
                sboxes.append(list(bounds))
                entry["speaker_boxes"] = sboxes[-8:]
                continue
            if not txt or not bounds or is_ui_hud_label(txt) or japanese_char_ratio(txt) < 0.25:
                continue
            # Quantize coordinates to 2% grid so identical static HUD labels match across frames
            sig = f"{round(bounds[0] * 50 / img_w)}:{round(bounds[1] * 50 / img_h)}:{txt}"
            sig = hashlib.sha256(sig.encode()).hexdigest()
            curr_sigs.append(sig)
            if prev_sigs and sig not in prev_sigs:
                changing_boxes.append(bounds)

        entry["prev_signatures"] = curr_sigs
        entry["observations"] = int(entry.get("observations", 0)) + 1

        active_boxes = changing_boxes
        if active_boxes:
            entry.setdefault("dynamic_boxes", []).extend(active_boxes)
            # Keep bounded history
            entry["dynamic_boxes"] = entry["dynamic_boxes"][-24:]

        if entry.get("speaker_boxes"):
            sboxes = entry["speaker_boxes"]
            entry["speaker_region"] = self._speaker_region(sboxes, img_w, img_h)

        if entry["observations"] >= self.min_observations and entry.get("dynamic_boxes"):
            dyn_boxes = list(entry["dynamic_boxes"])
            boxes = list(dyn_boxes)
            has_speaker = bool(entry.get("speaker_boxes") or entry.get("speaker_box"))
            if entry.get("speaker_boxes"):
                boxes.extend(entry["speaker_boxes"])
            elif entry.get("speaker_box"):
                boxes.append(entry["speaker_box"])

            heights = sorted(((b[3] - b[1]) / img_h) * 100.0 for b in dyn_boxes)
            med_line_h = min(12.0, max(2.0, heights[len(heights) // 2]))
            top_pad = max(pad_pct, min(1.0 * med_line_h, 5.0) if has_speaker else min(2.2 * med_line_h, 9.0))
            bot_pad = max(pad_pct, min(1.8 * med_line_h, 8.0))

            raw_x1 = (min(b[0] for b in boxes) / img_w) * 100.0
            raw_x2 = (max(b[2] for b in boxes) / img_w) * 100.0
            raw_y2 = (max(b[3] for b in boxes) / img_h) * 100.0
            # Dialogue lines and opening quotes vary across frames; avoid horizontal slicing.
            wide_band = raw_x1 <= 45.0 and raw_x2 >= 45.0
            x1 = max(0.0, 0.0 if wide_band else raw_x1 - max(pad_pct, 12.0))
            x2 = min(100.0, 100.0 if wide_band else raw_x2 + max(pad_pct, 25.0))
            y1 = max(0.0, (min(b[1] for b in boxes) / img_h) * 100.0 - top_pad)
            y2 = min(100.0, 100.0 if raw_y2 >= 75.0 else raw_y2 + bot_pad)
            w_pct = max(1.0, x2 - x1)
            h_pct = max(1.0, y2 - y1)
            if h_pct > 55.0 or (w_pct * h_pct / 100.0) > 55.0:
                entry.pop("roi", None)
                entry["locked"] = False
            else:
                entry["roi"] = {
                    "x": round(x1, 2),
                    "y": round(y1, 2),
                    "w": round(w_pct, 2),
                    "h": round(h_pct, 2),
                    "unit": "percent",
                }
                entry["locked"] = True

        self._data[key] = entry
        self._save()
        return entry.get("roi") if entry.get("locked") else None


# ─── Track 1 (Approach A / E3): MeCab Span-Merging Dakuten Corrector ───────


def _is_kana_str(s: str) -> bool:
    return bool(s) and all("\u3040" <= ch <= "\u30ff" or ch == "ー" for ch in s)


def _is_hiragana_str(s: str) -> bool:
    return bool(s) and all("\u3040" <= ch <= "\u309f" or ch == "ー" for ch in s)


def _generate_single_dakuten_variants(span: str) -> list[tuple[int, str]]:
    """Return list of (char_offset_in_span, mutated_span) for 1-char dakuten flips."""
    variants = []
    for i, ch in enumerate(span):
        for alt in DAKUTEN_VARIANTS.get(ch, ()):
            variants.append((i, span[:i] + alt + span[i + 1:]))
    return variants


class MeCabDakutenCorrector:
    """Deterministic MeCab span-merging dakuten corrector (Track 1 / E3).

    Fixes broken content words like さわつく -> ざわつく where a dropped dakuten
    splits a single verb/adjective/noun into 2+ short kana tokens.
    """

    MERGE_TARGET_POS = ("動詞", "形容詞", "形状詞", "副詞", "名詞")
    _DISALLOWED_SOURCE_POS = ("助詞", "助動詞", "接尾辞", "補助記号", "記号", "空白")

    def __init__(
        self,
        tagger: Any,
        dictionary_exists: Optional[Callable[[str], bool]] = None,
        min_cost_improvement: float = 0.0,
    ):
        self.tagger = tagger
        self.dictionary_exists = dictionary_exists
        self.min_cost_improvement = min_cost_improvement

    def _tokenize(self, text: str) -> list[dict[str, Any]]:
        tokens = []
        cursor = 0
        for node in self.tagger(text):
            surface = node.surface
            start = text.find(surface, cursor)
            if start < 0:
                start = cursor
            cursor = start + len(surface)
            feat = getattr(node, "feature", None)
            pos = str(getattr(node, "pos", "") or "")
            if not pos and feat is not None:
                pos = ",".join(
                    p for p in (
                        getattr(feat, "pos1", None),
                        getattr(feat, "pos2", None),
                        getattr(feat, "pos3", None),
                    )
                    if p and p != "*"
                )
            lemma = getattr(feat, "lemma", None) or getattr(feat, "orthBase", None) or surface
            is_unk = bool(getattr(node, "is_unk", False))
            cost = getattr(node, "cost", None)
            tokens.append({
                "surface": surface,
                "start": start,
                "end": cursor,
                "pos": pos,
                "lemma": str(lemma),
                "is_unk": is_unk,
                "cost": float(cost) if cost is not None else None,
            })
        return tokens

    _DUMP_TAGGER_LOCK = threading.Lock()
    _DUMP_TAGGER_CACHE: Any = None

    def _eos_viterbi_cost(self, text: str) -> Optional[float]:
        if not text or not hasattr(self.tagger, "parse"):
            return None
        dump_tagger = MeCabDakutenCorrector._DUMP_TAGGER_CACHE
        if dump_tagger is None:
            with MeCabDakutenCorrector._DUMP_TAGGER_LOCK:
                dump_tagger = MeCabDakutenCorrector._DUMP_TAGGER_CACHE
                if dump_tagger is None:
                    try:
                        import fugashi
                        import unidic_lite
                        dump_tagger = fugashi.GenericTagger(f"-r /dev/null -d {unidic_lite.DICDIR} -O dump")
                    except Exception:
                        dump_tagger = False
                    MeCabDakutenCorrector._DUMP_TAGGER_CACHE = dump_tagger
        if not dump_tagger:
            return None
        try:
            with MeCabDakutenCorrector._DUMP_TAGGER_LOCK:
                lines = dump_tagger.parse(text).splitlines()
            if len(lines) >= 2:
                return float(lines[-1].split()[-1])
        except Exception:
            pass
        return None

    def _window_cost(self, tokens: list[dict[str, Any]], window_text: str = "") -> Optional[float]:
        costs = [t["cost"] for t in tokens if t["cost"] is not None]
        if costs:
            return sum(costs)
        return self._eos_viterbi_cost(window_text)

    def propose(self, text: str) -> list[CorrectionProposal]:
        if not text or self.tagger is None:
            return []
        tokens = self._tokenize(text)
        if not tokens:
            return []

        proposals: list[CorrectionProposal] = []
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            # Candidate A: single unknown kana token
            if tok["is_unk"] and _is_kana_str(tok["surface"]) and len(tok["surface"]) >= 2:
                best = self._best_single_token_fix(text, tokens, i, i + 1)
                if best is not None:
                    proposals.append(best)
                    i += 1
                    continue

            # Candidate B: 2 adjacent short hiragana tokens merging into >=3-char content word
            if i + 1 < len(tokens):
                t1, t2 = tokens[i], tokens[i + 1]
                contiguous = t1["end"] == t2["start"]
                span_len = len(t1["surface"]) + len(t2["surface"])
                both_short_hira = (
                    _is_hiragana_str(t1["surface"]) and _is_hiragana_str(t2["surface"])
                    and len(t1["surface"]) <= 3 and len(t2["surface"]) <= 3
                    and span_len >= 3
                )
                prev_geminate = i > 0 and tokens[i - 1]["surface"].endswith(("っ", "ッ"))
                disallowed_pos = (
                    t1["pos"].startswith(self._DISALLOWED_SOURCE_POS)
                    or t2["pos"].startswith(("助詞", "助動詞"))
                )
                if contiguous and both_short_hira and not prev_geminate and not disallowed_pos:
                    best = self._best_single_token_fix(text, tokens, i, i + 2)
                    if best is not None:
                        proposals.append(best)
                        i += 2
                        continue
            i += 1
        return proposals

    def _best_single_token_fix(
        self,
        text: str,
        tokens: list[dict[str, Any]],
        start_idx: int,
        end_idx: int,
    ) -> Optional[CorrectionProposal]:
        span_start = tokens[start_idx]["start"]
        span_end = tokens[end_idx - 1]["end"]
        orig_span = text[span_start:span_end]

        ctx_left = tokens[max(0, start_idx - 2)]["start"]
        ctx_right = tokens[min(len(tokens) - 1, end_idx + 1)]["end"]
        orig_window = text[ctx_left:ctx_right]
        orig_window_tokens = self._tokenize(orig_window)
        orig_cost = self._window_cost(orig_window_tokens, orig_window)

        best_proposal: Optional[CorrectionProposal] = None
        best_score = float("-inf")

        for _, mutated_span in _generate_single_dakuten_variants(orig_span):
            mut_tokens = self._tokenize(mutated_span)
            # Must merge strictly into a single known non-proper-noun content-word token
            if len(mut_tokens) != 1:
                continue
            merged = mut_tokens[0]
            if merged["is_unk"]:
                continue
            if not merged["pos"].startswith(self.MERGE_TARGET_POS):
                continue
            if "固有名詞" in merged["pos"]:
                continue
            if self.dictionary_exists is not None:
                if not (self.dictionary_exists(merged["lemma"]) or self.dictionary_exists(merged["surface"])):
                    continue

            mut_window = text[ctx_left:span_start] + mutated_span + text[span_end:ctx_right]
            mut_window_tokens = self._tokenize(mut_window)
            if len(mut_window_tokens) >= len(orig_window_tokens):
                continue

            mut_cost = self._window_cost(mut_window_tokens, mut_window)
            cost_delta = 0.0
            if orig_cost is not None and mut_cost is not None:
                cost_delta = orig_cost - mut_cost
                if cost_delta < self.min_cost_improvement:
                    continue

            score = (len(orig_window_tokens) - len(mut_window_tokens)) * 10.0 + cost_delta * 0.001
            if score > best_score:
                best_score = score
                best_proposal = CorrectionProposal(
                    start=span_start,
                    end=span_end,
                    original=orig_span,
                    replacement=mutated_span,
                    tier="auto",
                    reason="mecab_span_merge",
                    score_delta=round(score, 3),
                )
        return best_proposal


# ─── Track 2 (Novel #1 / E4): Top-K Logit Confusion Gating ─────────────────


def _distinct_detections(boxes):
    """Suppress near-identical regions before recognition, preserving reading order."""
    kept = []
    for box in boxes:
        x, y, right, bottom = box["bbox"]
        area = (right - x) * (bottom - y)
        if right <= x or bottom <= y:
            continue
        for previous in kept:
            lft, top, end, base = previous["bbox"]
            overlap_w = min(right, end) - max(x, lft)
            overlap_h = min(bottom, base) - max(y, top)
            if overlap_w <= 0 or overlap_h <= 0:
                continue
            intersection = overlap_w * overlap_h
            union = area + (end - lft) * (base - top) - intersection
            if intersection >= .9 * union:
                break
        else:
            kept.append(box)
    return kept


def run_meiki_with_topk(
    meiki_engine: Any,
    bgr_image: Any,
    det_threshold: float = 0.5,
    rec_threshold: float = 0.1,
    cand_threshold: float = 0.05,
    punct_conf_factor: float = 1.0,
    select_boxes_fn: Optional[Callable[[list[dict], int, int], list[dict]]] = None,
) -> list[dict[str, Any]]:
    """Run meikiocr preserving pre-NMS overlapping top-K character candidates per slot."""
    if not (
        hasattr(meiki_engine, "run_detection")
        and hasattr(meiki_engine, "_preprocess_for_recognition")
        and hasattr(meiki_engine, "_run_recognition_inference")
    ):
        return list(meiki_engine.run_ocr(bgr_image) or [])

    h_img, w_img = bgr_image.shape[:2]
    text_boxes = meiki_engine.run_detection(bgr_image, det_threshold) or []
    if not text_boxes:
        return []
    if select_boxes_fn is not None and len(text_boxes) > 1:
        filtered = select_boxes_fn(text_boxes, w_img, h_img)
        if filtered:
            text_boxes = filtered

    return _recognize_boxes(meiki_engine, bgr_image, _distinct_detections(text_boxes),
                            rec_threshold, cand_threshold, punct_conf_factor)


def _recognize_boxes(meiki_engine, bgr_image, text_boxes, rec_threshold=.1, cand_threshold=.05,
                     punct_conf_factor=1.0):
    import unicodedata
    import numpy as np

    results: list[dict[str, Any]] = [{"text": "", "chars": [], "is_vertical": False} for _ in range(len(text_boxes))]
    h_indices, v_indices = [], []
    for i, tb in enumerate(text_boxes):
        x1, y1, x2, y2 = tb["bbox"]
        if x2 > x1 and y2 > y1:
            (v_indices if (y2 - y1) > (x2 - x1) else h_indices).append(i)

    max_batch = int(getattr(meiki_engine, "max_batch_size", 8) or 8)
    for indices, is_vertical in ((h_indices, False), (v_indices, True)):
        if not indices:
            continue
        rec_batch, valid_indices, crop_metadata = meiki_engine._preprocess_for_recognition(
            bgr_image, text_boxes, indices, is_vertical
        )
        if rec_batch is None:
            continue

        all_l, all_b, all_s = [], [], []
        for i in range(0, len(rec_batch), max_batch):
            chunk = rec_batch[i:i + max_batch]
            lc, bc, sc = meiki_engine._run_recognition_inference(chunk, is_vertical)
            all_l.append(lc)
            all_b.append(bc)
            all_s.append(sc)
        labels_batch = np.concatenate(all_l, axis=0)
        boxes_batch = np.concatenate(all_b, axis=0)
        scores_batch = np.concatenate(all_s, axis=0)

        candidates_by_idx: dict[int, list[dict[str, Any]]] = {}
        for i, (labels, boxes, scores) in enumerate(zip(labels_batch, boxes_batch, scores_batch)):
            orig_idx = valid_indices[i]
            meta = crop_metadata[i]
            gx1, gy1, gx2, gy2 = meta["orig_bbox"]
            crop_w, crop_h = gx2 - gx1, gy2 - gy1
            candidates_by_idx.setdefault(orig_idx, [])

            for lbl, box, scr in zip(labels, boxes, scores):
                scr_f = float(scr)
                if scr_f < cand_threshold:
                    continue
                char = chr(int(lbl))
                rx1, ry1, rx2, ry2 = box
                if not is_vertical:
                    eff_w = meta["effective_w"]
                    if rx1 >= eff_w:
                        continue
                    rx1, rx2 = min(rx1, eff_w), min(rx2, eff_w)
                    cx1, cx2 = (rx1 / eff_w) * crop_w, (rx2 / eff_w) * crop_w
                    cy1, cy2 = (ry1 / 32.0) * crop_h, (ry2 / 32.0) * crop_h
                    gx1_c, gy1_c = gx1 + int(cx1), gy1 + int(cy1)
                    gx2_c, gy2_c = gx1 + int(cx2), gy1 + int(cy2)
                    interval = (gx1_c, gx2_c)
                else:
                    eff_h = meta["effective_h"]
                    if ry1 >= eff_h:
                        continue
                    ry1, ry2 = min(ry1, eff_h), min(ry2, eff_h)
                    cx1, cx2 = (rx1 / 32.0) * crop_w, (rx2 / 32.0) * crop_w
                    cy1, cy2 = (ry1 / eff_h) * crop_h, (ry2 / eff_h) * crop_h
                    gx1_c, gy1_c = gx1 + int(cx1), gy1 + int(cy1)
                    gx2_c, gy2_c = gx1 + int(cx2), gy1 + int(cy2)
                    if gy2_c <= gy1_c:
                        continue
                    interval = (gy1_c, gy2_c)

                candidates_by_idx[orig_idx].append({
                    "char": char,
                    "bbox": [gx1_c, gy1_c, gx2_c, gy2_c],
                    "conf": scr_f,
                    "interval": interval,
                })

        overlap_threshold = 0.4
        eps = 1e-6
        for orig_idx, candidates in candidates_by_idx.items():
            for cand in candidates:
                if cand["char"] != "\ufffd" and punct_conf_factor != 1.0 and unicodedata.category(cand["char"]).startswith("P"):
                    cand["conf"] *= punct_conf_factor

            # Keep real characters ahead of replacement glyphs during NMS without
            # dropping uncontested '\ufffd' below rec_threshold (needed to trigger manga-ocr fallback).
            candidates.sort(key=lambda c: (c["char"] != "\ufffd", c["conf"]), reverse=True)
            accepted = []
            for cand in candidates:
                if cand["conf"] < rec_threshold:
                    continue
                i1_c, i2_c = cand["interval"]
                len_c = i2_c - i1_c + eps
                is_overlap = False
                for acc in accepted:
                    i1_a, i2_a = acc["interval"]
                    if i1_c >= i2_a or i1_a >= i2_c:
                        continue
                    inter = max(0, min(i2_c, i2_a) - max(i1_c, i1_a))
                    if (inter / min(len_c, i2_a - i1_a + eps)) > overlap_threshold:
                        is_overlap = True
                        break
                if not is_overlap:
                    accepted.append(cand)

            for acc in accepted:
                i1_a, i2_a = acc["interval"]
                len_a = i2_a - i1_a + eps
                alt_map: dict[str, float] = {acc["char"]: acc["conf"]}
                for cand in candidates:
                    i1_c, i2_c = cand["interval"]
                    if i1_c >= i2_a or i1_a >= i2_c:
                        continue
                    inter = max(0, min(i2_c, i2_a) - max(i1_c, i1_a))
                    if (inter / min(len_a, i2_c - i1_c + eps)) > 0.35:
                        ch = cand["char"]
                        if cand["conf"] > alt_map.get(ch, 0.0):
                            alt_map[ch] = cand["conf"]
                acc["top_k"] = sorted(alt_map.items(), key=lambda kv: kv[1], reverse=True)[:3]

            accepted.sort(key=lambda c: c["interval"][0])
            result_chars = [
                {"char": c["char"], "bbox": c["bbox"], "conf": c["conf"], "top_k": c["top_k"]}
                for c in accepted
            ]
            text = "".join(c["char"] for c in result_chars)
            if hasattr(meiki_engine, "_fix_swapped_pairs"):
                text, result_chars = meiki_engine._fix_swapped_pairs(text, result_chars)
            results[orig_idx] = {
                "text": text, "chars": result_chars, "is_vertical": is_vertical,
                "detected_bbox": text_boxes[orig_idx]["bbox"],
            }

    return results


def _ambiguous_vowel_mark(chars, i):
    """Only reconsider a horizontal stroke between kana with visual support for ー."""
    return (0 < i < len(chars) - 1 and chars[i]["char"] in ("一", "―")
            and all(re.fullmatch("[ぁ-ゖァ-ヺ]", chars[j]["char"]) for j in (i-1, i+1))
            and dict(chars[i].get("top_k", [])).get("ー", 0) >= .2)


def recover_clipped_rows(engine, image, lines, allow_corrections=True):
    """Recheck squeezed or clipped horizontal rows without another detector pass."""
    height, width = image.shape[:2]
    requests, targets = [], []
    for i, line in enumerate(lines):
        box = line.get("detected_bbox")
        chars = line.get("chars", [])
        if not box or line.get("is_vertical") or len(chars) < 6:
            continue
        x, y, right, bottom = box
        h = bottom - y
        if h <= 0 or y < height / 2:
            continue
        # The horizontal model fits 30 square glyphs before shrinking the row.
        squeezed = right - x > 30 * h
        quote_gap = (line["text"].startswith(("「", "『"))
                     and chars[1]["bbox"][0] - chars[0]["bbox"][0] > h)
        large = h > height * .08 and right - chars[-1]["bbox"][2] < h * .1
        stroke = allow_corrections and any(_ambiguous_vowel_mark(chars, j) for j in range(len(chars)))
        if not (squeezed or quote_gap or large or stroke):
            continue
        confirm = allow_corrections and (squeezed or stroke)
        dx = round(h * .5) if squeezed or stroke else round(h * .25)
        left = max(0, x - (0 if large else dx))
        end = min(width, right + (h if large else dx))
        # Leave vertical space around thin strokes. Never treat identical
        # pixel crops as independent confirmation after rounding or clipping.
        padding = round(h * .15) if squeezed or stroke else 0
        pads = [padding]
        if confirm:
            pads.append(round(h * (.10 if stroke else .05)))
        start = len(requests)
        for dy in pads:
            crop = [left, max(0, y - dy), end, min(height, bottom + dy)]
            if len(requests) == start or crop != requests[start]["bbox"]:
                requests.append({"bbox": crop})
        targets.append((i, start, len(requests) == start + 2))
    if not requests:
        return lines
    retries = _recognize_boxes(engine, image, requests)
    out = list(lines)
    for i, j, confirm in targets:
        out[i] = _merge_row_evidence(lines[i], retries[j], retries[j+1] if confirm else None)
    return out


def _merge_row_evidence(line, retry, confirmation):
    """Keep original punctuation and coordinates except where new glyphs have evidence."""
    from difflib import SequenceMatcher

    def content(row):
        return [(i, c) for i, c in enumerate(row["chars"]) if c["char"].isalnum() or c["char"] == "―"]

    old, new = content(line), content(retry)
    before = "".join(c["char"] for _, c in old)
    after = "".join(c["char"] for _, c in new)
    if not before or before == after:
        return line
    check = content(confirmation) if confirmation else []
    confirmed = "".join(c["char"] for _, c in check) == after
    changes = [op for op in SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
               if op[0] != "equal"]
    if len(changes) > 2:
        return line
    chars = list(line["chars"])
    for kind, a, b, j, k in reversed(changes):
        if k != j + 1:
            return line
        candidate = new[j][1]
        if candidate["conf"] < .7 or not re.fullmatch("[ぁ-ゖァ-ヺ一-龯ー]", candidate["char"]):
            return line
        if kind == "insert":
            if candidate["char"] == "ー":
                return line
            idx = old[a][0] if a < len(old) else old[-1][0] + 1
            # A new character must occupy a real gap, including a clipped edge.
            x1, _, x2, _ = candidate["bbox"]
            center = (x1+x2)/2
            if idx and center <= chars[idx-1]["bbox"][2]:
                # An opening bracket can absorb part of its neighbor. Require
                # the second pass to resolve both before narrowing the bracket.
                if (idx != 1 or not retry["chars"] or chars[0]["char"] not in ("「", "『")
                        or retry["chars"][0]["char"] != chars[0]["char"]
                        or retry["chars"][0]["bbox"][2] >= center):
                    return line
                chars[0] = retry["chars"][0]
            if idx < len(chars) and center >= chars[idx]["bbox"][0]:
                return line
            chars.insert(idx, candidate)
        elif (kind == "replace" and b == a + 1 and confirmed and check[j][1]["conf"] >= .7
              and old[a][1]["conf"] < .9):
            idx = old[a][0]
            voiced = (after[j] in DAKUTEN_VARIANTS.get(before[a], ())
                      and DIACRITIC_CLASS[before[a]] == 0)
            if not voiced and not (after[j] == "ー" and _ambiguous_vowel_mark(line["chars"], idx)
                                   and candidate["conf"] > old[a][1]["conf"]):
                return line
            chars[idx] = candidate
        else:
            return line
    return dict(line, chars=chars, text="".join(c["char"] for c in chars))


def extract_uncertain_dakuten_positions(
    chars: list[dict[str, Any]],
    margin_threshold: float = 0.70,
    low_conf_threshold: float = 0.85,
) -> list[dict[str, Any]]:
    """Flag character positions where top-K logits or low confidence indicate dakuten ambiguity."""
    flagged = []
    for idx, ch_info in enumerate(chars):
        char = ch_info.get("char") or ch_info.get("text") or ""
        if len(char) != 1 or char not in DAKUTEN_VARIANTS:
            continue
        valid_alts = set(DAKUTEN_VARIANTS[char])
        top_k = ch_info.get("top_k") or ch_info.get("candidates")
        if top_k and len(top_k) >= 2:
            # Expect entries like (char, prob) or {"char": ..., "prob": ...}
            norm_top = []
            for entry in top_k[:3]:
                if isinstance(entry, dict):
                    norm_top.append((str(entry.get("char", "")), float(entry.get("prob", 0.0))))
                elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
                    norm_top.append((str(entry[0]), float(entry[1])))
            if len(norm_top) >= 2:
                p1 = norm_top[0][1]
                alt_probs = [(c, p) for c, p in norm_top[1:] if c in valid_alts]
                if alt_probs:
                    alt_char, p2 = max(alt_probs, key=lambda x: x[1])
                    if (p1 - p2) < margin_threshold:
                        flagged.append({
                            "index": idx,
                            "char": char,
                            "alternatives": [(alt_char, p2)],
                            "p1": p1,
                            "bbox": ch_info.get("bbox"),
                            "source": "top_k_margin",
                        })
                continue

        # Fallback when recognizer only exposes scalar top-1 conf
        conf = float(ch_info.get("conf", 1.0))
        if conf < low_conf_threshold:
            rem = max(1e-4, 1.0 - conf)
            alts = [(a, rem / len(valid_alts)) for a in DAKUTEN_VARIANTS[char]]
            flagged.append({
                "index": idx,
                "char": char,
                "alternatives": alts,
                "p1": conf,
                "bbox": ch_info.get("bbox"),
                "source": "low_conf",
            })
    return flagged


# ─── Track 3 (Approach B + Novel #1 / E5): KenLM Joint Vision-LM Reranker ──


class KenLMJointReranker:
    """Compact KenLM / SQLite Stupid-Backoff LM + OCR logit + Micro-CNN reranker (Track 3 / E5)."""

    def __init__(
        self,
        model_path: str = "",
        tagger: Any = None,
        lm_scorer: Optional[Callable[[str], float]] = None,
        lambda_lm: float = 0.50,
        lambda_pix: float = 0.50,
        auto_threshold: float = 1.5,
        hint_threshold: float = 0.5,
        max_beam: int = 16,
    ):
        self.model_path = model_path
        self.tagger = tagger
        self._lm_scorer = lm_scorer
        self._ngram_lm: Optional[DialogueNgramLM] = None
        self.lambda_lm = lambda_lm
        self.lambda_pix = lambda_pix
        self.auto_threshold = auto_threshold
        self.hint_threshold = hint_threshold
        self.max_beam = max_beam

        if self._lm_scorer is None and model_path and os.path.exists(model_path):
            try:
                lm = DialogueNgramLM(model_path)
                if lm.available:
                    self._ngram_lm = lm
            except Exception:
                self._ngram_lm = None

    @property
    def available(self) -> bool:
        return self._lm_scorer is not None or (self._ngram_lm is not None and self._ngram_lm.available)

    def score_lm(self, text: str) -> float:
        if self._lm_scorer is not None:
            return float(self._lm_scorer(text))
        if self._ngram_lm is None:
            return 0.0
        toks = [w.surface for w in self.tagger(text) if w.surface] if self.tagger is not None else list(text)
        return float(self._ngram_lm.score_tokens(toks))

    def rerank(
        self,
        text: str,
        flagged_positions: list[dict[str, Any]],
        pixel_log_probs: Optional[dict[int, dict[int, float]]] = None,
    ) -> list[CorrectionProposal]:
        if not text or not flagged_positions or not self.available:
            return []

        # Limit beam growth by sorting flagged positions by narrowest visual margin first
        ordered = sorted(flagged_positions, key=lambda x: x["p1"] - x["alternatives"][0][1])[:4]
        base_lm = self.score_lm(text)
        proposals: list[CorrectionProposal] = []

        for pos in ordered:
            idx = pos["index"]
            if idx < 0 or idx >= len(text):
                continue
            orig_ch = text[idx]
            p1 = max(1e-6, float(pos["p1"]))
            pix_orig = 0.0
            if pixel_log_probs and idx in pixel_log_probs:
                pix_orig = pixel_log_probs[idx].get(DIACRITIC_CLASS.get(orig_ch, 0), 0.0)
            orig_total = math.log10(p1) + self.lambda_pix * pix_orig + self.lambda_lm * base_lm

            best_alt = None
            best_delta = 0.0
            for alt_ch, p2 in pos["alternatives"]:
                cand_text = text[:idx] + alt_ch + text[idx + 1:]
                cand_lm = self.score_lm(cand_text)
                pix_alt = 0.0
                if pixel_log_probs and idx in pixel_log_probs:
                    pix_alt = pixel_log_probs[idx].get(DIACRITIC_CLASS.get(alt_ch, 0), 0.0)
                cand_total = math.log10(max(1e-6, float(p2))) + self.lambda_pix * pix_alt + self.lambda_lm * cand_lm
                delta = cand_total - orig_total
                if delta > best_delta:
                    best_delta = delta
                    best_alt = alt_ch

            if best_alt is not None and best_delta >= self.hint_threshold:
                tier = "auto" if best_delta >= self.auto_threshold else "hint"
                proposals.append(CorrectionProposal(
                    start=idx,
                    end=idx + 1,
                    original=orig_ch,
                    replacement=best_alt,
                    tier=tier,
                    reason="kenlm_joint_rerank",
                    score_delta=round(best_delta, 3),
                ))
        return proposals


# ─── Track 4 (Novel #2 / E6a & E6b): Native-Pixel Dakuten Recovery ─────────


def upscale_native_crop_2x(bgr_image: Any, bbox: list[int], pad: int = 4) -> Any:
    """Extract a native-resolution crop, upscale 2x with Lanczos, and apply mild unsharp mask."""
    import cv2
    import numpy as np

    h, w = bgr_image.shape[:2]
    x1 = max(0, int(bbox[0]) - pad)
    y1 = max(0, int(bbox[1]) - pad)
    x2 = min(w, int(bbox[2]) + pad)
    y2 = min(h, int(bbox[3]) + pad)
    if x2 <= x1 or y2 <= y1:
        return bgr_image

    crop = bgr_image[y1:y2, x1:x2]
    up = cv2.resize(crop, (crop.shape[1] * 2, crop.shape[0] * 2), interpolation=cv2.INTER_LANCZOS4)
    blur = cv2.GaussianBlur(up, (0, 0), sigmaX=1.0)
    sharpened = cv2.addWeighted(up, 1.4, blur, -0.4, 0)
    return np.clip(sharpened, 0, 255).astype(np.uint8)


class DakutenMicroCNN:
    """Lightweight ONNX Runtime / NumPy wrapper for 32x32 3-class dakuten micro-CNN (Track 4 / E6b)."""

    def __init__(self, onnx_path: str = ""):
        self.onnx_path = onnx_path
        self._impl = _BaseDakutenMicroCNN(onnx_path) if (onnx_path and os.path.exists(onnx_path)) else None

    @property
    def available(self) -> bool:
        return self._impl is not None and self._impl.available

    def predict_log_probs(self, bgr_image: Any, bbox: list[int], pad: int = 3) -> Optional[dict[int, float]]:
        """Return {0: log_p_none, 1: log_p_dakuten, 2: log_p_handakuten} for a single kana bbox."""
        if not self.available or not bbox or len(bbox) != 4:
            return None
        h, w = bgr_image.shape[:2]
        x1 = max(0, int(bbox[0]) - pad)
        y1 = max(0, int(bbox[1]) - pad)
        x2 = min(w, int(bbox[2]) + pad)
        y2 = min(h, int(bbox[3]) + pad)
        if x2 <= x1 or y2 <= y1:
            return None
        probs = self._impl.predict_probs(bgr_image[y1:y2, x1:x2])
        return {i: math.log10(max(1e-6, float(probs[i]))) for i in range(3)}


def recover_dakuten_2x(
    meiki_engine: Any,
    bgr_image: Any,
    results: list[dict[str, Any]],
    margin_threshold: float = 0.70,
) -> list[dict[str, Any]]:
    """Re-read lines containing dakuten-uncertain chars using 2x Lanczos native crops (E6a)."""
    if not results or not hasattr(meiki_engine, "run_recognition"):
        return results
    updated = []
    for item in results:
        chars = item.get("chars") or []
        flagged = extract_uncertain_dakuten_positions(chars, margin_threshold=margin_threshold)
        if not flagged or item.get("is_vertical"):
            updated.append(item)
            continue
        bounds = _box_bounds(item)
        if not bounds:
            updated.append(item)
            continue
        up_crop = upscale_native_crop_2x(bgr_image, bounds, pad=4)
        try:
            reread = meiki_engine.run_recognition([up_crop]) or []
        except Exception:
            reread = []
        if not reread:
            updated.append(item)
            continue
        new_item = reread[0]
        new_text = new_item.get("text") or ""
        old_text = item.get("text") or ""
        new_chars = new_item.get("chars") or []
        if len(new_text) == len(old_text) and new_text != old_text:
            diffs = [i for i, (oc, nc) in enumerate(zip(old_text, new_text)) if oc != nc]
            valid_dakuten_only = diffs and all(
                new_text[i] in DAKUTEN_VARIANTS.get(old_text[i], ())
                for i in diffs
            )
            if valid_dakuten_only:
                old_sum = sum(float(chars[i].get("conf", 0.0)) for i in diffs if i < len(chars))
                new_sum = sum(float(new_chars[i].get("conf", 0.0)) for i in diffs if i < len(new_chars))
                if new_sum > old_sum:
                    merged_chars = []
                    for idx_c, oc_info in enumerate(chars):
                        nc_char = new_text[idx_c]
                        nc_conf = float(new_chars[idx_c].get("conf", oc_info.get("conf", 0.0))) if idx_c < len(new_chars) else float(oc_info.get("conf", 0.0))
                        merged_chars.append({**oc_info, "char": nc_char, "conf": nc_conf})
                    updated.append({**item, "text": new_text, "chars": merged_chars})
                    continue
        updated.append(item)
    return updated


# ─── Track 5 (Approach C + Novel #3 / E7a & E7b): Faint CLAHE & Vertical ───


def enhance_faint_line_clahe(bgr_image: Any, bbox: Optional[list[int]] = None, pad: int = 6) -> Any:
    """Apply luminance-channel CLAHE to boost faint/low-contrast VN dialogue lines."""
    import cv2

    if bbox and len(bbox) == 4:
        h, w = bgr_image.shape[:2]
        x1 = max(0, int(bbox[0]) - pad)
        y1 = max(0, int(bbox[1]) - pad)
        x2 = min(w, int(bbox[2]) + pad)
        y2 = min(h, int(bbox[3]) + pad)
        target = bgr_image[y1:y2, x1:x2] if (x2 > x1 and y2 > y1) else bgr_image
    else:
        target = bgr_image

    lab = cv2.cvtColor(target, cv2.COLOR_BGR2LAB)
    l_chan, a_chan, b_chan = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
    l_enhanced = clahe.apply(l_chan)
    merged = cv2.merge((l_enhanced, a_chan, b_chan))
    return cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)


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
        bounds = _box_bounds(item)
        if not bounds:
            continue
        bw = max(1, bounds[2] - bounds[0])
        bh = max(1, bounds[3] - bounds[1])
        if (bh / bw) >= aspect_ratio_threshold and len((item.get("text") or "").strip()) >= 2:
            vertical_count += 1
        else:
            horizontal_count += 1
    return vertical_count >= 2 or (vertical_count >= 1 and horizontal_count == 0)


_SENTENCE_END_CHARS = frozenset("」』。！!？?")
_VALID_CLOSING_CHARS = frozenset("」』）)。！!？?…―ー")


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

        # Trim leading/trailing whitespace simultaneously from text and chars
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

        bounds = _box_bounds(item)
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


# ─── Track 7 (Novel #4 / E9): Unified Post-OCR Orchestrator ────────────────


_PARTICLE_KA_NAI_RE = re.compile(r"([\u4e00-\u9fff々]{1,4})か(無い|ない|ある|いる|でき|出来)")


def apply_post_ocr_corrections(
    text: str,
    tagger: Any = None,
    chars: Optional[list[dict[str, Any]]] = None,
    bgr_image: Any = None,
    dictionary_exists: Optional[Callable[[str], bool]] = None,
    kenlm_reranker: Optional[KenLMJointReranker] = None,
    dakuten_cnn: Optional[DakutenMicroCNN] = None,
    enable_mecab_fix: bool = True,
    enable_soft_hints: bool = True,
) -> dict[str, Any]:
    """Run tiered post-OCR correction returning corrected text, applied fixes, and soft hints."""
    if not text:
        return {"text": "", "raw_text": "", "applied_fixes": [], "soft_hints": []}

    proposals: list[CorrectionProposal] = []

    if enable_mecab_fix and tagger is not None:
        corrector = MeCabDakutenCorrector(tagger=tagger, dictionary_exists=dictionary_exists)
        proposals.extend(corrector.propose(text))

    if kenlm_reranker is not None and kenlm_reranker.available:
        flagged = extract_uncertain_dakuten_positions(chars) if chars else []
        flagged_indices = {f["index"] for f in flagged}
        # Also inspect structural Noun + か + 無い/ある/いる slots in declarative sentences
        if "？" not in text and "?" not in text:
            for match in _PARTICLE_KA_NAI_RE.finditer(text):
                ka_pos = match.start(1) + len(match.group(1))
                if ka_pos not in flagged_indices and ka_pos < len(text) and text[ka_pos] == "か":
                    c_info = chars[ka_pos] if (chars and ka_pos < len(chars)) else {}
                    conf = float(c_info.get("conf", 0.80))
                    flagged.append({
                        "index": ka_pos,
                        "char": "か",
                        "alternatives": [("が", max(0.15, 1.0 - conf))],
                        "p1": conf,
                        "bbox": c_info.get("bbox"),
                        "source": "particle_ka_nai",
                    })
                    flagged_indices.add(ka_pos)
        pix_scores: dict[int, dict[int, float]] = {}
        if bgr_image is not None and dakuten_cnn is not None and dakuten_cnn.available:
            for item in flagged:
                if item.get("bbox"):
                    lp = dakuten_cnn.predict_log_probs(bgr_image, item["bbox"])
                    if lp is not None:
                        pix_scores[item["index"]] = lp
        proposals.extend(kenlm_reranker.rerank(text, flagged, pixel_log_probs=pix_scores))

    # Deduplicate overlapping proposals (keep highest score_delta)
    proposals.sort(key=lambda p: (p.start, -p.score_delta))
    non_overlapping: list[CorrectionProposal] = []
    last_end = -1
    for p in proposals:
        if p.start >= last_end:
            non_overlapping.append(p)
            last_end = p.end

    # Apply Tier-1 ("auto") edits; surface Tier-2 ("hint") edits without mutating text
    out_chars = list(text)
    applied_fixes = []
    soft_hints = []
    # Apply right-to-left so character offsets stay valid
    for p in reversed(non_overlapping):
        if p.tier == "auto":
            out_chars[p.start:p.end] = list(p.replacement)
            applied_fixes.append(p.to_dict())
        elif enable_soft_hints and p.tier == "hint":
            soft_hints.append(p.to_dict())

    applied_fixes.reverse()
    soft_hints.reverse()

    return {
        "text": "".join(out_chars),
        "raw_text": text,
        "applied_fixes": applied_fixes,
        "soft_hints": soft_hints,
    }
