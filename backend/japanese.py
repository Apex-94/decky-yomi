"""Sentence-local Japanese dictionary lookup and expression matching."""
from collections import OrderedDict
from contextlib import contextmanager
import json
import logging
import os
import re
import sqlite3
import unicodedata
from weakref import WeakKeyDictionary

try:
    from backend.grammar import explain_word_grammar
except ImportError:
    from grammar import explain_word_grammar


def hiragana(text):
    return "".join(chr(ord(c) - 96) if "ァ" <= c <= "ヶ" else c for c in text)


def glossary_text(node):
    """Extract readable text from a Yomitan definition, including old imported rows."""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(glossary_text(child) for child in node)
    if not isinstance(node, dict):
        return ""
    if node.get("type") == "text":
        return node.get("text", "")
    if node.get("type") == "image" or node.get("tag") == "img":
        return node.get("description") or node.get("alt") or node.get("title") or "[image]"
    tag = node.get("tag")
    content = glossary_text(node.get("content"))
    if tag == "rt":
        return f"({content})"
    if tag in {"br", "li", "div", "p", "tr", "summary"}:
        return content + "\n"
    if tag in {"td", "th"}:
        return content + " "
    return content


class _LRUCache:
    """Bounded in-memory LRU cache for dictionary and kanji lookups."""

    def __init__(self, maxsize=4096):
        self.maxsize = maxsize
        self._data = OrderedDict()

    def get(self, key, default=None):
        if key not in self._data:
            return default
        self._data.move_to_end(key)
        return self._data[key]

    def __contains__(self, key):
        return key in self._data

    def __getitem__(self, key):
        self._data.move_to_end(key)
        return self._data[key]

    def __setitem__(self, key, value):
        if key in self._data:
            self._data.move_to_end(key)
        self._data[key] = value
        if len(self._data) > self.maxsize:
            self._data.popitem(last=False)


_DICT_CACHES = WeakKeyDictionary()
_NON_WEAKREF_DICT_CACHES = _LRUCache(maxsize=16)
_CUSTOM_SCHEMA_CACHE = _LRUCache(maxsize=64)
_CUSTOM_LOOKUP_CACHE = _LRUCache(maxsize=2048)


def _get_dict_caches(dictionary):
    """Return shared (jmdict, kanji) LRU caches scoped to a dictionary instance."""
    if dictionary is None:
        return _LRUCache(), _LRUCache()
    try:
        caches = _DICT_CACHES.get(dictionary)
        if caches is None:
            caches = (_LRUCache(maxsize=10000), _LRUCache(maxsize=10000))
            _DICT_CACHES[dictionary] = caches
        return caches
    except TypeError:
        key = id(dictionary)
        entry = _NON_WEAKREF_DICT_CACHES.get(key)
        if entry is None or entry[0] is not dictionary:
            entry = (dictionary, _LRUCache(maxsize=10000), _LRUCache(maxsize=10000))
            _NON_WEAKREF_DICT_CACHES[key] = entry
        return entry[1], entry[2]


