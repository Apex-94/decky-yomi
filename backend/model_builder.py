#!/usr/bin/env python3
"""Build post-OCR models (Tatoeba 4-gram SQLite LM & 32x32 Dakuten Micro-CNN)."""
from __future__ import annotations

import argparse
import bz2
from collections import Counter
import glob
import os
from pathlib import Path
import random
import sqlite3
import sys
import time
from typing import Callable
import urllib.request

DEFAULT_DATA_DIR = os.path.expanduser("~/homebrew/settings/decky-yomi")
TATOEBA_URL = "https://downloads.tatoeba.org/exports/per_language/jpn/jpn_sentences.tsv.bz2"
MAX_CORPUS_BYTES = 64 * 1024 * 1024

BASE_CHARS = list("かきくけこさしすせそたちつてとはひふへほカキクケコサシスセソタチツテトハヒフヘホ")
DAKUTEN_CHARS = list("がぎぐげござじずぜぞだぢづでどばびぶべぼガギグゲゴザジズゼゾダヂヅデドバビブベボ")
HANDAKUTEN_CHARS = list("ぱぴぷぺぽパピプペポ")


def find_japanese_fonts() -> list[str]:
    """Return paths to installed Japanese fonts suitable for synthetic kana rendering."""
    paths: list[str] = []
    roots = ("/usr/share/fonts", os.path.expanduser("~/.local/share/fonts"))
    for root in roots:
        if not os.path.isdir(root):
            continue
        for pattern in ("**/Noto*CJK*.ttc", "**/*.ttf", "**/*.otf", "**/*.ttc"):
            for p in glob.glob(os.path.join(root, pattern), recursive=True):
                name = os.path.basename(p).lower()
                if any(tok in name for tok in ("noto", "ipa", "vlgothic", "takao", "mplus", "cjk", "hiragino", "meiryo", "yu")):
                    paths.append(p)
    deduped = sorted(set(paths))
    if deduped:
        return deduped
    fallback = "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc"
    return [fallback] if os.path.exists(fallback) else []


def _render_dakuten_sample(char: str, font_obj, rng: random.Random):
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter

    canvas_sz = rng.choice([28, 32, 40, 48])
    bg_val = rng.randint(10, 240)
    fg_val = rng.randint(200, 255) if bg_val < 120 else rng.randint(0, 60)
    bg = (
        max(0, min(255, bg_val + rng.randint(-15, 15))),
        max(0, min(255, bg_val + rng.randint(-15, 15))),
        max(0, min(255, bg_val + rng.randint(-15, 15))),
    )
    img = Image.new("RGB", (canvas_sz, canvas_sz), bg)
    draw = ImageDraw.Draw(img)

    if rng.random() < 0.5:
        arr = np.array(img, dtype=np.int16)
        arr += rng.randint(-12, 12)
        img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
        draw = ImageDraw.Draw(img)

    ox = rng.randint(1, 5)
    oy = rng.randint(0, 4)
    fg = (fg_val, fg_val, fg_val)
    if rng.random() < 0.55:
        stroke_col = (255 - fg_val, 255 - fg_val, 255 - fg_val)
        draw.text((ox, oy), char, font=font_obj, fill=fg, stroke_width=rng.choice([1, 2]), stroke_fill=stroke_col)
    else:
        if rng.random() < 0.4:
            draw.text((ox + 1, oy + 1), char, font=font_obj, fill=(30, 30, 30))
        draw.text((ox, oy), char, font=font_obj, fill=fg)

    if rng.random() < 0.6:
        down = rng.randint(16, 24)
        img = img.resize((down, down), Image.Resampling.BILINEAR)
    if rng.random() < 0.3:
        img = img.filter(ImageFilter.GaussianBlur(radius=rng.uniform(0.3, 0.8)))

    arr = np.array(img.convert("L").resize((32, 32), Image.Resampling.BICUBIC), dtype=np.float32) / 255.0
    if rng.random() < 0.4:
        arr = np.clip(arr + np.random.normal(0, 0.025, arr.shape).astype(np.float32), 0.0, 1.0)
    border = np.concatenate([arr[0, :], arr[-1, :], arr[:, 0], arr[:, -1]])
    if float(border.mean()) > float(arr.mean()):
        arr = 1.0 - arr
    mn, mx = float(arr.min()), float(arr.max())
    if mx - mn > 1e-4:
        arr = (arr - mn) / (mx - mn)
    return arr[None, :, :]


