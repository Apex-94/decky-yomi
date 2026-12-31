import asyncio
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

import main
from backend.grammar import explain_particle, explain_word_grammar


class GrammarTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="decky_yomi_grammar_test_")
        self.addCleanup(lambda: shutil.rmtree(self.tmpdir, ignore_errors=True))
        self.plugin = main.Plugin()
        self.plugin.data_dir = self.tmpdir
        self.plugin.config_path = os.path.join(self.tmpdir, "config.json")
        self.plugin._load_config()

    def use_japanese_engines(self):
        try:
            from fugashi import Tagger
            from jamdict import Jamdict
            dictionary = Jamdict()
            if not dictionary.is_available():
                self.skipTest("Jamdict data unavailable")
            tagger = Tagger()
        except Exception as exc:
            self.skipTest(f"Japanese engines unavailable: {exc}")
        self.enterContext(patch.object(main, "dictionary_engine", dictionary))
        self.enterContext(patch.object(main, "morphological_tagger", tagger))

    def analyze(self, text: str) -> list[dict]:
        return asyncio.run(self.plugin.analyze_text(text))["words"]

    def test_particle_roles_direct_and_skipped_in_sentence(self):
        ga = explain_particle({"surface": "が", "base": "が", "pos": "助詞,格助詞"})
        self.assertIsNotNone(ga)
        self.assertIn("subject", " ".join([ga["summary"], *ga["notes"]]).lower())

        no = explain_particle({"surface": "の", "base": "の", "pos": "助詞,格助詞"})
        self.assertIsNotNone(no)
        self.assertIn("subject", no["notes"][0])

        self.use_japanese_engines()
        words = self.analyze("田中さんが来ます。")
        surfaces = [w["word"]["surface"] for w in words]
        self.assertIn("が", surfaces)
        ga_item = next(w for w in words if w["word"]["surface"] == "が")
        self.assertTrue(ga_item["skipped"])
        self.assertIsNotNone(ga_item.get("grammar"))
        self.assertIn("subject", " ".join([ga_item["grammar"]["summary"], *ga_item["grammar"]["notes"]]).lower())

        masu_item = next(w for w in words if w["word"]["surface"] == "来ます")
        self.assertFalse(masu_item["skipped"])
        self.assertIsNotNone(masu_item.get("grammar"))
        self.assertTrue(any("polite" in n.lower() for n in masu_item["grammar"]["notes"]))

    def test_chau_contraction_positive_and_lookalike_negative(self):
        self.use_japanese_engines()
        words = self.analyze("帰っちゃった")
        grammar = words[0].get("grammar")
        self.assertIsNotNone(grammar)
        self.assertEqual(grammar["steps"][0], "帰る")
        self.assertTrue(any("てしまった" in step for step in grammar["steps"]))
        self.assertEqual(grammar["steps"][-1], "帰っちゃった")
        joined_notes = " ".join(grammar["notes"]).lower()
        self.assertIn("contracts", joined_notes)
        self.assertIn("completion", joined_notes)
        self.assertIn("depends on context", joined_notes)

        for non_contraction in ("おもちゃ", "お兄ちゃん"):
            for item in self.analyze(non_contraction):
                g = item.get("grammar")
                if g:
                    self.assertNotIn("contracts", " ".join(g.get("notes", [])).lower())

    def test_rareru_potential_passive_ambiguity(self):
        self.use_japanese_engines()
        isolated = self.analyze("食べられない")
        g_iso = isolated[0].get("grammar")
        self.assertIsNotNone(g_iso)
        self.assertTrue(g_iso.get("ambiguity"))
        self.assertIn("potential", g_iso["ambiguity"].lower())
        self.assertIn("passive", g_iso["ambiguity"].lower())
        self.assertTrue(any("negative" in n.lower() for n in g_iso["notes"]))

        with_agent = self.analyze("先生に褒められる")
        verb_item = next(w for w in with_agent if "褒め" in w["word"]["surface"])
        self.assertIn("passive", (verb_item.get("grammar") or {}).get("ambiguity", "").lower())

    def test_te_iru_negative_and_past_with_false_positive_guards(self):
        self.use_japanese_engines()
        prog = self.analyze("雨が降っている")
        verb = next(w for w in prog if "降" in w["word"]["surface"])
        self.assertIsNotNone(verb.get("grammar"))
        self.assertTrue(any("ている" in n for n in verb["grammar"]["notes"]))

        # Standalone いる without preceding て/で must not report ている progressive
        standalone = self.analyze("そこにいる")
        iru_item = next(w for w in standalone if w["word"]["surface"] == "いる")
        if iru_item.get("grammar"):
            self.assertFalse(any("ている" in n for n in iru_item["grammar"]["notes"]))

        # Negative verb vs standalone い-adjective ending in ない
        neg = self.analyze("名前を知らない")
        shiranai = next(w for w in neg if "知" in w["word"]["surface"])
        self.assertTrue(any("negative" in n.lower() for n in (shiranai.get("grammar") or {}).get("notes", [])))

        adj_words = self.analyze("危ない")
        self.assertIsNone(adj_words[0].get("grammar"))

        past = explain_word_grammar(
            [
                {"surface": "行っ", "base": "行く", "pos": "動詞,一般"},
                {"surface": "た", "base": "た", "pos": "助動詞"},
            ]
        )
        self.assertIsNotNone(past)
        self.assertEqual(past["summary"], "行く → 行った")
        self.assertIn("Past tense.", past["notes"])


if __name__ == "__main__":
    unittest.main()
