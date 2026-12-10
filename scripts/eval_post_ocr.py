#!/usr/bin/env python3
"""Ablation & benchmark harness for Decky Yomi post-OCR tracks (E0-E9).

Measures Char Recall, Normalized Accuracy, Dakuten Error Rate (DER),
False-Positive Rewrite Rate (FPRR), P50/P95 latency, and Peak RSS delta.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import resource
import sys
import time
import unicodedata

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_PY_MODULES = Path.home() / "homebrew" / "settings" / "decky-yomi" / "py_modules"
if _PY_MODULES.exists():
    sys.path.insert(0, str(_PY_MODULES))

from backend.post_ocr import (  # noqa: E402
    DAKUTEN_VARIANTS,
    KenLMJointReranker,
    apply_post_ocr_corrections,
)

# Negative-control sentences where 0 characters should be rewritten (FPRR check)
NEGATIVE_CONTROL_SENTENCES = [
    "時間か金が無い。",
    "これは本ですか？",
    "彼はもう帰っちゃった。",
    "静かなところで休む。",
    "どれがいい？",
    "気をつけて。",
    "お腹が空いた。",
    "それについて話す。",
]


def normalize_text(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "")
    return "".join(ch for ch in s if not ch.isspace() and ch not in "。、．，.,!！?？…「」『』()（）")


def char_recall(expected: str, actual: str) -> float:
    exp = normalize_text(expected)
    act = normalize_text(actual)
    if not exp:
        return 1.0
    act_counts: dict[str, int] = {}
    for ch in act:
        act_counts[ch] = act_counts.get(ch, 0) + 1
    matched = 0
    for ch in exp:
        if act_counts.get(ch, 0) > 0:
            matched += 1
            act_counts[ch] -= 1
    return matched / len(exp)


def dakuten_error_rate(expected: str, actual: str) -> float:
    exp = normalize_text(expected)
    act = normalize_text(actual)
    voiced_capable = [c for c in exp if c in DAKUTEN_VARIANTS]
    if not voiced_capable:
        return 0.0
    mismatches = 0
    for e_ch, a_ch in zip(exp, act):
        if e_ch in DAKUTEN_VARIANTS and a_ch != e_ch and a_ch in DAKUTEN_VARIANTS.get(e_ch, ()):
            mismatches += 1
    return mismatches / len(voiced_capable)


def peak_rss_mb() -> float:
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # Linux reports KiB
    return usage / 1024.0


def evaluate_pairs(
    pairs: list[tuple[str, str]],
    tagger=None,
    kenlm_path: str = "",
    enable_mecab_fix: bool = True,
    enable_soft_hints: bool = True,
) -> dict:
    rss_before = peak_rss_mb()
    reranker = KenLMJointReranker(model_path=kenlm_path, tagger=tagger) if kenlm_path else None

    latencies_ms = []
    recalls = []
    norm_matches = 0
    ders = []

    for expected, raw_ocr in pairs:
        t0 = time.perf_counter()
        res = apply_post_ocr_corrections(
            raw_ocr,
            tagger=tagger,
            kenlm_reranker=reranker,
            enable_mecab_fix=enable_mecab_fix,
            enable_soft_hints=enable_soft_hints,
        )
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        pred = res["text"]
        recalls.append(char_recall(expected, pred))
        if normalize_text(expected) == normalize_text(pred):
            norm_matches += 1
        ders.append(dakuten_error_rate(expected, pred))

    # Measure FPRR on negative control set
    neg_total_chars = sum(len(s) for s in NEGATIVE_CONTROL_SENTENCES)
    neg_rewrites = 0
    for clean in NEGATIVE_CONTROL_SENTENCES:
        res = apply_post_ocr_corrections(
            clean,
            tagger=tagger,
            kenlm_reranker=reranker,
            enable_mecab_fix=enable_mecab_fix,
            enable_soft_hints=enable_soft_hints,
        )
        if res["text"] != clean:
            neg_rewrites += sum(1 for a, b in zip(clean, res["text"]) if a != b) + abs(len(clean) - len(res["text"]))

    latencies_ms.sort()
    p50 = latencies_ms[len(latencies_ms) // 2] if latencies_ms else 0.0
    p95 = latencies_ms[min(len(latencies_ms) - 1, int(len(latencies_ms) * 0.95))] if latencies_ms else 0.0

    return {
        "samples": len(pairs),
        "char_recall": round(sum(recalls) / max(1, len(recalls)), 4),
        "norm_accuracy": round(norm_matches / max(1, len(pairs)), 4),
        "dakuten_error_rate": round(sum(ders) / max(1, len(ders)), 4),
        "fprr_negative_control": round(neg_rewrites / max(1, neg_total_chars), 5),
        "p50_ms": round(p50, 3),
        "p95_ms": round(p95, 3),
        "rss_delta_mb": round(max(0.0, peak_rss_mb() - rss_before), 2),
    }


def main():
    parser = argparse.ArgumentParser(description="Evaluate Decky Yomi post-OCR ablation tracks.")
    parser.add_argument("--pairs-json", help="JSON file of [{expected, actual}] OCR outputs")
    parser.add_argument("--kenlm", default="", help="Optional path to .klm KenLM binary")
    parser.add_argument("--no-mecab-fix", action="store_true", help="Disable Track 1 MeCab span-merge")
    args = parser.parse_args()

    tagger = None
    try:
        from fugashi import Tagger
        tagger = Tagger()
    except ImportError:
        print("[WARN] fugashi not installed; running without MeCab tagger.", file=sys.stderr)

    if args.pairs_json and os.path.exists(args.pairs_json):
        rows = json.loads(Path(args.pairs_json).read_text(encoding="utf-8"))
        pairs = [(r["expected"], r["actual"]) for r in rows]
    else:
        pairs = [
            ("木製のウインドベルのようにざわつく。", "木製のウインドベルのようにさわつく。"),
            ("ほらほら、時間が無いんだからっ！はやく勉強教えてよ", "ほらほら、時間か無いんだからっ！はやく勉強教えてよ"),
        ]

    metrics = evaluate_pairs(
        pairs,
        tagger=tagger,
        kenlm_path=args.kenlm,
        enable_mecab_fix=not args.no_mecab_fix,
    )
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