@contextmanager
def custom_dictionaries(path):
    """Reuse one connection, cached schema metadata, and bounded lookup cache per DB state."""
    if not path.exists():
        yield lambda term, limit=None: []
        return

    stat = os.stat(path)
    db_stamp = (str(path), stat.st_ino, stat.st_mtime_ns, stat.st_size)
    conn_holder = [None]
    schema_holder = [_CUSTOM_SCHEMA_CACHE.get(db_stamp)]

    def _ensure_conn_and_schema():
        if conn_holder[0] is None:
            conn_holder[0] = sqlite3.connect(path)
        conn = conn_holder[0]
        if schema_holder[0] is None:
            try:
                tables = [row[0] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'dict_*'"
                ) if row[0].replace("_", "").isalnum()]
            except sqlite3.DatabaseError as error:
                logging.getLogger(__name__).warning("Could not read imported dictionaries: %s", error)
                tables = []
            tables.sort(key=lambda t: (0 if "pixiv" in t.lower() else 1, t))
            specs = []
            for table in tables:
                # Older releases only indexed expressions. Also index their readings.
                try:
                    conn.execute(f"CREATE INDEX IF NOT EXISTS [idx_{table[5:]}_reading] ON [{table}](reading)")
                except sqlite3.OperationalError as error:
                    logging.getLogger(__name__).warning("Reading index unavailable for %s: %s", table, error)
                cols = {row[1] for row in conn.execute(f"PRAGMA table_info([{table}])")}
                tag_col = "tags" if "tags" in cols else "''"
                rule_col = "rules" if "rules" in cols else "''"
                specs.append((table, tag_col, rule_col))
            schema_holder[0] = specs
            _CUSTOM_SCHEMA_CACHE[db_stamp] = specs
        return conn, schema_holder[0]

    def lookup(term, limit=None):
        cache_key = (db_stamp, term, limit)
        cached = _CUSTOM_LOOKUP_CACHE.get(cache_key)
        if cached is not None:
            return [dict(m) for m in cached]

        conn, specs = _ensure_conn_and_schema()
        matches = []
        for table, tag_col, rule_col in specs:
            rows = conn.execute(
                f"SELECT expression, reading, {tag_col}, {rule_col}, glossary, score FROM [{table}] "
                "WHERE expression = ? OR reading = ? ORDER BY (expression = ?) DESC, score DESC LIMIT ?",
                (term, term, term, -1 if limit is None else limit),
            )
            for expression, reading, tags, rules, glossary, score in rows:
                definitions = json.loads(glossary)
                if not isinstance(definitions, list):
                    definitions = [definitions]
                matches.append({
                    "dict": table[5:], "expression": expression, "reading": reading,
                    "tags": tags or "", "rules": rules or "",
                    "glossary": [glossary_text(g).strip() for g in definitions],
                    "score": score,
                })
        _CUSTOM_LOOKUP_CACHE[cache_key] = matches
        return [dict(m) for m in matches]

    try:
        yield lookup
    finally:
        if conn_holder[0] is not None:
            conn_holder[0].close()


POS_HINTS = {
    "助動詞": ("auxiliary verb", "auxiliary adjective", "copula"),
    "助詞": ("particle",), "動詞": ("verb",), "形容詞": ("adjective",),
    "形状詞": ("adjectival nouns", "quasi-adjectives"),
    "連体詞": ("pre-noun adjectival",),
    "名詞": ("noun",), "代名詞": ("pronoun",), "副詞": ("adverb",),
    "感動詞": ("interjection",), "接続詞": ("conjunction",),
    "接尾辞": ("suffix",), "接頭辞": ("prefix",),
}
_POS_HINT_PATTERNS = {
    key: tuple(re.compile(r"\b" + hint + r"\b") for hint in hints)
    for key, hints in POS_HINTS.items()
}


def jmdict_entries(entry, term):
    """Yield legal headword/reading pairs, each with its applicable senses."""
    spellings = [k.text for k in entry.kanji_forms]
    for form in entry.kana_forms:
        compatible = [] if form.nokanji else (form.restr or spellings)
        if term in spellings:
            if term not in compatible:
                continue
            head = term
        elif term == form.text:
            usually_kana = any("word usually written using kana alone" in sense.misc for sense in entry.senses)
            head = term if usually_kana or not compatible else compatible[0]
        else:
            continue

        senses = []
        pos = []
        for sense in entry.senses:
            # An omitted POS inherits the preceding sense's tags.
            pos = sense.pos or pos
            if sense.stagr and form.text not in sense.stagr:
                continue
            if sense.stagk:
                allowed = [head] if head in spellings else compatible
                if not any(k in sense.stagk for k in allowed):
                    continue
            senses.append({"glosses": [str(g) for g in sense.gloss], "pos": list(pos)})
        if senses:
            yield {"kanji": compatible, "kana": [form.text], "headword": head,
                   "reading": form.text, "senses": senses, "id": entry.idseq}


def word_terms(word):
    return list(dict.fromkeys(filter(None, (word.get("base"), word["surface"], word.get("lemma")))))


def span_word(parts):
    last = parts[-1]
    prefix = "".join(p["surface"] for p in parts[:-1])
    prefix_reading = "".join(p["reading"] for p in parts[:-1])
    return {**last, "start": parts[0]["start"], "surface": prefix + last["surface"],
            "base": prefix + last.get("base", last["surface"]), "lemma": prefix + last["lemma"],
            "reading": prefix_reading + last["reading"] if all(p["reading"] for p in parts) else "",
            "base_reading": prefix_reading + last.get("base_reading", "") if all(p["reading"] for p in parts) else ""}


