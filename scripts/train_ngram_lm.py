#!/usr/bin/env python3
"""Build a compact pruned 4-gram SQLite Japanese dialogue LM from Tatoeba or text lines."""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DATA_DIR = os.path.expanduser("~/homebrew/settings/decky-yomi")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(DEFAULT_DATA_DIR, "py_modules"))

from backend.model_builder import build_dialogue_ngram_lm


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="/tmp/jpn_sentences.tsv.bz2")
    parser.add_argument("--output", default=os.path.join(DEFAULT_DATA_DIR, "models", "ja_dialogue_lm.db"))
    parser.add_argument("--download", action="store_true", help="Download Tatoeba Japanese sentences if missing")
    parser.add_argument("--limit", type=int, default=220000)
    args = parser.parse_args()

    build_dialogue_ngram_lm(
        args.output,
        corpus_path=args.input,
        download=args.download,
        limit=args.limit,
    )


if __name__ == "__main__":
    main()