def build_dakuten_cnn(
    output_path: str | Path,
    samples: int = 24000,
    epochs: int = 10,
    threads: int = 2,
    progress_cb: Callable[[str], None] | None = None,
) -> Path:
    """Train the 32x32 Dakuten Micro-CNN on synthetic kana crops and save atomically as .npz."""
    import numpy as np
    from PIL import ImageFont
    import torch
    import torch.nn as nn
    from torch.utils.data import DataLoader, TensorDataset

    log = progress_cb or (lambda msg: print(msg, flush=True))
    font_paths = find_japanese_fonts()
    fonts = []
    for fp in font_paths[:8]:
        for sz in (20, 24, 28, 32):
            try:
                fonts.append(ImageFont.truetype(fp, sz))
            except Exception:
                pass
    if not fonts:
        raise RuntimeError("No Japanese TrueType/OpenType fonts found under /usr/share/fonts to train Dakuten Micro-CNN.")
    log(f"Using {len(fonts)} font variants across {len(font_paths)} font files")

    rng = random.Random(42)
    t0 = time.perf_counter()
    xs = np.empty((samples, 1, 32, 32), dtype=np.float32)
    ys = np.empty((samples,), dtype=np.int64)
    for i in range(samples):
        cls = i % 3
        if cls == 0:
            ch = rng.choice(BASE_CHARS)
        elif cls == 1:
            ch = rng.choice(DAKUTEN_CHARS)
        else:
            ch = rng.choice(HANDAKUTEN_CHARS)
        xs[i] = _render_dakuten_sample(ch, rng.choice(fonts), rng)
        ys[i] = cls

    idx = np.random.default_rng(42).permutation(samples)
    split = int(samples * 0.9)
    tr_x, tr_y = torch.from_numpy(xs[idx[:split]]), torch.from_numpy(ys[idx[:split]])
    va_x, va_y = torch.from_numpy(xs[idx[split:]]), torch.from_numpy(ys[idx[split:]])

    class Net(nn.Module):
        def __init__(self):
            super().__init__()
            self.c1 = nn.Conv2d(1, 16, 3, padding=1)
            self.c2 = nn.Conv2d(16, 24, 3, padding=1)
            self.c3 = nn.Conv2d(24, 32, 3, padding=1)
            self.pool = nn.MaxPool2d(2)
            self.quad = nn.AdaptiveAvgPool2d((2, 2))
            self.fc = nn.Linear(32 * 4, 3)

        def forward(self, x):
            x = self.pool(torch.relu(self.c1(x)))
            x = self.pool(torch.relu(self.c2(x)))
            x = torch.relu(self.c3(x))
            x = self.quad(x).flatten(1)
            return self.fc(x)

    torch.set_num_threads(max(1, min(4, int(threads))))
    net = Net()
    opt = torch.optim.Adam(net.parameters(), lr=2e-3)
    loss_fn = nn.CrossEntropyLoss()
    loader = DataLoader(TensorDataset(tr_x, tr_y), batch_size=128, shuffle=True)

    for ep in range(1, epochs + 1):
        net.train()
        for bx, by in loader:
            opt.zero_grad()
            loss = loss_fn(net(bx), by)
            loss.backward()
            opt.step()
        net.eval()
        with torch.no_grad():
            acc = (net(va_x).argmax(dim=1) == va_y).float().mean().item()
        log(f"Epoch {ep:2d}/{epochs}: val_acc={acc*100:.2f}%")

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(out_path.name + ".tmp.npz")
    try:
        np.savez_compressed(
            tmp_path,
            c1_w=net.c1.weight.detach().numpy(),
            c1_b=net.c1.bias.detach().numpy(),
            c2_w=net.c2.weight.detach().numpy(),
            c2_b=net.c2.bias.detach().numpy(),
            c3_w=net.c3.weight.detach().numpy(),
            c3_b=net.c3.bias.detach().numpy(),
            fc_w=net.fc.weight.detach().numpy(),
            fc_b=net.fc.bias.detach().numpy(),
        )
        os.replace(tmp_path, out_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    log(f"Saved Dakuten Micro-CNN -> {out_path} ({out_path.stat().st_size/1024:.1f} KB) in {time.perf_counter()-t0:.1f}s")
    return out_path


def iter_sentences(source_path: Path, limit: int | None = None):
    """Yield cleaned Japanese sentences from a Tatoeba TSV(.bz2) or plain text file."""
    opener = bz2.open if source_path.suffix == ".bz2" else open
    count = 0
    with opener(source_path, "rt", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            parts = line.split("\t")
            text = parts[-1].strip() if len(parts) >= 3 else line
            if len(text) < 3:
                continue
            yield text
            count += 1
            if limit and count >= limit:
                break


def _download_tatoeba_corpus(dest_path: Path) -> None:
    try:
        from backend.local_ai import build_ssl_context
    except ImportError:
        from local_ai import build_ssl_context

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dl = dest_path.with_name(dest_path.name + ".part")
    req = urllib.request.Request(TATOEBA_URL, headers={"User-Agent": "DeckyYomiTrainer/1.0"})
    written = 0
    try:
        with urllib.request.urlopen(req, timeout=60, context=build_ssl_context()) as resp, open(tmp_dl, "wb") as out:
            while True:
                chunk = resp.read(128 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > MAX_CORPUS_BYTES:
                    raise ValueError(f"Tatoeba corpus exceeded {MAX_CORPUS_BYTES} byte limit")
                out.write(chunk)
        os.replace(tmp_dl, dest_path)
    finally:
        if tmp_dl.exists():
            tmp_dl.unlink(missing_ok=True)


def build_dialogue_ngram_lm(
    output_path: str | Path,
    corpus_path: str | Path | None = None,
    download: bool = True,
    limit: int = 220000,
    temp_dir: str | Path | None = None,
    cleanup_downloaded: bool = False,
    progress_cb: Callable[[str], None] | None = None,
) -> Path:
    """Build a pruned 4-gram SQLite Stupid-Backoff LM atomically from Tatoeba or local text."""
    import fugashi

    log = progress_cb or (lambda msg: print(msg, flush=True))
    tagger = fugashi.Tagger()

    downloaded_here = False
    if corpus_path:
        src = Path(corpus_path)
    else:
        base_tmp = Path(temp_dir) if temp_dir else Path("/tmp")
        src = base_tmp / "jpn_sentences.tsv.bz2"

    if not src.exists():
        if not download:
            raise FileNotFoundError(f"Corpus not found: {src}")
        log(f"Downloading Tatoeba Japanese sentences -> {src} ...")
        _download_tatoeba_corpus(src)
        downloaded_here = True

    t0 = time.perf_counter()
    counts: Counter[str] = Counter()
    total_unigrams = 0
    n_sents = 0

    try:
        log(f"Tokenizing up to {limit} sentences for 4-gram LM...")
        for sent in iter_sentences(src, limit):
            toks = ["<s>"] + [w.surface for w in tagger(sent) if w.surface] + ["</s>"]
            if len(toks) <= 2:
                continue
            n_sents += 1
            total_unigrams += len(toks) - 1
            for i in range(len(toks)):
                counts[toks[i]] += 1
                if i >= 1:
                    counts[f"{toks[i-1]}\t{toks[i]}"] += 1
                if i >= 2:
                    counts[f"{toks[i-2]}\t{toks[i-1]}\t{toks[i]}"] += 1
                if i >= 3:
                    counts[f"{toks[i-3]}\t{toks[i-2]}\t{toks[i-1]}\t{toks[i]}"] += 1
            if n_sents % 55000 == 0:
                log(f"Tokenized {n_sents}/{limit} sentences...")

        kept = []
        for gram, cnt in counts.items():
            order = gram.count("\t") + 1
            min_cnt = 1 if order == 1 else (2 if order == 2 else (3 if order == 3 else 4))
            if cnt >= min_cnt:
                kept.append((gram, cnt))

        out_path = Path(output_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_db = out_path.with_name(out_path.name + ".tmp")
        if tmp_db.exists():
            tmp_db.unlink()

        try:
            from contextlib import closing
            with closing(sqlite3.connect(tmp_db)) as conn, conn:
                conn.execute("PRAGMA journal_mode=OFF")
                conn.execute("PRAGMA synchronous=OFF")
                conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
                conn.execute("CREATE TABLE ngrams (gram TEXT PRIMARY KEY, cnt INTEGER) WITHOUT ROWID")
                conn.execute("INSERT INTO meta VALUES ('total_unigrams', ?)", (str(total_unigrams),))
                conn.execute("INSERT INTO meta VALUES ('sentences', ?)", (str(n_sents),))
                conn.executemany("INSERT INTO ngrams VALUES (?, ?)", kept)
            os.replace(tmp_db, out_path)
        finally:
            if tmp_db.exists():
                tmp_db.unlink(missing_ok=True)

        size_mb = out_path.stat().st_size / (1024 * 1024)
        log(f"Trained LM on {n_sents} sentences in {time.perf_counter()-t0:.1f}s -> {out_path} ({len(kept)} n-grams, {size_mb:.2f} MB)")
        return out_path
    finally:
        if cleanup_downloaded and downloaded_here and src.exists():
            src.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description="Build Decky Yomi post-OCR models")
    parser.add_argument("--py-modules", default=os.path.join(DEFAULT_DATA_DIR, "py_modules"))
    parser.add_argument("--data-dir", default=DEFAULT_DATA_DIR)
    parser.add_argument("--build", choices=["all", "lm", "cnn"], default="all")
    parser.add_argument("--force", action="store_true", help="Rebuild even if model files already exist")
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--limit", type=int, default=220000)
    parser.add_argument("--samples", type=int, default=24000)
    parser.add_argument("--epochs", type=int, default=10)
    args = parser.parse_args()

    plugin_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if plugin_root not in sys.path:
        sys.path.insert(0, plugin_root)
    if args.py_modules and os.path.isdir(args.py_modules) and args.py_modules not in sys.path:
        sys.path.insert(0, args.py_modules)

    models_dir = Path(args.data_dir) / "models"
    temp_dir = Path(args.data_dir) / "installer-tmp"

    if args.build in ("all", "lm"):
        lm_out = models_dir / "ja_dialogue_lm.db"
        if args.force or args.build == "lm" or not (lm_out.exists() or (models_dir / "ja_dialogue.klm").exists()):
            build_dialogue_ngram_lm(
                lm_out,
                download=True,
                limit=args.limit,
                temp_dir=temp_dir,
                cleanup_downloaded=True,
            )

    if args.build in ("all", "cnn"):
        cnn_out = models_dir / "dakuten_cnn.npz"
        if args.force or args.build == "cnn" or not (cnn_out.exists() or (models_dir / "dakuten_cnn.onnx").exists()):
            build_dakuten_cnn(
                cnn_out,
                samples=args.samples,
                epochs=args.epochs,
                threads=args.threads,
            )


if __name__ == "__main__":
    main()
