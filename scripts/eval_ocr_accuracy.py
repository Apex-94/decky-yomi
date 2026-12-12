#!/usr/bin/env python3
"""Evaluate Decky Yomi OCR accuracy, DER, FPRR, P50/P95 latency, and Peak RSS."""
import argparse
import asyncio
from difflib import SequenceMatcher
import json
import os
import re
import sys
import time
import unicodedata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DATA_DIR = os.path.expanduser("~/homebrew/settings/decky-yomi")
JP_CHAR_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff\u4e00-\u9fffー々]")

# Base kana -> all dakuten/handakuten variants in the same voicing family.
_VOICING_FAMILY = {}
for _group in (
    "かが", "きぎ", "くぐ", "けげ", "こご",
    "さざ", "しじ", "すず", "せぜ", "そぞ",
    "ただ", "ちぢ", "つづ", "てで", "とど",
    "はばぱ", "ひびぴ", "ふぶぷ", "へべぺ", "ほぼぽ",
    "ウヴ",
    "カガ", "キギ", "クグ", "ケゲ", "コゴ",
    "サザ", "シジ", "スズ", "セゼ", "ソゾ",
    "タダ", "チヂ", "ツヅ", "テデ", "トド",
    "ハバパ", "ヒビピ", "フブプ", "ヘベペ", "ホボポ",
):
    for _ch in _group:
        _VOICING_FAMILY[_ch] = set(_group)


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"[\s「」『』【】〔〕、。.,!?！？…〜~・:：\-]+", "", text)


def levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def lcs_len(a: str, b: str) -> int:
    if not a or not b:
        return 0
    dp = [0] * (len(b) + 1)
    for ca in a:
        prev = 0
        for j, cb in enumerate(b, 1):
            cur = dp[j]
            dp[j] = prev + 1 if ca == cb else max(dp[j], dp[j - 1])
            prev = cur
    return dp[-1]


def compute_dakuten_errors(expected: str, actual: str) -> tuple[int, int]:
    """Return (dakuten_errors, total_voiced_capable_chars) via sequence alignment."""
    total_capable = sum(1 for c in expected if c in _VOICING_FAMILY)
    if not expected or not actual:
        return 0, total_capable
    errors = 0
    sm = SequenceMatcher(None, expected, actual, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "replace" and (i2 - i1) == (j2 - j1):
            for ec, ac in zip(expected[i1:i2], actual[j1:j2]):
                if ec != ac and ec in _VOICING_FAMILY and ac in _VOICING_FAMILY.get(ec, ()):
                    errors += 1
    return errors, total_capable


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return ordered[idx]


def read_rss_mb() -> float:
    """Read current/peak RSS in MB from Linux /proc/self/status."""
    try:
        with open("/proc/self/status", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024.0
    except OSError:
        pass
    return 0.0


def _setup_plugin(engine: str):
    sys.path.insert(0, ROOT)
    sys.path.insert(0, os.path.join(DEFAULT_DATA_DIR, "py_modules"))
    os.environ.setdefault("HF_HOME", os.path.join(DEFAULT_DATA_DIR, "models"))
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    from main import Plugin
    p = Plugin()
    p.data_dir = DEFAULT_DATA_DIR
    p.config_path = os.path.join(DEFAULT_DATA_DIR, "config.json")
    p._load_config()
    p.config["ocr_engine"] = engine
    return p


async def run_split_ground_truth(p, gt_path: str, engine: str, ocr_mode: str | None = None):
    if ocr_mode:
        p.config["ocr_mode"] = ocr_mode
    rss_before = read_rss_mb()
    await p._init_engines()

    with open(gt_path, encoding="utf-8") as f:
        items = json.load(f)

    char_recalls, word_recalls, norm_accs, latencies = [], [], [], []
    dak_err_total, dak_cap_total = 0, 0
    fixes_total, hints_total = 0, 0

    for item in items:
        img_path = os.path.join(os.path.dirname(gt_path), item["image"])
        expected = item["expected_dialogue"]
        t0 = time.perf_counter()
        raw_ocr, details = await p._read_frame(img_path, with_layout=True)
        analysis = await p.analyze_text(raw_ocr, img_path, details.get("chars")) if raw_ocr and not raw_ocr.startswith("ERROR") else {}
        ocr_ms = (time.perf_counter() - t0) * 1000
        actual = analysis.get("raw_text") or raw_ocr
        fixes_total += len(analysis.get("ocr_fixes") or [])
        hints_total += len(analysis.get("soft_hints") or [])
        latencies.append(ocr_ms)

        exp_norm = normalize_text(expected)
        act_norm = normalize_text(actual)
        char_recall = lcs_len(exp_norm, act_norm) / max(1, len(exp_norm))
        cer = levenshtein(exp_norm, act_norm) / max(1, len(exp_norm))
        norm_acc = max(0.0, 1.0 - cer)
        dak_err, dak_cap = compute_dakuten_errors(exp_norm, act_norm)
        dak_err_total += dak_err
        dak_cap_total += dak_cap

        exp_tokens = [t["surface"] for t in await p.segment_text(expected) if JP_CHAR_RE.search(t["surface"])]
        act_tokens = {t["surface"] for t in await p.segment_text(actual) if JP_CHAR_RE.search(t["surface"])}
        word_recall = sum(1 for tok in exp_tokens if tok in act_tokens) / max(1, len(exp_tokens))

        char_recalls.append(char_recall)
        word_recalls.append(word_recall)
        norm_accs.append(norm_acc)

        print(
            f"{item['image']:36s} [{item.get('style', 'unk'):14s}] "
            f"char={char_recall*100:5.1f}% word={word_recall*100:5.1f}% "
            f"acc={norm_acc*100:5.1f}% dak_err={dak_err} ocr={ocr_ms:5.1f}ms"
        )
        if exp_norm != act_norm:
            print(f"  EXP: {expected}")
            print(f"  ACT: {actual}")

    rss_after = read_rss_mb()
    n = len(items)
    der = (dak_err_total / max(1, dak_cap_total)) * 100.0
    print("-" * 96)
    print(
        f"OVERALL ({engine}, mode={p.config.get('ocr_mode')}, {n} images): "
        f"char_recall={sum(char_recalls)/n*100:.2f}% "
        f"word_recall={sum(word_recalls)/n*100:.2f}% "
        f"norm_acc={sum(norm_accs)/n*100:.2f}% exact={norm_accs.count(1.0)}/{n} "
        f"DER={der:.2f}% ({dak_err_total}/{dak_cap_total}) "
        f"fixes={fixes_total} hints={hints_total} "
        f"P50={percentile(latencies, 50):.1f}ms P95={percentile(latencies, 95):.1f}ms "
        f"RSS={rss_after:.1f}MB (delta={rss_after-rss_before:+.1f}MB)"
    )


async def run_split_b_folder(p, folder: str, engine: str, ocr_mode: str | None = None):
    if ocr_mode:
        p.config["ocr_mode"] = ocr_mode
    rss_before = read_rss_mb()
    await p._init_engines()
    files = sorted(
        f for f in os.listdir(folder)
        if f.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))
    )
    latencies, analyze_latencies = [], []
    non_empty = 0
    total_jp = 0
    for name in files:
        path = os.path.join(folder, name)
        t0 = time.perf_counter()
        text, details = await p._read_frame(path, with_layout=True)
        t1 = time.perf_counter()
        await p.analyze_text(text, path, details.get("chars")) if text and not text.startswith("ERROR") else None
        t2 = time.perf_counter()
        latencies.append((t1 - t0) * 1000)
        analyze_latencies.append((t2 - t1) * 1000)
        if text and not text.startswith("ERROR"):
            non_empty += 1
            total_jp += len(JP_CHAR_RE.findall(text))
    rss_after = read_rss_mb()
    n = len(files)
    print(
        f"SPLIT B ({engine}, mode={p.config.get('ocr_mode')}, {n} images): "
        f"non_empty={non_empty}/{n} jp_chars={total_jp} "
        f"OCR_P50={percentile(latencies, 50):.1f}ms OCR_P95={percentile(latencies, 95):.1f}ms "
        f"AN_P50={percentile(analyze_latencies, 50):.1f}ms "
        f"RSS={rss_after:.1f}MB (delta={rss_after-rss_before:+.1f}MB)"
    )