def inflected_reading(base, surface, reading):
    """Transfer an unambiguous kana ending change to a dictionary reading."""
    common = 0
    for a, b in zip(base, surface):
        if a != b:
            break
        common += 1
    removed, added = hiragana(base[common:]), hiragana(surface[common:])
    reading = hiragana(reading)
    if all("ぁ" <= c <= "ゖ" for c in removed + added) and reading.endswith(removed):
        return reading[:len(reading) - len(removed)] + added
    return None


def inflection_end(words, end):
    """Extend a predicate through contiguous auxiliaries and connective て/で."""
    if not words[end - 1]["pos"].startswith(("動詞", "形容詞", "助動詞")):
        return end
    while end < len(words) and words[end - 1]["end"] == words[end]["start"]:
        current, previous = words[end], words[end - 1]
        connective = current["pos"].startswith("助詞,接続助詞") and current["surface"] in ("て", "で")
        helper = (previous["surface"] in ("て", "で") and current["pos"].startswith("動詞,非自立")
                  and current.get("base") in ("いる", "おく", "しまう", "みる", "くる", "いく"))
        if not (current["pos"].startswith("助動詞") or connective or helper):
            break
        end += 1
    return end


class JapaneseLookup:
    def __init__(self, dictionary, custom_lookup, settings):
        self.dictionary = dictionary
        self.custom_lookup = custom_lookup
        self.limit = settings.get("max_results", 5)
        self.show_kanji = settings.get("show_kanji_detail", True)
        self.custom_dict_first = settings.get("custom_dict_priority", True)
        self.dict_priority_order = [str(d) for d in (settings.get("dict_priority_order") or [])]
        self.cache, self.characters = _get_dict_caches(dictionary)
        self._custom_cache = {}
        self.dictionary_error = None

    def candidates(self, term):
        if term not in self.cache:
            entries = []
            is_pattern = term.startswith("id#") or any(c in term for c in "%_@")
            if self.dictionary and not self.dictionary_error and not is_pattern:
                try:
                    matches = self.dictionary.lookup(term, lookup_chars=False, lookup_ne=False).entries
                    entries = [e for e in matches if any(f.text == term for f in (*e.kanji_forms, *e.kana_forms))]
                except (LookupError, RuntimeError) as error:
                    self.dictionary_error = str(error)
                    logging.getLogger(__name__).warning("JMdict unavailable: %s", error)
            self.cache[term] = entries
        if term not in self._custom_cache:
            self._custom_cache[term] = self.custom_lookup(term)
        return self.cache[term], self._custom_cache[term]

    def kanji(self, surface):
        result = []
        if not self.show_kanji or not self.dictionary or self.dictionary_error:
            return result
        for char in dict.fromkeys(surface):
            if not unicodedata.name(char, "").startswith(("CJK UNIFIED IDEOGRAPH", "CJK COMPATIBILITY IDEOGRAPH")):
                continue
            if char not in self.characters:
                try:
                    ch = self.dictionary.get_char(char)
                except LookupError:
                    ch = None
                self.characters[char] = None if not ch else {
                    "character": char, "meanings": ch.meanings(english_only=True),
                    "on_readings": [r.value for g in ch.rm_groups for r in g.on_readings],
                    "kun_readings": [r.value for g in ch.rm_groups for r in g.kun_readings],
                }
            if self.characters[char]:
                result.append(self.characters[char])
        return result

    def _dict_rank(self, dict_id):
        """Return (is_explicitly_ordered, priority_value) for dictionary ranking."""
        if self.dict_priority_order:
            candidates = (dict_id, f"dict_{dict_id}") if not dict_id.startswith("dict_") and dict_id != "jmdict" else (dict_id,)
            for idx, item in enumerate(self.dict_priority_order):
                if item in candidates:
                    return (1, len(self.dict_priority_order) - idx)
        if dict_id == "jmdict":
            return (0, 0)
        if not self.custom_dict_first:
            return (0, 0)
        return (0, 2 if "pixiv" in dict_id.lower() else 1)

    def lookup(self, word):
        reading = hiragana(word.get("base_reading") or word["reading"])
        hint_patterns = _POS_HINT_PATTERNS.get(word["pos"].split(",")[0], ())
        terms = word_terms(word)
        if not terms:
            return {"query": "", "entries": [], "kanji": []}
        ranked = {}
        for index, term in enumerate(terms):
            raw, custom = self.candidates(term)
            for item in raw:
                for entry in jmdict_entries(item, term):
                    tags = {p for sense in entry["senses"] for p in sense["pos"]}
                    pos_match = any(pat.search(tag) for pat in hint_patterns for tag in tags)
                    common_form = any(f.pri for f in item.kana_forms if f.text == entry["reading"])
                    score = (index == 0, hiragana(entry["reading"]) == reading, self._dict_rank("jmdict"), pos_match, -index, common_form)
                    key = ("jmdict", entry["id"], entry["reading"])
                    if key not in ranked or ranked[key][0] < score:
                        ranked[key] = (score, entry, term, "jmdict")
            for cm in custom:
                kana = cm["reading"] or cm["expression"]
                source = "dict:" + cm["dict"]
                key = (source, cm["expression"], kana, tuple(cm["glossary"]))
                if key not in ranked:
                    entry = {
                        "headword": cm["expression"], "reading": kana, "id": None,
                        "kanji": [cm["expression"]], "kana": [kana],
                        "senses": [{"glosses": cm["glossary"], "pos": [source]}],
                    }
                    score = (index == 0, hiragana(kana) == reading, self._dict_rank(cm["dict"]), False, -index, cm["score"] > 0)
                    ranked[key] = (score, entry, term, source)

        matches = sorted(ranked.values(), key=lambda match: match[0], reverse=True)
        entries = []
        # Apply each dictionary's limit only after comparing the matching forms.
        counts = {}
        for _, entry, _, source in matches:
            if counts.get(source, 0) < self.limit:
                entries.append(entry)
                counts[source] = counts.get(source, 0) + 1
        result = {"query": matches[0][2] if matches else terms[0], "entries": entries,
                  "kanji": self.kanji(word["surface"])}
        if not entries and (self.dictionary is None or self.dictionary_error):
            result["error"] = self.dictionary_error or "Dictionary not loaded"
        return result

    @staticmethod
    def _syntactic_allows_phrase(parts, prev_word=None, next_word=None):
        """Preserve UniDic token boundaries when surrounding syntax supports a particle or affix."""
        if len(parts) <= 1:
            return True
        if parts[0]["pos"].startswith("接尾辞") or parts[-1]["pos"].startswith("接頭辞"):
            return False
        if len(parts) == 3 and parts[0]["surface"] == "に" and parts[1].get("base") == "置く" and "置" in parts[1]["surface"]:
            return False
        if not parts[-1]["pos"].startswith("助詞"):
            return True
        if parts[-1]["pos"].startswith("助詞,接続助詞") and not parts[-2]["pos"].startswith(("動詞", "形容詞", "助動詞")):
            return False
        # A pronoun followed by a single syntactic case/topic particle marks a grammatical role
        # unless functioning as a standalone clause-initial marker before punctuation.
        if (
            len(parts) == 2
            and parts[0]["pos"].startswith("代名詞")
            and parts[1]["pos"].startswith(("助詞,格助詞", "助詞,係助詞"))
        ):
            if parts[1]["surface"] in ("は", "が", "を", "へ", "の", "も"):
                return False
            if next_word is None or not next_word["pos"].startswith(("補助記号", "記号")):
                return False
        # A noun preceded by an adnominal modifier is a literal noun + particle phrase.
        if (
            len(parts) == 2
            and parts[0]["pos"].startswith("名詞")
            and prev_word is not None
            and (
                prev_word["pos"].startswith(("連体詞", "形状詞", "形容詞", "動詞", "接頭辞"))
                or (prev_word["pos"].startswith("助動詞") and prev_word["surface"] == "な")
                or (prev_word["pos"].startswith("助詞") and prev_word["surface"] == "の")
            )
        ):
            return False
        return True

    @staticmethod
    def _entry_supports_phrase(parts, term, expected, raw, custom):
        """Require spelling or lexical-phrase evidence when spanning a particle boundary."""
        crosses_particle = len(parts) > 1 and (parts[-1]["pos"].startswith("助詞") or parts[0]["pos"].startswith("助詞"))
        surface_has_kanji = any(
            unicodedata.name(c, "").startswith(("CJK UNIFIED IDEOGRAPH", "CJK COMPATIBILITY IDEOGRAPH"))
            for p in parts for c in p["surface"]
        )
        for item in raw:
            spellings = [k.text for k in item.kanji_forms]
            spelling_match = term in spellings
            readings = [
                r.text for r in item.kana_forms
                if not r.restr or term in r.restr or term == r.text
            ]
            if expected and not any(hiragana(r) == expected for r in readings):
                continue
            if not crosses_particle or spelling_match or (not spellings and not surface_has_kanji):
                return True
            usually_kana = any("word usually written using kana alone" in s.misc for s in item.senses)
            tags = {p.lower() for s in item.senses for p in s.pos}
            is_lexical = any(k in tag for tag in tags for k in ("expressions", "particle", "conjunction"))
            if not surface_has_kanji and usually_kana and (is_lexical or not parts[-1]["pos"].startswith("助詞")):
                return True

        for cm in custom:
            kana = cm["reading"] or cm["expression"]
            if expected and hiragana(kana) != expected:
                continue
            if not crosses_particle or term == cm["expression"] or not cm["reading"]:
                return True
            tags_text = f"{cm.get('tags', '')} {cm.get('rules', '')}".lower()
            if any(k in tags_text for k in ("exp", "prt", "conj")):
                return True
        return False

    def phrase_matches(self, candidate, parts=None, prev_word=None, next_word=None):
        parts = parts or (candidate,)
        if not self._syntactic_allows_phrase(parts, prev_word=prev_word, next_word=next_word):
            return False
        trailing_or_leading_particle = len(parts) > 1 and (
            parts[-1]["pos"].startswith("助詞") or parts[0]["pos"].startswith("助詞")
        )
        expected = hiragana(candidate["base_reading"]) if trailing_or_leading_particle and candidate["base_reading"] else ""
        for term in word_terms(candidate):
            raw, custom = self.candidates(term)
            if not (raw or custom):
                continue
            if self._entry_supports_phrase(parts, term, expected, raw, custom):
                return True
        return False

    def analyze(self, words, skip_particles):
        results = []
        start = 0
        while start < len(words):
            first = words[start]
            lexical_end = start + 1
            end = inflection_end(words, lexical_end)
            best = first
            if not first["pos"].startswith("接尾辞"):
                prev_word = words[start - 1] if start > 0 else None
                # Examine contiguous token spans only, stopping at punctuation or whitespace.
                for stop in range(start + 2, min(len(words), start + 8) + 1):
                    left, right = words[stop - 2:stop]
                    if (left["end"] != right["start"] or
                            any(p["pos"].startswith(("記号", "補助記号", "空白")) for p in (left, right))):
                        break
                    extended = inflection_end(words, stop)
                    if extended < end or (extended == end and end > lexical_end):
                        continue
                    parts = words[start:stop]
                    next_word = words[stop] if stop < len(words) else None
                    candidate = span_word(parts)
                    if self.phrase_matches(candidate, parts=parts, prev_word=prev_word, next_word=next_word):
                        best, lexical_end, end = candidate, stop, extended
            parts = words[start:end]
            skipped = len(parts) == 1 and skip_particles and first["pos"].startswith(("助詞", "記号", "補助記号", "空白"))
            if end > lexical_end:
                best = {**best, "end": parts[-1]["end"], "surface": "".join(w["surface"] for w in parts),
                        "reading": "".join(w["reading"] for w in parts) if all(w["reading"] for w in parts) else ""}
            lookup = None if skipped else self.lookup(best)
            if lexical_end > start + 1 and lookup["entries"]:
                entry = lookup["entries"][0]
                # A known phrase can disambiguate a component reading: お腹が空く
                # reads おなかがすく even if UniDic chose あく for 空く alone.
                if entry["headword"] == best["base"] and hiragana(best["base_reading"]) != hiragana(entry["reading"]):
                    reading = inflected_reading(best["base"], best["surface"], entry["reading"])
                    if reading:
                        best = {**best, "reading": reading}
            item = {"word": best, "skipped": skipped, "lookup": lookup}
            if len(parts) > 1:
                item["components"] = [{"word": w, "skipped": False, "lookup": self.lookup(w)} for w in parts]
            grammar = explain_word_grammar(
                parts,
                prev_word=words[start - 1] if start > 0 else None,
                next_word=words[end] if end < len(words) else None,
            )
            if grammar is not None:
                item["grammar"] = grammar
            results.append(item)
            start = end
        return results
