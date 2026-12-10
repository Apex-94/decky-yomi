"""Zero-compile Japanese n-gram language model (KenLM .klm or SQLite Stupid-Backoff)."""
from __future__ import annotations

from collections import OrderedDict
import math
import os
from pathlib import Path
import sqlite3
import threading
from typing import Iterable


class DialogueNgramLM:
    """Fast mmap/SQLite Stupid-Backoff 4-gram LM over MeCab tokens (with optional KenLM)."""

    def __init__(self, model_path: str | Path, alpha: float = 0.4, cache_size: int = 8192):
        self.path = Path(model_path)
        self.alpha = alpha
        self._kenlm = None
        self._conn: sqlite3.Connection | None = None
        self._total_unigrams = 1
        self._cache: OrderedDict[tuple[str, ...], float] = OrderedDict()
        self._cache_size = cache_size
        self._lock = threading.Lock()

        if self.path.exists():
            if self.path.suffix == ".klm":
                try:
                    import kenlm  # type: ignore
                    self._kenlm = kenlm.Model(str(self.path))
                except ImportError:
                    pass
            else:
                self._conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, check_same_thread=False)
                row = self._conn.execute("SELECT value FROM meta WHERE key='total_unigrams'").fetchone()
                if row:
                    self._total_unigrams = max(1, int(row[0]))

    @property
    def available(self) -> bool:
        return self._kenlm is not None or self._conn is not None

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except sqlite3.Error:
                    pass
                self._conn = None

    def __del__(self):
        self.close()

    def _lookup_count(self, gram: str) -> int:
        with self._lock:
            if self._conn is None:
                return 0
            key = (gram,)
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return int(cached)
            row = self._conn.execute("SELECT cnt FROM ngrams WHERE gram = ?", (gram,)).fetchone()
            cnt = int(row[0]) if row else 0
            self._cache[key] = float(cnt)
            if len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
            return cnt

    def _stupid_backoff_log10(self, ctx: tuple[str, ...], word: str) -> float:
        """Compute log10 Stupid-Backoff score for P(word | ctx)."""
        for order in range(len(ctx), 0, -1):
            sub_ctx = ctx[-order:]
            full_key = "\t".join((*sub_ctx, word))
            c_full = self._lookup_count(full_key)
            if c_full > 0:
                c_ctx = self._lookup_count("\t".join(sub_ctx))
                if c_ctx > 0:
                    backoff = math.log10(self.alpha) * (len(ctx) - order)
                    return backoff + math.log10(min(1.0, c_full / c_ctx))
        c_uni = self._lookup_count(word)
        backoff = math.log10(self.alpha) * len(ctx)
        # Smooth unseen unigrams with small floor
        prob = max(c_uni, 0.5) / self._total_unigrams
        return backoff + math.log10(prob)

    def score_tokens(self, tokens: Iterable[str]) -> float:
        """Return total log10 probability of a MeCab-tokenized sequence."""
        toks = [t for t in tokens if t]
        if not toks or not self.available:
            return 0.0
        if self._kenlm is not None:
            return float(self._kenlm.score(" ".join(toks), bos=True, eos=True))

        seq = ["<s>"] + toks + ["</s>"]
        total = 0.0
        for i in range(1, len(seq)):
            ctx = tuple(seq[max(0, i - 3):i])
            total += self._stupid_backoff_log10(ctx, seq[i])
        return total
