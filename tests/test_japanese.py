import asyncio
import csv
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import zipfile

import main
from backend.japanese import jmdict_entries


class JapaneseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.plugin = main.Plugin()
        self.plugin.data_dir = directory.name
        self.plugin.config = {"max_results": 5}
        self.plugin.vocab_db_path = str(Path(directory.name, "vocab.db"))
        self.plugin._init_vocab_db()

    def use_japanese_engines(self):
        try:
            from fugashi import Tagger
            from jamdict import Jamdict
            dictionary = Jamdict()
            if not dictionary.is_available():
                self.skipTest("Jamdict data unavailable")
            tagger = Tagger()
        except ImportError:
            self.skipTest("Install Japanese engine packages to run integration tests")
        self.enterContext(patch.object(main, "dictionary_engine", dictionary))
        self.enterContext(patch.object(main, "morphological_tagger", tagger))

    def test_sentences_and_source_offsets(self):
        self.use_japanese_engines()
        async def check():
            for sentence, surface, reading, head, meaning in [
                ("彼はもう帰っちゃった。", "彼", "かれ", "彼", "he"),
                ("彼はもう帰っちゃった。", "帰っちゃった", "かえる", "帰る", "to return"),
                ("気をつけて。", "気をつけて", "きをつける", "気をつける", "to be careful"),
                ("学校に行った。", "行った", "いく", "行く", "to go"),
                ("今日は晴れ。", "今日", "きょう", "今日", "today"),
                ("お腹が空いた。", "お腹が空いた", "おなかがすく", "お腹が空く", "to become hungry"),
            ]:
                with self.subTest(surface=surface):
                    result = await self.plugin.analyze_text(sentence)
                    match = next(w for w in result["words"] if w["word"]["surface"] == surface)
                    word = match["word"]
                    self.assertEqual(sentence[word["start"]:word["end"]], surface)
                    entry = match["lookup"]["entries"][0]
                    self.assertEqual((entry["headword"], entry["reading"]), (head, reading))
                    self.assertIn(meaning, entry["senses"][0]["glosses"])
                    if surface == "お腹が空いた":
                        self.assertEqual(word["reading"], "おなかがすいた")
                    if surface == "行った":
                        self.assertEqual(word["reading"], "イッタ")
                        past = match["components"][-1]["lookup"]["entries"][0]
                        self.assertIn("auxiliary verb", past["senses"][0]["pos"])
                    if surface == "帰っちゃった":
                        self.assertEqual([k["character"] for k in match["lookup"]["kanji"]], ["帰"])
            bridge = (await self.plugin.lookup_word("橋"))["kanji"][0]
            self.assertIn("キョウ", bridge["on_readings"])
            self.assertIn("はし", bridge["kun_readings"])
            self.assertEqual(bridge["meanings"], ["bridge"])
            for sentence in ("気を つけて", "気を。つけて"):
                result = await self.plugin.analyze_text(sentence)
                self.assertFalse(any(w["word"]["surface"] == "気をつけて" for w in result["words"]))
        asyncio.run(check())

    def test_selected_entry_to_exported_tsv(self):
        self.use_japanese_engines()
        root = Path(main.PLUGIN_DIR)
        if not shutil.which("node") or not (root / "node_modules/typescript").exists():
            self.skipTest("Install frontend development dependencies for the card integration test")
        async def check():
            # Existing older card stays readable and exports alongside v0.2.0 single-sense saves
            await self.plugin.save_word("古い", "ふるい", "old; aged", "形容詞", "古い本。", "")
            sentence = "彼は学校に行った。"
            result = await self.plugin.analyze_text(sentence)
            for surface, head, reading, gloss, sense_index in [
                ("行った", "行く", "いく", "to go", 0),
                ("行った", "行く", "いく", "to proceed", 1),
                ("行った", "た", "た", "did", 0),
                ("彼", "彼", "あれ", "that", 0),
            ]:
                request = dict(result=result, surface=surface, headword=head, reading=reading, senseIndex=sense_index)
                payload = subprocess.check_output(["node", str(root / "tests/vocabulary.cjs")],
                                                  input=json.dumps(request), text=True)
                saved_args = json.loads(payload)
                self.assertTrue((await self.plugin.save_word(*saved_args))["saved"])
                with open(await self.plugin.export_vocab_csv(), encoding="utf-8") as stream:
                    rows = list(csv.DictReader(stream, delimiter="\t"))
                row = rows[-1]
                self.assertEqual((row["word"], row["reading"], row["context"]), (head, reading, sentence))
                self.assertEqual(row["meaning"], saved_args[2])
                self.assertEqual(row["pos"], saved_args[3])
                self.assertIn(gloss, row["meaning"])
            self.assertEqual(rows[0]["word"], "古い")
            self.assertEqual(rows[0]["meaning"], "old; aged")
            self.assertEqual(rows[0]["pos"], "形容詞")
        asyncio.run(check())

    def test_yomitan_reading_and_structured_gloss(self):
        plugin = self.plugin
        archive = Path(plugin.data_dir, "dict.zip")
        gloss = {"type": "structured-content", "content": {"tag": "ol", "content": [
            {"tag": "li", "content": "bridge"}, {"tag": "li", "content": ["a ", {"tag": "span", "content": "crossing"}]}]}}
        def write_archive(terms):
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("index.json", '{"title":"fixture","format":3}')
                zf.writestr("term_meta_bank_1.json", "[]")
                if terms:
                    zf.writestr("term_bank_1.json", json.dumps([["橋", "はし", "", "", 0, [gloss], 1, ""]]))
        async def check():
            write_archive(True)
            response = await plugin.import_yomitan_dict(str(archive))
            self.assertTrue(response["imported"])
            self.assertEqual(response["ignored_banks"], ["term_meta"])
            # Old installations have the same glossary JSON but no reading index.
            with sqlite3.connect(Path(plugin.data_dir, "custom_dicts.db")) as db:
                db.execute("DROP INDEX idx_fixture_reading")
            entry = (await plugin.lookup_word("はし"))["entries"][0]
            self.assertEqual(entry["headword"], "橋")
            self.assertEqual(entry["senses"][0]["glosses"], ["bridge\na crossing"])
            write_archive(False)
            self.assertFalse((await plugin.import_yomitan_dict(str(archive)))["imported"])
            self.assertEqual(len(await plugin.lookup_custom_dict("橋")), 1)
        asyncio.run(check())

    def test_restricted_readings_and_senses(self):
        def sense(gloss, spellings=(), readings=(), pos=()):
            return SimpleNamespace(gloss=[gloss], stagk=spellings, stagr=readings, pos=pos, misc=[])
        entry = SimpleNamespace(
            idseq=1, kanji_forms=[SimpleNamespace(text=k) for k in ("開く", "空く")],
            kana_forms=[SimpleNamespace(text="ひらく", restr=["開く"], nokanji=False),
                        SimpleNamespace(text="あく", restr=[], nokanji=False)],
            senses=[sense("open", ["開く"], pos=["verb"]), sense("become vacant", ["空く"], ["あく"])],
        )
        choices = list(jmdict_entries(entry, "空く"))
        self.assertEqual([c["reading"] for c in choices], ["あく"])
        self.assertEqual(choices[0]["senses"], [{"glosses": ["become vacant"], "pos": ["verb"]}])

    def test_phrase_boundaries_false_merges_and_expressions(self):
        self.use_japanese_engines()
        async def check():
            cases = [
                (
                    "田中さんが来ます。",
                    [
                        ("田中", "タナカ", False, None),
                        ("さん", "サン", False, ("さん", "さん")),
                        ("が", "ガ", True, ("が", "が")),
                        ("来ます", "キマス", False, ("来る", "くる")),
                    ],
                ),
                (
                    "それは食べられない。",
                    [
                        ("それ", "ソレ", False, ("それ", "それ")),
                        ("は", "ハ", True, ("は", "は")),
                        ("食べられない", "タベラレナイ", False, ("食べる", "たべる")),
                    ],
                ),
                (
                    "それについて話す。",
                    [
                        ("それ", "ソレ", False, ("それ", "それ")),
                        ("について", "ニツイテ", False, ("について", "について")),
                        ("話す", "ハナス", False, ("話す", "はなす")),
                    ],
                ),
                (
                    "そこに置いて。",
                    [
                        ("そこ", "ソコ", False, ("そこ", "そこ")),
                        ("に", "ニ", True, ("に", "に")),
                        ("置いて", "オイテ", False, ("置く", "おく")),
                    ],
                ),
                (
                    "どれがいい？",
                    [
                        ("どれ", "ドレ", False, ("どれ", "どれ")),
                        ("が", "ガ", True, ("が", "が")),
                        ("いい", "イイ", False, ("いい", "いい")),
                    ],
                ),
                (
                    "佐藤さんにお願いする。",
                    [
                        ("佐藤", "サトウ", False, None),
                        ("さん", "サン", False, ("さん", "さん")),
                        ("に", "ニ", True, ("に", "に")),
                        ("お願い", "オネガイ", False, ("お願い", "おねがい")),
                        ("する", "スル", False, ("する", "する")),
                    ],
                ),
                (
                    "静かなところで休む。",
                    [
                        ("静か", "シズカ", False, ("静か", "しずか")),
                        ("な", "ナ", False, ("だ", "だ")),
                        ("ところ", "トコロ", False, ("ところ", "ところ")),
                        ("で", "デ", True, ("で", "で")),
                        ("休む", "ヤスム", False, ("休む", "やすむ")),
                    ],
                ),
                (
                    "その実は赤い。",
                    [
                        ("その実", "ソノジツ", False, ("その実", "そのじつ")),
                        ("は", "ハ", True, ("は", "は")),
                        ("赤い", "アカイ", False, ("赤い", "あかい")),
                    ],
                ),
                (
                    "気をつけて。",
                    [("気をつけて", "キヲツケテ", False, ("気をつける", "きをつける"))],
                ),
                (
                    "お腹が空いた。",
                    [("お腹が空いた", "おなかがすいた", False, ("お腹が空く", "おなかがすく"))],
                ),
                (
                    "実は知らない。",
                    [
                        ("実は", "ジツハ", False, ("実は", "じつは")),
                        ("知らない", "シラナイ", False, ("知る", "しる")),
                    ],
                ),
            ]
            for skip_particles in (True, False):
                self.plugin.config["skip_particles"] = skip_particles
                for sentence, expected_items in cases:
                    with self.subTest(sentence=sentence, skip_particles=skip_particles):
                        result = await self.plugin.analyze_text(sentence)
                        non_punct = [
                            w for w in result["words"]
                            if not w["word"]["pos"].startswith(("補助記号", "記号", "空白"))
                        ]
                        self.assertEqual(
                            [w["word"]["surface"] for w in non_punct],
                            [item[0] for item in expected_items],
                        )
                        for item, (surface, reading, is_particle, top_entry) in zip(non_punct, expected_items):
                            word = item["word"]
                            self.assertEqual(sentence[word["start"]:word["end"]], surface)
                            self.assertEqual(word["reading"], reading)
                            expected_skipped = skip_particles and is_particle
                            self.assertEqual(item["skipped"], expected_skipped)
                            if expected_skipped:
                                self.assertIsNone(item["lookup"])
                            elif top_entry is None:
                                self.assertEqual(item["lookup"]["entries"], [])
                            else:
                                first = item["lookup"]["entries"][0]
                                self.assertEqual((first["headword"], first["reading"]), top_entry)
        asyncio.run(check())

    def test_custom_term_bank_respects_token_roles(self):
        try:
            from fugashi import Tagger
        except ImportError:
            self.skipTest("Install fugashi to run tokenizer integration test")
        archive = Path(self.plugin.data_dir, "custom_roles.zip")
        terms = [
            ["参賀", "さんが", "n", "", 100, ["imperial palace visit"], 1, ""],
            ["それは", "それは", "adv", "", 100, ["very"], 2, ""],
            ["気をつけて", "きをつけて", "exp", "", 100, ["be careful"], 3, ""],
        ]
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("index.json", '{"title":"roles","format":3}')
            zf.writestr("term_bank_1.json", json.dumps(terms))

        async def check():
            resp = await self.plugin.import_yomitan_dict(str(archive))
            self.assertTrue(resp["imported"])
            with patch.object(main, "dictionary_engine", None), patch.object(main, "morphological_tagger", Tagger()):
                for skip_particles in (True, False):
                    self.plugin.config["skip_particles"] = skip_particles
                    r1 = await self.plugin.analyze_text("田中さんが来ます。")
                    self.assertEqual(
                        [w["word"]["surface"] for w in r1["words"] if not w["word"]["pos"].startswith("補助記号")],
                        ["田中", "さん", "が", "来ます"],
                    )
                    r2 = await self.plugin.analyze_text("それは食べられない。")
                    self.assertEqual(
                        [w["word"]["surface"] for w in r2["words"] if not w["word"]["pos"].startswith("補助記号")],
                        ["それ", "は", "食べられない"],
                    )
                    r3 = await self.plugin.analyze_text("気をつけて。")
                    self.assertEqual(r3["words"][0]["word"]["surface"], "気をつけて")
                    self.assertEqual(r3["words"][0]["lookup"]["entries"][0]["senses"][0]["glosses"], ["be careful"])
        asyncio.run(check())

    def test_staggered_vertical_columns(self):
        def box(text, x, y, vertical=True):
            return {"text": text, "is_vertical": vertical, "chars": [{"bbox": [x, y, x + 16, y + 80]}]}
        boxes = [box("左", 10, 0), box("欄外", 200, 1, False), box("右", 38, 8), box("次", 10, 200)]
        self.assertEqual([b["text"] for b in self.plugin._order_vertical_boxes(boxes)], ["右", "欄外", "左", "次"])

    def test_custom_and_pixiv_dicts_first_priority_by_default(self):
        from backend.japanese import JapaneseLookup
        jmdict = SimpleNamespace(
            lookup=lambda term, lookup_chars=False, lookup_ne=False: SimpleNamespace(
                entries=[SimpleNamespace(
                    idseq=1,
                    kanji_forms=[SimpleNamespace(text="猫")],
                    kana_forms=[SimpleNamespace(text="ねこ", restr=[], pri=True, nokanji=False)],
                    senses=[SimpleNamespace(gloss=["cat"], stagk=[], stagr=[], pos=["noun"], misc=[])],
                )]
            ),
            get_char=lambda char: (_ for _ in ()).throw(LookupError(char)),
        )
        def custom(term):
            if term != "猫":
                return []
            return [
                {"dict": "other_dict", "expression": "猫", "reading": "ねこ", "glossary": ["other"], "score": 0},
                {"dict": "pixiv_full", "expression": "猫", "reading": "ねこ", "glossary": ["pixiv cat"], "score": 0},
            ]
        word = {"surface": "猫", "reading": "ねこ", "base": "猫", "base_reading": "ねこ", "pos": "名詞"}
        first_prio = JapaneseLookup(jmdict, custom, {"custom_dict_priority": True}).lookup(word)
        self.assertEqual(
            [e["senses"][0]["pos"][0] for e in first_prio["entries"]],
            ["dict:pixiv_full", "dict:other_dict", "noun"],
        )
        jmdict_first = JapaneseLookup(jmdict, custom, {"custom_dict_priority": False}).lookup(word)
        self.assertEqual(jmdict_first["entries"][0]["senses"][0]["pos"][0], "noun")

        explicit = JapaneseLookup(
            jmdict,
            custom,
            {"custom_dict_priority": True, "dict_priority_order": ["dict_other_dict", "jmdict", "dict_pixiv_full"]},
        ).lookup(word)
        self.assertEqual(
            [e["senses"][0]["pos"][0] for e in explicit["entries"]],
            ["dict:other_dict", "noun", "dict:pixiv_full"],
        )

    def test_shared_dictionary_cache_across_instances(self):
        from backend.japanese import JapaneseLookup
        calls = {"lookup": 0, "char": 0}

        def fake_lookup(term, lookup_chars=False, lookup_ne=False):
            calls["lookup"] += 1
            return SimpleNamespace(entries=[SimpleNamespace(
                idseq=1,
                kanji_forms=[SimpleNamespace(text="猫")],
                kana_forms=[SimpleNamespace(text="ねこ", restr=[], pri=True, nokanji=False)],
                senses=[SimpleNamespace(gloss=["cat"], stagk=[], stagr=[], pos=["noun"], misc=[])],
            )])

        def fake_get_char(char):
            calls["char"] += 1
            return SimpleNamespace(
                meanings=lambda english_only=True: ["cat"],
                rm_groups=[SimpleNamespace(
                    on_readings=[SimpleNamespace(value="ビョウ")],
                    kun_readings=[SimpleNamespace(value="ねこ")],
                )],
            )

        jmdict = SimpleNamespace(lookup=fake_lookup, get_char=fake_get_char)
        word = {"surface": "猫", "reading": "ねこ", "base": "猫", "base_reading": "ねこ", "pos": "名詞"}

        first = JapaneseLookup(jmdict, lambda t: [], {}).lookup(word)
        second = JapaneseLookup(jmdict, lambda t: [], {}).lookup(word)

        self.assertEqual(calls["lookup"], 1)
        self.assertEqual(calls["char"], 1)
        self.assertEqual(first["entries"][0]["headword"], "猫")
        self.assertEqual(second["kanji"][0]["character"], "猫")

    def test_custom_dictionaries_cache_invalidates_on_db_update(self):
        import json
        import sqlite3
        import tempfile
        from pathlib import Path
        from backend.japanese import custom_dictionaries

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "custom_dicts.db"
            with sqlite3.connect(db_path) as conn:
                conn.execute(
                    "CREATE TABLE dict_test (expression TEXT, reading TEXT, tags TEXT, rules TEXT, glossary TEXT, score INTEGER)"
                )
                conn.execute(
                    "INSERT INTO dict_test VALUES (?, ?, ?, ?, ?, ?)",
                    ("猫", "ねこ", "", "", json.dumps(["first"]), 0),
                )
                conn.commit()

            with custom_dictionaries(db_path) as lookup:
                res1 = lookup("猫")
                res2 = lookup("猫")
            self.assertEqual(res1[0]["glossary"], ["first"])
            self.assertEqual(res2[0]["glossary"], ["first"])

            with sqlite3.connect(db_path) as conn:
                conn.execute("UPDATE dict_test SET glossary = ? WHERE expression = ?", (json.dumps(["updated"]), "猫"))
                conn.commit()

            with custom_dictionaries(db_path) as lookup:
                res3 = lookup("猫")
            self.assertEqual(res3[0]["glossary"], ["updated"])
