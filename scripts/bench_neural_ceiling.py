#!/usr/bin/env python3
"""Track 6 (E8): Optional neural ceiling benchmark (Japanese BERT [MASK] / ByT5-small) vs E5+E6b."""
import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DATA_DIR = os.path.expanduser("~/homebrew/settings/decky-yomi")


def main():
    parser = argparse.ArgumentParser(description="Benchmark optional neural [MASK] ceiling vs KenLM/SQLite LM.")
    parser.add_argument("--bert-model", default="cl-tohoku/bert-base-japanese-v3")
    parser.add_argument("--offline", action="store_true", help="Require locally cached HuggingFace model")
    args = parser.parse_args()

    sys.path.insert(0, ROOT)
    sys.path.insert(0, os.path.join(DEFAULT_DATA_DIR, "py_modules"))
    os.environ.setdefault("HF_HOME", os.path.join(DEFAULT_DATA_DIR, "models"))
    if args.offline:
        os.environ["HF_HUB_OFFLINE"] = "1"

    from backend.ngram_lm import DialogueNgramLM
    import fugashi

    tagger = fugashi.Tagger()
    lm_path = os.path.join(DEFAULT_DATA_DIR, "models", "ja_dialogue_lm.db")
    sqlite_lm = DialogueNgramLM(lm_path)

    cases = [
        ("ほらほら、時間が無いんだからっ！", "ほらほら、時間か無いんだからっ！"),
        ("木製のウインドベルのようにざわつく。", "木製のウインドベルのようにさわつく。"),
        ("時間か金が無いから、今日は諦めよう。", "時間か金が無いから、今日は諦めよう。"),
    ]

    print("=== Lightweight SQLite 4-gram LM (E5) ===")
    for good, bad in cases:
        t0 = time.perf_counter()
        s_good = sqlite_lm.score_tokens([w.surface for w in tagger(good) if w.surface])
        s_bad = sqlite_lm.score_tokens([w.surface for w in tagger(bad) if w.surface])
        ms = (time.perf_counter() - t0) * 1000
        print(f"  delta={s_good - s_bad:+.3f} ({ms:.2f}ms) | {good} vs {bad}")

    print("\n=== Neural Ceiling (BERT [MASK], E8) ===")
    try:
        import torch
        from transformers import AutoModelForMaskedLM, AutoTokenizer

        t0 = time.perf_counter()
        tok = AutoTokenizer.from_pretrained(args.bert_model, local_files_only=args.offline)
        mdl = AutoModelForMaskedLM.from_pretrained(args.bert_model, local_files_only=args.offline)
        mdl.eval()
        print(f"Loaded {args.bert_model} in {(time.perf_counter()-t0):.2f}s")

        for good, bad in [("ほらほら、時間[MASK]無いんだからっ！", ("が", "か"))]:
            inp = tok(good, return_tensors="pt")
            mask_idx = (inp["input_ids"][0] == tok.mask_token_id).nonzero(as_tuple=True)[0].item()
            with torch.no_grad():
                logits = mdl(**inp).logits[0, mask_idx]
                probs = torch.log_softmax(logits, dim=-1)
            scores = {ch: float(probs[tok.convert_tokens_to_ids(ch)]) for ch in bad}
            print("  BERT [MASK] log-probs:", scores)
    except Exception as exc:
        print(f"BERT ceiling skipped (model not cached locally or offline): {exc}")


if __name__ == "__main__":
    main()
