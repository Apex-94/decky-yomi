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

    import unicodedata
    import numpy as np

    h_img, w_img = bgr_image.shape[:2]
    text_boxes = meiki_engine.run_detection(bgr_image, det_threshold) or []
    if not text_boxes:
        return []
    if select_boxes_fn is not None and len(text_boxes) > 1:
        filtered = select_boxes_fn(text_boxes, w_img, h_img)
        if filtered:
            text_boxes = filtered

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
            results[orig_idx] = {"text": text, "chars": result_chars, "is_vertical": is_vertical}

    return results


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
