import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

import main
from backend.post_ocr import (
    DialogueROICache,
    KenLMJointReranker,
    MeCabDakutenCorrector,
    apply_post_ocr_corrections,
    enhance_faint_line_clahe,
    extract_uncertain_dakuten_positions,
    filter_hud_and_ui_boxes,
    is_ui_hud_label,
    is_vertical_layout,
    upscale_native_crop_2x,
)


class _FakeNode:
    def __init__(self, surface, pos="名詞,普通名詞", lemma=None, is_unk=False, cost=1000.0):
        self.surface = surface
        self.pos = pos
        self.feature = SimpleNamespace(
            lemma=lemma or surface,
            orthBase=lemma or surface,
            kana=surface,
            kanaBase=surface,
        )
        self.is_unk = is_unk
        self.cost = cost


class _FakeMeCabTagger:
    """Deterministic lightweight MeCab stand-in reproducing UniDic's さわ+つく vs ざわつく split."""

    def __call__(self, text: str):
        mapping = {
            "木製のウインドベルのようにさわつく。": [
                _FakeNode("木製", "名詞,普通名詞", cost=2000),
                _FakeNode("の", "助詞,格助詞", cost=500),
                _FakeNode("ウインドベル", "名詞,普通名詞", cost=2500),
                _FakeNode("のように", "助動詞", cost=800),
                _FakeNode("さわ", "名詞,普通名詞", lemma="沢", cost=4500),
                _FakeNode("つく", "動詞,一般", lemma="吐く", cost=4200),
                _FakeNode("。", "補助記号,句点", cost=100),
            ],
            "のようにさわつく。": [
                _FakeNode("のように", "助動詞", cost=800),
                _FakeNode("さわ", "名詞,普通名詞", lemma="沢", cost=4500),
                _FakeNode("つく", "動詞,一般", lemma="吐く", cost=4200),
                _FakeNode("。", "補助記号,句点", cost=100),
            ],
            "ウインドベルのようにさわつく。": [
                _FakeNode("ウインドベル", "名詞,普通名詞", cost=2500),
                _FakeNode("のように", "助動詞", cost=800),
                _FakeNode("さわ", "名詞,普通名詞", lemma="沢", cost=4500),
                _FakeNode("つく", "動詞,一般", lemma="吐く", cost=4200),
                _FakeNode("。", "補助記号,句点", cost=100),
            ],
            "ざわつく": [_FakeNode("ざわつく", "動詞,一般", lemma="ざわつく", cost=2200)],
            "のようにざわつく。": [
                _FakeNode("のように", "助動詞", cost=800),
                _FakeNode("ざわつく", "動詞,一般", lemma="ざわつく", cost=2200),
                _FakeNode("。", "補助記号,句点", cost=100),
            ],
            "ウインドベルのようにざわつく。": [
                _FakeNode("ウインドベル", "名詞,普通名詞", cost=2500),
                _FakeNode("のように", "助動詞", cost=800),
                _FakeNode("ざわつく", "動詞,一般", lemma="ざわつく", cost=2200),
                _FakeNode("。", "補助記号,句点", cost=100),
            ],
            "時間か金が無い。": [
                _FakeNode("時間", "名詞,普通名詞", cost=1500),
                _FakeNode("か", "助詞,副助詞", cost=600),
                _FakeNode("金", "名詞,普通名詞", cost=1500),
                _FakeNode("が", "助詞,格助詞", cost=500),
                _FakeNode("無い", "形容詞,非自立可能", cost=1200),
                _FakeNode("。", "補助記号,句点", cost=100),
            ],
        }
        if text in mapping:
            return mapping[text]
        # Default: split into individual unknown tokens so random mutations never merge
        return [_FakeNode(ch, "名詞,普通名詞", is_unk=True, cost=9000) for ch in text]


