"""Dakuten/handakuten recovery: MeCab span merging, 2x Lanczos re-read, CLAHE, and LM reranking."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import math
import os
import threading
from typing import Any, Callable, Optional

try:
    from backend.ngram_lm import DialogueNgramLM
    from backend.ocr_filters import box_bounds
except ImportError:
    from ngram_lm import DialogueNgramLM
    from ocr_filters import box_bounds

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
DIACRITIC_CLASS: dict[str, int] = {}
for _group in _CONFUSION_GROUPS:
    for _idx, _ch in enumerate(_group):
        DAKUTEN_VARIANTS[_ch] = tuple(c for c in _group if c != _ch)
        DIACRITIC_CLASS[_ch] = _idx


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


def _is_kana_str(s: str) -> bool:
    return bool(s) and all("\u3040" <= ch <= "\u30ff" or ch == "ー" for ch in s)


def _is_hiragana_str(s: str) -> bool:
    return bool(s) and all("\u3040" <= ch <= "\u309f" or ch == "ー" for ch in s)


def _generate_single_dakuten_variants(span: str) -> list[tuple[int, str]]:
    """Return list of (char_offset_in_span, mutated_span) for 1-char dakuten flips."""
    return [
        (i, span[:i] + alt + span[i + 1:])
        for i, ch in enumerate(span)
        for alt in DAKUTEN_VARIANTS.get(ch, ())
    ]


class MeCabDakutenCorrector:
    """Deterministic MeCab span-merging dakuten corrector."""

    MERGE_TARGET_POS = ("動詞", "形容詞", "形状詞", "副詞", "名詞")
    _DISALLOWED_SOURCE_POS = ("助詞", "助動詞", "接尾辞", "補助記号", "記号", "空白")
    _DUMP_TAGGER_LOCK = threading.Lock()
    _DUMP_TAGGER_CACHE: Any = None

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
            cost = getattr(node, "cost", None)
            tokens.append({
                "surface": surface,
                "start": start,
                "end": cursor,
                "pos": pos,
                "lemma": str(lemma),
                "is_unk": bool(getattr(node, "is_unk", False)),
                "cost": float(cost) if cost is not None else None,
            })
        return tokens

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
            if tok["is_unk"] and _is_kana_str(tok["surface"]) and len(tok["surface"]) >= 2:
                best = self._best_single_token_fix(text, tokens, i, i + 1)
                if best is not None:
                    proposals.append(best)
                    i += 1
                    continue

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
        orig_window_tokens: Optional[list[dict[str, Any]]] = None
        orig_cost: Optional[float] = None

        best_proposal: Optional[CorrectionProposal] = None
        best_score = float("-inf")

        for _, mutated_span in _generate_single_dakuten_variants(orig_span):
            mut_tokens = self._tokenize(mutated_span)
            if len(mut_tokens) != 1:
                continue
            merged = mut_tokens[0]
            if merged["is_unk"] or not merged["pos"].startswith(self.MERGE_TARGET_POS) or "固有名詞" in merged["pos"]:
                continue
            if self.dictionary_exists is not None:
                if not (self.dictionary_exists(merged["lemma"]) or self.dictionary_exists(merged["surface"])):
                    continue

            if orig_window_tokens is None:
                orig_window_tokens = self._tokenize(orig_window)
                orig_cost = self._window_cost(orig_window_tokens, orig_window)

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


class KenLMJointReranker:
    """Compact KenLM / SQLite Stupid-Backoff LM + OCR logit + Micro-CNN reranker."""

    def __init__(
        self,
        model_path: str = "",
        tagger: Any = None,
        lm_scorer: Optional[Callable[[str], float]] = None,
        lambda_lm: float = 0.50,
        lambda_pix: float = 0.50,
        auto_threshold: float = 1.5,
        hint_threshold: float = 0.5,
    ):
        self.model_path = model_path
        self.tagger = tagger
        self._lm_scorer = lm_scorer
        self._ngram_lm: Optional[DialogueNgramLM] = None
        self.lambda_lm = lambda_lm
        self.lambda_pix = lambda_pix
        self.auto_threshold = auto_threshold
        self.hint_threshold = hint_threshold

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


def recover_dakuten_2x(
    meiki_engine: Any,
    bgr_image: Any,
    results: list[dict[str, Any]],
    margin_threshold: float = 0.70,
) -> list[dict[str, Any]]:
    """Re-read lines containing dakuten-uncertain chars using 2x Lanczos native crops."""
    if not results or not hasattr(meiki_engine, "run_recognition"):
        return results
    updated = []
    for item in results:
        chars = item.get("chars") or []
        flagged = extract_uncertain_dakuten_positions(chars, margin_threshold=margin_threshold)
        if not flagged or item.get("is_vertical"):
            updated.append(item)
            continue
        bounds = box_bounds(item)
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
