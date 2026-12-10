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