async def run_split_d_negative(p, neg_path: str):
    await p._init_engines()
    with open(neg_path, encoding="utf-8") as f:
        items = json.load(f)

    total_chars = 0
    wrong_edits = 0
    for item in items:
        src = item["text"]
        total_chars += len(normalize_text(src))
        res = await p.analyze_text(src)
        out = res.get("raw_text", src)
        edits = levenshtein(normalize_text(src), normalize_text(out))
        if edits > 0:
            wrong_edits += edits
            print(f"FPRR HIT [{item['id']}]: {src!r} -> {out!r}")

    fprr = (wrong_edits / max(1, total_chars)) * 100.0
    print(f"SPLIT D ({len(items)} clean sentences, {total_chars} chars): wrong_edits={wrong_edits} FPRR={fprr:.3f}%")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["A", "B", "C", "D"], default="A")
    parser.add_argument("--engine", choices=["meikiocr", "manga_ocr"], default="meikiocr")
    parser.add_argument("--mode", default=None, help="Override ocr_mode (e.g. auto, bottom_30, fullscreen)")
    parser.add_argument("--enable-lm", action="store_true", help="Enable KenLM/SQLite N-gram reranker")
    parser.add_argument("--enable-cnn", action="store_true", help="Enable Dakuten Micro-CNN")
    parser.add_argument("--gt", default=os.path.join(ROOT, "test_images", "ground_truth.json"))
    args = parser.parse_args()

    p = _setup_plugin(args.engine)
    if args.enable_lm:
        p.config["enable_kenlm_rerank"] = True
    if args.enable_cnn:
        p.config["enable_dakuten_cnn"] = True
    if args.split == "A":
        asyncio.run(run_split_ground_truth(p, args.gt, args.engine, args.mode))
    elif args.split == "B":
        asyncio.run(run_split_b_folder(p, os.path.join(ROOT, "test_images"), args.engine, args.mode))
    elif args.split == "C":
        c_path = os.path.join(ROOT, "test_images", "split_c_ground_truth.json")
        if not os.path.exists(c_path):
            print(f"Split C file not found: {c_path}")
            sys.exit(1)
        asyncio.run(run_split_ground_truth(p, c_path, args.engine, args.mode))
    elif args.split == "D":
        d_path = os.path.join(ROOT, "tests", "fixtures", "negative_controls.json")
        asyncio.run(run_split_d_negative(p, d_path))


if __name__ == "__main__":
    main()
