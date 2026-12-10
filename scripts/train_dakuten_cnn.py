#!/usr/bin/env python3
"""Train the tiny synthetic 32x32 Dakuten Micro-CNN (<50 KB .npz) using PyTorch."""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DATA_DIR = os.path.expanduser("~/homebrew/settings/decky-yomi")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(DEFAULT_DATA_DIR, "py_modules"))

from backend.model_builder import build_dakuten_cnn


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", type=int, default=24000)
    parser.add_argument("--epochs", type=int, default=10)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--output", default=os.path.join(DEFAULT_DATA_DIR, "models", "dakuten_cnn.npz"))
    args = parser.parse_args()

    build_dakuten_cnn(
        args.output,
        samples=args.samples,
        epochs=args.epochs,
        threads=args.threads,
    )


if __name__ == "__main__":
    main()
