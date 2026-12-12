"""Per-listener, bounded local study state. No AI calls during prefetch."""
import asyncio
from collections import Counter, deque
from contextlib import closing
from copy import deepcopy
from difflib import SequenceMatcher
import json
import logging
from pathlib import Path
import sqlite3

log = logging.getLogger(__name__)


def attach_readings(words, spans):
    for part in words:
        word = part["word"]
        reading = spans.get((word.get("start"), word.get("end")))
        if reading:
            word["game_reading"] = reading
        attach_readings(part.get("components", ()), spans)


class LiveStudy:
    def __init__(self, plugin, source):
        self.plugin = plugin
        self.source = source
        self.pending = self.task = self.cached = None
        self.encounters = deque(maxlen=50)
        self.lookups = Counter()
        self.stats = Counter()
        self.regions = Counter()
        self.pair = None
        self.samples = 0
        self.frame = None
        self.preparing = None

    def schedule(self, entry):
        if self.pending:
            self.pending.cancel()
        self.pending = asyncio.get_running_loop().call_later(0.30, self._start, entry)

    def _start(self, entry):
        self.pending = None
        if not self.source.current() or self.source.entry is not entry:
            return
        if self.task and not self.task.done():
            self.schedule(entry)
            return
        if self.cached and self.cached[0] == self._key(entry):
            return
        if len(entry["text"]) <= 512 and not getattr(self.plugin, "engines_loading", False):
            self.preparing = entry
            self.task = asyncio.create_task(self._prepare(entry))

    def _key(self, entry):
        db = Path(self.plugin.data_dir, "custom_dicts.db")
        try:
            stamp = db.stat().st_mtime_ns
        except OSError:
            stamp = 0
        return (entry["id"], entry["text"], self.plugin.config, stamp)

    async def _prepare(self, entry):
        try:
            await self.analyze(entry, prefetch=True)
        except Exception as exc:
            log.warning("Dialogue prefetch unavailable (%s)", type(exc).__name__)

    def stop(self):
        self.source.on_line = None
        if self.pending:
            self.pending.cancel()
        self.cached = self.pair = None

    async def analyze(self, entry, prefetch=False):
        if not prefetch and self.preparing is entry and self.task and not self.task.done():
            await asyncio.shield(self.task)
        key = self._key(entry)
        if self.cached and self.cached[0] == key:
            result = deepcopy(self.cached[1])
        else:
            result = await self.plugin.analyze_text(entry["text"], "", "live")
            if "error" in result:
                return result
            spans = {(s["start"], s["end"]): s["reading"] for s in entry.get("ruby", ())}
            if len(result["words"]) == 1:
                word = result["words"][0]["word"]
                if word["surface"] == entry["text"]:
                    word.setdefault("start", 0)
                    word.setdefault("end", len(entry["text"]))
            attach_readings(result["words"], spans)
            if self.source.entry is entry and len(json.dumps(result, ensure_ascii=False)) < 500_000:
                self.cached = (key, deepcopy(result))
        if self.source.entry is entry:
            terms = {part["word"]["surface"] for part in result["words"] if not part.get("skipped")}
            if not self.encounters or self.encounters[-1][0] != entry["id"]:
                self.encounters.append((entry["id"], terms))
            else:
                self.encounters[-1] = entry["id"], terms
        if prefetch:
            return
        app = self.source.app_id
        previous = self.source.previous(entry["id"], entry["text"])
        result["dialogue"] = {"app_id": app, "id": entry["id"], "speaker": entry.get("speaker", ""),
                              "previous": previous[-1] if previous else "",
                              "source": entry.get("source", "socket"),
                              "mine": bool(self.plugin.config.get("live_mining_context"))}
        mode = self.plugin.config.get("live_reading_mode", "immersion")
        saved = set()
        db = self.plugin.vocab_db_path
        if mode in ("review", "assisted") and db and Path(db).is_file():
            terms = {}
            for part in result["words"]:
                word = part["word"]
                for name in (word["surface"], word.get("base"), word.get("lemma")):
                    if name:
                        terms.setdefault(name, set()).add(word["surface"])
            with closing(sqlite3.connect(db)) as conn:
                keys = list(terms)
                for start in range(0, len(keys), 500):
                    chunk = keys[start:start + 500]
                    placeholders = ",".join("?" for _ in chunk)
                    for row in conn.execute(f"SELECT DISTINCT word FROM vocabulary WHERE word IN ({placeholders})", chunk):
                        saved.update(terms[row[0]])
        for part in result["words"]:
            word = part["word"]
            term = word["surface"]
            count = sum(term in words for _, words in self.encounters)
            word["encounters"] = count
            if mode == "assisted" and term not in saved and (count <= 1 or self.lookups[term] >= 2):
                word["hint"] = "New" if count <= 1 else "Revisit"
            elif mode == "study":
                word["hint"] = f"Seen {count}×" if count else "Study"
            elif mode == "review" and term in saved:
                word["hint"] = "Saved"
        return result

    def learn(self, pair_id):
        if not self.pair or self.pair[0] != pair_id:
            return False
        _, observed, expected, region = self.pair
        self.pair = None
        for op, a, b, c, d in SequenceMatcher(None, observed, expected, autojunk=False).get_opcodes():
            if op == "replace" and b-a == d-c == 1:
                self.stats[f"{observed[a]} → {expected[c]}"] += 1
        self.stats = Counter(dict(self.stats.most_common(64)))
        if region:
            self.regions[tuple(round(region[k]) for k in ("x", "y", "w", "h"))] += 1
            self.regions = Counter(dict(self.regions.most_common(16)))
        self.samples += 1
        return True

    def summary(self):
        return {"samples": self.samples, "confusions": self.stats.most_common(4),
                "region": self.regions.most_common(1)[0][0] if self.regions else None}