class PostOcrTests(unittest.TestCase):
    def test_e1_hud_and_ui_filter(self):
        self.assertTrue(is_ui_hud_label("Auto"))
        self.assertTrue(is_ui_hud_label("Q.Save"))
        self.assertTrue(is_ui_hud_label("HP 120/120"))
        self.assertTrue(is_ui_hud_label("12,400G"))
        self.assertFalse(is_ui_hud_label("ほらほら、時間が無いんだからっ！"))

        results = [
            {"text": "HP 240/240", "bbox": [1100, 30, 1250, 60]},
            {"text": "Auto", "bbox": [1120, 680, 1200, 705]},
            {"text": "第2章", "bbox": [1080, 100, 1220, 130]},
            {"text": "なので、子供たちの反応も見たいので。", "bbox": [120, 560, 960, 650]},
        ]
        filtered = filter_hud_and_ui_boxes(results, img_w=1280, img_h=720)
        self.assertEqual([r["text"] for r in filtered], ["なので、子供たちの反応も見たいので。"])

    def test_e2_dialogue_roi_cache_auto_locks_changing_region(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = DialogueROICache(Path(tmp, "roi_cache.json"), min_observations=2)
            # Capture 1: static RPG HUD + dialogue line 1
            frame1 = [
                {"text": "第2章 街へ", "bbox": [1050, 80, 1240, 110]},
                {"text": "今日はいい天気ですね。", "bbox": [100, 540, 900, 620]},
            ]
            self.assertIsNone(cache.update_from_capture("123456", frame1, 1280, 720))

            # Capture 2: same static HUD + new dialogue line 2
            frame2 = [
                {"text": "第2章 街へ", "bbox": [1050, 80, 1240, 110]},
                {"text": "そろそろ出発しようか。", "bbox": [100, 545, 920, 630]},
            ]
            roi = cache.update_from_capture("123456", frame2, 1280, 720)
            self.assertIsNotNone(roi)
            self.assertEqual(roi["unit"], "percent")
            self.assertGreater(roi["y"], 60.0)
            self.assertEqual(cache.get_roi("123456"), roi)
            self.assertTrue(cache.reset_roi("123456"))
            self.assertIsNone(cache.get_roi("123456"))

    def test_e3_mecab_span_merge_fixes_sawatsuku_zero_fprr(self):
        tagger = _FakeMeCabTagger()
        corrector = MeCabDakutenCorrector(tagger=tagger)

        proposals = corrector.propose("木製のウインドベルのようにさわつく。")
        self.assertEqual(len(proposals), 1)
        self.assertEqual(proposals[0].original, "さわつく")
        self.assertEqual(proposals[0].replacement, "ざわつく")
        self.assertEqual(proposals[0].tier, "auto")

        # Negative control: valid か particle must not be rewritten
        clean_proposals = corrector.propose("時間か金が無い。")
        self.assertEqual(clean_proposals, [])

    def test_e4_e5_e9_top_k_logit_gating_kenlm_rerank_and_tiered_ux(self):
        sentence = "時間が無い"
        broken = "時間か無い"
        chars = [
            {"char": "時", "conf": 0.99},
            {"char": "間", "conf": 0.99},
            {"char": "か", "conf": 0.58, "top_k": [("か", 0.58), ("が", 0.39)]},
            {"char": "無", "conf": 0.99},
            {"char": "い", "conf": 0.99},
        ]
        flagged = extract_uncertain_dakuten_positions(chars, margin_threshold=0.55)
        self.assertEqual(len(flagged), 1)
        self.assertEqual(flagged[0]["index"], 2)
        self.assertEqual(flagged[0]["alternatives"][0][0], "が")

        # Mock KenLM strongly preferring 時間が無い over 時間か無い
        def mock_lm(s: str) -> float:
            return -5.0 if s == sentence else -14.0

        reranker = KenLMJointReranker(lm_scorer=mock_lm, lambda_lm=0.5, auto_threshold=2.0, hint_threshold=0.5)
        out = apply_post_ocr_corrections(broken, chars=chars, kenlm_reranker=reranker, enable_mecab_fix=False)
        self.assertEqual(out["text"], sentence)
        self.assertEqual(len(out["applied_fixes"]), 1)
        self.assertEqual(out["soft_hints"], [])

        # Borderline margin -> Tier 2 soft_hint without mutating text
        borderline_reranker = KenLMJointReranker(lm_scorer=mock_lm, lambda_lm=0.2, auto_threshold=5.0, hint_threshold=0.5)
        out_hint = apply_post_ocr_corrections(broken, chars=chars, kenlm_reranker=borderline_reranker, enable_mecab_fix=False)
        self.assertEqual(out_hint["text"], broken)
        self.assertEqual(out_hint["applied_fixes"], [])
        self.assertEqual(len(out_hint["soft_hints"]), 1)
        self.assertEqual(out_hint["soft_hints"][0]["replacement"], "が")

    def test_e6a_and_e7a_e7b_image_helpers(self):
        img = np.full((120, 240, 3), 90, dtype=np.uint8)
        up = upscale_native_crop_2x(img, [20, 20, 60, 40], pad=2)
        self.assertEqual(up.shape, (48, 88, 3))

        enhanced = enhance_faint_line_clahe(img)
        self.assertEqual(enhanced.shape, img.shape)

        vert_boxes = [
            {"text": "貴方は一戦で敗北を", "bbox": [500, 40, 532, 340]},
            {"text": "知らないことが自慢", "bbox": [450, 40, 482, 340]},
        ]
        self.assertTrue(is_vertical_layout(vert_boxes))
        horiz_boxes = [{"text": "ほらほら、時間が無いんだからっ！", "bbox": [100, 560, 900, 600]}]
        self.assertFalse(is_vertical_layout(horiz_boxes))

    def test_plugin_analyze_text_applies_mecab_fix(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = main.Plugin()
            plugin.data_dir = tmp
            plugin.config = {"enable_mecab_dakuten_fix": True, "auto_segment": True, "skip_particles": True}
            with patch.object(main, "morphological_tagger", _FakeMeCabTagger()), patch.object(main, "dictionary_engine", None):
                res = asyncio.run(plugin.analyze_text("木製のウインドベルのようにさわつく。"))
                manual = asyncio.run(plugin.analyze_text("木製のウインドベルのようにさわつく。", correct_ocr=False))
            self.assertEqual(manual["raw_text"], "木製のウインドベルのようにさわつく。")
            self.assertEqual(res["raw_text"], "木製のウインドベルのようにざわつく。")
            self.assertEqual(len(res["ocr_fixes"]), 1)
            self.assertEqual(res["ocr_fixes"][0]["replacement"], "ざわつく")

    def test_pre_nms_topk_and_ui_concat_filter(self):
        from backend.post_ocr import run_meiki_with_topk

        class _FakeBoxMeiki:
            max_batch_size = 8

            def run_detection(self, bgr, det_threshold=0.5):
                return [{"bbox": [0, 0, 100, 32]}]

            def _preprocess_for_recognition(self, bgr, tbs, indices, is_vertical):
                return np.zeros((1, 3, 32, 960), dtype=np.float32), indices, [{"orig_bbox": [0, 0, 100, 32], "effective_w": 100, "effective_h": 32}]

            def _run_recognition_inference(self, chunk, is_vertical):
                labels = np.array([[ord("か"), ord("が"), ord("無")]])
                boxes = np.array([[[10, 0, 40, 32], [10, 0, 40, 32], [45, 0, 80, 32]]], dtype=np.float32)
                scores = np.array([[0.80, 0.18, 0.99]], dtype=np.float32)
                return labels, boxes, scores

        res = run_meiki_with_topk(_FakeBoxMeiki(), np.zeros((40, 120, 3), dtype=np.uint8))
        self.assertEqual(res[0]["text"], "か無")
        self.assertEqual([c[0] for c in res[0]["chars"][0]["top_k"]], ["か", "が"])

        self.assertTrue(is_ui_hud_label("LバックログRスキップSTARTシステムメニューオートモード切替"))
        self.assertTrue(is_ui_hud_label("Esc オプション Tab 法廷記録"))

    def test_sqlite_ngram_lm_and_dakuten_cnn_npz(self):
        import sqlite3
        from backend.ngram_lm import DialogueNgramLM

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp, "lm.db")
            with sqlite3.connect(db_path) as conn:
                conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
                conn.execute("CREATE TABLE ngrams (gram TEXT PRIMARY KEY, cnt INTEGER) WITHOUT ROWID")
                conn.execute("INSERT INTO meta VALUES ('total_unigrams', '1000')")
                rows = [
                    ("時間", 50), ("が", 100), ("か", 40), ("無い", 60),
                    ("時間\tが", 40), ("時間\tか", 1), ("時間\tが\t無い", 35),
                ]
                conn.executemany("INSERT INTO ngrams VALUES (?, ?)", rows)
                conn.commit()

            lm = DialogueNgramLM(db_path)
            self.assertTrue(lm.available)
            s_ga = lm.score_tokens(["時間", "が", "無い"])
            s_ka = lm.score_tokens(["時間", "か", "無い"])
            self.assertGreater(s_ga, s_ka)

            def fake_tagger(text):
                if text == "時間が無い":
                    return [_FakeNode("時間"), _FakeNode("が"), _FakeNode("無い")]
                if text == "時間か無い":
                    return [_FakeNode("時間"), _FakeNode("か"), _FakeNode("無い")]
                return [_FakeNode(c) for c in text]

            reranker = KenLMJointReranker(
                model_path=str(db_path),
                tagger=fake_tagger,
                lambda_lm=0.8,
                auto_threshold=0.5,
                hint_threshold=0.2,
            )
            self.assertTrue(reranker.available)
            out = apply_post_ocr_corrections("時間か無い", kenlm_reranker=reranker, enable_mecab_fix=False)
            self.assertEqual(out["text"], "時間が無い")
            lm.close()

    def test_dakuten_micro_cnn_npz_inference(self):
        from backend.post_ocr import DakutenMicroCNN

        with tempfile.TemporaryDirectory() as tmp:
            npz_path = Path(tmp, "tiny.npz")
            np.savez(
                npz_path,
                c1_w=np.zeros((16, 1, 3, 3), dtype=np.float32),
                c1_b=np.zeros((16,), dtype=np.float32),
                c2_w=np.zeros((24, 16, 3, 3), dtype=np.float32),
                c2_b=np.zeros((24,), dtype=np.float32),
                c3_w=np.zeros((32, 24, 3, 3), dtype=np.float32),
                c3_b=np.zeros((32,), dtype=np.float32),
                fc_w=np.zeros((3, 128), dtype=np.float32),
                fc_b=np.array([0.0, 2.0, -1.0], dtype=np.float32),
            )
            cnn = DakutenMicroCNN(str(npz_path))
            self.assertTrue(cnn.available)
            img = np.zeros((40, 40, 3), dtype=np.uint8)
            lp = cnn.predict_log_probs(img, [4, 4, 36, 36])
            self.assertIsNotNone(lp)
            self.assertGreater(lp[1], lp[0])
            self.assertGreater(lp[1], lp[2])

    def test_pr9_review_fixes_cursor_trim_nameplate_join_and_hud_bars(self):
        from backend.post_ocr import (
            DakutenMicroCNN,
            join_ocr_lines_with_chars,
            strip_trailing_cursor_artifact,
        )
        # 1. Trailing low-confidence page-advance cursor icons trimmed; valid closing quote kept
        res = [
            {
                "text": "「してないかな?」・",
                "chars": [{"char": c, "conf": 0.92 if i < 9 else 0.36} for i, c in enumerate("「してないかな?」・")],
            },
            {
                "text": "た。コ",
                "chars": [{"char": c, "conf": 0.90 if i < 2 else 0.31} for i, c in enumerate("た。コ")],
            },
            {
                "text": "終わった。」",
                "chars": [{"char": c, "conf": 0.90 if i < 5 else 0.40} for i, c in enumerate("終わった。」")],
            },
        ]
        trimmed = strip_trailing_cursor_artifact(res)
        self.assertEqual([r["text"] for r in trimmed], ["「してないかな?」", "た。", "終わった。」"])
        for r in trimmed:
            self.assertEqual(len(r["text"]), len(r["chars"]))

        # 2. Speaker nameplate separated from non-bracketed dialogue while keeping len(text)==len(chars)
        boxes = [
            {"text": " 少女 ", "bbox": [244, 377, 289, 395], "chars": [{"char": c, "conf": 0.95} for c in " 少女 "]},
            {"text": "何の断りもなく", "bbox": [260, 417, 697, 437], "chars": [{"char": c, "conf": 0.94} for c in "何の断りもなく"]},
        ]
        joined, chars = join_ocr_lines_with_chars(boxes)
        self.assertEqual(joined, "少女 何の断りもなく")
        self.assertEqual(len(joined), len(chars))
        self.assertEqual("".join(c["char"] for c in chars), joined)

        # 3. Bottom-edge VN toolbar & Evenicle right-side small-font HUD suppressed
        planetarian_boxes = [
            {"text": "人はすべての問題をかならず解決し、星の世界を", "bbox": [99, 472, 717, 493], "chars": [{"bbox": [99, 472, 120, 493]}]},
            {"text": "かけめぐることでしょう」", "bbox": [100, 502, 325, 521], "chars": [{"bbox": [100, 502, 120, 521]}]},
            {"text": "アページ順送り", "bbox": [199, 575, 265, 586], "chars": [{"bbox": [199, 575, 210, 586]}]},
            {"text": "しおりをはさむ", "bbox": [422, 575, 488, 586], "chars": [{"bbox": [422, 575, 433, 586]}]},
            {"text": "文字領域の消去", "bbox": [308, 576, 377, 586], "chars": [{"bbox": [308, 576, 318, 586]}]},
        ]
        kept = filter_hud_and_ui_boxes(planetarian_boxes, img_w=800, img_h=600)
        self.assertEqual(len(kept), 2)

        utawarerumono_boxes = [
            {"text": "少女", "bbox": [244, 377, 289, 395], "chars": [{"bbox": [244, 377, 262, 395]}]},
            {"text": "何の断りもなく乙女の尻尾を握りしめるなんて", "bbox": [260, 417, 697, 437], "chars": [{"bbox": [260, 417, 280, 437]}]},
            {"text": "システムメニュ・", "bbox": [601, 522, 664, 536], "chars": [{"bbox": [601, 522, 615, 536]}]},
        ]
        kept_u = filter_hud_and_ui_boxes(utawarerumono_boxes, img_w=960, img_h=544)
        self.assertEqual([k["text"] for k in kept_u], ["少女", "何の断りもなく乙女の尻尾を握りしめるなんて"])

        # 4. DakutenMicroCNN.predict_log_probs returns base-10 log probs matching KenLMJointReranker
        with tempfile.TemporaryDirectory() as tmp:
            npz_path = Path(tmp, "dakuten_cnn.npz")
            np.savez(
                npz_path,
                c1_w=np.zeros((4, 1, 3, 3), dtype=np.float32), c1_b=np.zeros(4, dtype=np.float32),
                c2_w=np.zeros((4, 4, 3, 3), dtype=np.float32), c2_b=np.zeros(4, dtype=np.float32),
                c3_w=np.zeros((4, 4, 3, 3), dtype=np.float32), c3_b=np.zeros(4, dtype=np.float32),
                fc_w=np.zeros((3, 4), dtype=np.float32), fc_b=np.array([0.0, 0.0, 0.0], dtype=np.float32),
            )
            cnn = DakutenMicroCNN(str(npz_path))
            lp = cnn.predict_log_probs(np.zeros((40, 40, 3), dtype=np.uint8), [4, 4, 36, 36])
            self.assertAlmostEqual(lp[0], np.log10(1.0 / 3.0), places=4)

    def test_pr9_second_pass_review_fixes(self):
        from backend.post_ocr import join_ocr_lines_with_chars, run_meiki_with_topk

        # 1. Lone \ufffd survives rec_threshold (so main.py triggers manga-ocr fallback),
        #    while an overlapping real character still beats \ufffd in NMS.
        class _FakeReplacementMeiki:
            max_batch_size = 8

            def run_detection(self, bgr, det_threshold=0.5):
                return [{"bbox": [0, 0, 120, 32]}]

            def _preprocess_for_recognition(self, bgr, tbs, indices, is_vertical):
                return np.zeros((1, 3, 32, 960), dtype=np.float32), indices, [{"orig_bbox": [0, 0, 120, 32], "effective_w": 120, "effective_h": 32}]

            def _run_recognition_inference(self, chunk, is_vertical):
                # Slot 1: contested \ufffd (0.90) vs real 'あ' (0.40) -> 'あ' wins
                # Slot 2: uncontested \ufffd (0.55) -> survives above rec_threshold=0.1
                labels = np.array([[0xFFFD, ord("あ"), 0xFFFD]])
                boxes = np.array([[[10, 0, 40, 32], [10, 0, 40, 32], [50, 0, 80, 32]]], dtype=np.float32)
                scores = np.array([[0.90, 0.40, 0.55]], dtype=np.float32)
                return labels, boxes, scores

        res = run_meiki_with_topk(_FakeReplacementMeiki(), np.zeros((40, 140, 3), dtype=np.uint8), rec_threshold=0.1)
        self.assertEqual(res[0]["text"], "あ\ufffd")

        # 2. Short wrapped dialogue starting with 「 must NOT get a mid-sentence space,
        #    while 【speaker】 nameplate above non-bracketed dialogue still does.
        wrapped_quote = [
            {"text": "「そうだね", "bbox": [100, 400, 260, 425], "chars": [{"char": c, "conf": 0.95} for c in "「そうだね"]},
            {"text": "行こうか」", "bbox": [100, 430, 260, 455], "chars": [{"char": c, "conf": 0.95} for c in "行こうか」"]},
        ]
        joined_q, chars_q = join_ocr_lines_with_chars(wrapped_quote)
        self.assertEqual(joined_q, "「そうだね行こうか」")
        self.assertEqual(len(joined_q), len(chars_q))

        bracket_speaker = [
            {"text": "【和菜】", "bbox": [100, 380, 220, 405], "chars": [{"char": c, "conf": 0.95} for c in "【和菜】"]},
            {"text": "はいっ！", "bbox": [100, 415, 220, 440], "chars": [{"char": c, "conf": 0.95} for c in "はいっ！"]},
        ]
        joined_s, chars_s = join_ocr_lines_with_chars(bracket_speaker)
        self.assertEqual(joined_s, "【和菜】 はいっ！")
        self.assertEqual(len(joined_s), len(chars_s))

        # 3. Real dialogue mentioning しおり must not be flagged as HUD, while full bookmark labels are.
        self.assertFalse(is_ui_hud_label("しおりから聞いた"))
        self.assertTrue(is_ui_hud_label("しおりから再開"))
        self.assertTrue(is_ui_hud_label("しおりから読む"))

    def test_post_ocr_models_setup_status_and_builder(self):
        from backend.model_builder import build_dakuten_cnn, build_dialogue_ngram_lm
        from backend.ngram_lm import DialogueNgramLM
        from backend.post_ocr import DakutenMicroCNN

        with tempfile.TemporaryDirectory() as tmp:
            plugin = main.Plugin()
            plugin.data_dir = tmp
            plugin.py_modules_dir = str(Path(tmp, "py_modules"))
            plugin.config = {"kenlm_model_path": "", "dakuten_cnn_model_path": ""}
            plugin.install_state = {
                "status": "idle", "component": None, "current_step": "",
                "percent": 0, "logs": [], "error": None,
            }

            async def _check():
                # 1. Missing dependencies -> start_install("post_ocr_models") fails cleanly
                with patch.object(plugin, "_is_module_available", return_value=False):
                    st = await plugin.get_components_status()
                    self.assertFalse(st["post_ocr_models"]["ready"])
                    self.assertFalse(st["post_ocr_models"]["can_build"])
                    res = await plugin.start_install("post_ocr_models")
                    self.assertFalse(res["started"])

                # 2. Installed packages + missing models -> start_install("all") triggers post_ocr_models build
                with patch.object(plugin, "_is_module_available", return_value=True), \
                     patch("main.asyncio.create_task") as mock_task:
                    res_all = await plugin.start_install("all")
                    self.assertTrue(res_all["started"])
                    self.assertEqual(res_all["component"], "post_ocr_models")
                    mock_task.assert_called_once()
                    mock_task.call_args.args[0].close()

            asyncio.run(_check())

            # 3. Offline local build via backend.model_builder produces valid LM DB & CNN NPZ
            corpus = Path(tmp, "corpus.txt")
            corpus.write_text("時間が無い。\n時間が無い。\n今日は良い天気だ。\n", encoding="utf-8")
            lm_db = Path(tmp, "models", "ja_dialogue_lm.db")
            build_dialogue_ngram_lm(lm_db, corpus_path=corpus, download=False, limit=10)
            self.assertTrue(lm_db.exists())
            lm = DialogueNgramLM(lm_db)
            self.assertTrue(lm.available)
            lm.close()

            cnn_npz = Path(tmp, "models", "dakuten_cnn.npz")
            build_dakuten_cnn(cnn_npz, samples=24, epochs=1, threads=1)
            self.assertTrue(cnn_npz.exists())
            cnn = DakutenMicroCNN(str(cnn_npz))
            self.assertTrue(cnn.available)

            plugin.install_state["status"] = "idle"
            st_ready = asyncio.run(plugin.get_components_status())
            self.assertTrue(st_ready["post_ocr_models"]["ready"])
            self.assertTrue(st_ready["post_ocr_models"]["lm_ready"])
            self.assertTrue(st_ready["post_ocr_models"]["cnn_ready"])


class RowEvidenceTest(unittest.TestCase):
    def test_duplicate_detections_require_shared_pixels(self):
        from backend.post_ocr import _distinct_detections
        first = dict(bbox=[100, 20, 120, 300])
        duplicate = dict(bbox=[100, 22, 120, 301])
        neighbor = dict(bbox=[75, 20, 95, 300])
        partial = dict(bbox=[100, 250, 120, 410])
        self.assertEqual(_distinct_detections([first, duplicate, neighbor, partial]),
                         [first, neighbor, partial])

    def test_vertical_retry_includes_undecoded_edges_and_preserves_good_rows(self):
        from PIL import Image
        crops = []

        def recognize(crop):
            crops.append(crop.size)
            return "次の行"

        first = dict(text="最初の行", chars=[dict(bbox=[80, 25, 96, 65], conf=.94)])
        second = dict(text="の行", is_vertical=True, detected_bbox=[40, 10, 56, 100],
                      chars=[dict(bbox=[40, 30, 56, 80], conf=.6)])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "sample.png")
            Image.new("RGB", (120, 120)).save(path)
            result = main.Plugin()._run_manga_on_boxes(path, [first, second], recognize)
        self.assertEqual(result, ("最初の行次の行", 1))
        self.assertEqual(crops, [(28, 102)])

    def test_clipped_quote_needs_a_resolved_bracket(self):
        from backend.post_ocr import _merge_row_evidence
        original = self.row("「い物", [0, 34, 54])
        original["chars"][0]["bbox"][2] = 27
        retry = self.row("「買い物", [0, 14, 34, 54], conf=.95)
        self.assertEqual(_merge_row_evidence(original, retry, None)["text"], retry["text"])
        retry["chars"][0]["bbox"][2] = 30
        self.assertIs(_merge_row_evidence(original, retry, None), original)

    @staticmethod
    def row(text, positions=None, conf=.8):
        xs = positions if positions is not None else range(0, 20*len(text), 20)
        return dict(text=text, chars=[dict(char=c, bbox=[x, 0, x+18, 20], conf=conf)
                                     for c, x in zip(text, xs)])

    def test_missing_glyph_requires_gap_and_preserves_other_evidence(self):
        from backend.post_ocr import _merge_row_evidence
        original = self.row("明は晴れ", [0, 40, 60, 80])
        retry = self.row("明日は晴れ")
        merged = _merge_row_evidence(original, retry, None)
        self.assertEqual(merged["text"], retry["text"])
        self.assertIs(merged["chars"][2], original["chars"][1])
        retry["chars"][1]["bbox"] = [40, 0, 58, 20]
        self.assertIs(_merge_row_evidence(original, retry, None), original)

    def test_substitution_requires_agreeing_crops_and_voicing_family(self):
        from backend.post_ocr import _merge_row_evidence
        original = self.row("かんばれ")
        voiced = self.row("がんばれ")
        different = self.row("ふんばれ")
        self.assertIs(_merge_row_evidence(original, voiced, different), original)
        self.assertIs(_merge_row_evidence(original, different, different), original)
        self.assertEqual(_merge_row_evidence(original, voiced, voiced)["text"], "がんばれ")

    def test_horizontal_stroke_requires_kana_neighbors_and_visual_alternative(self):
        from backend.post_ocr import _merge_row_evidence
        for text, expected in (("ケ一キ", "ケーキ"), ("第一章", "第一章")):
            original = self.row(text)
            retry = self.row(text.replace("一", "ー"), conf=.95)
            self.assertIs(_merge_row_evidence(original, retry, retry), original)
            original["chars"][1]["top_k"] = [("一", .8), ("ー", .35)]
            self.assertEqual(_merge_row_evidence(original, retry, retry)["text"], expected)


if __name__ == "__main__":
    unittest.main()
