from __future__ import annotations

from dataclasses import asdict, dataclass
import threading
from typing import Any, Callable, Optional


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
