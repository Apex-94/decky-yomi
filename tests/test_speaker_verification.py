"""Evidence and abstention checks for the optional Speaker Lite pipeline."""
import asyncio
from operator import itemgetter
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import numpy as np
from PIL import Image

import main
from backend import speaker_ocr, speaker_yolox
from backend.speaker_candidates import _verify_mixed_script
from backend.speaker_ocr import deskew, stroke_angle, verify_split_correction


class KanaCorrectionTests(unittest.TestCase):
    def setUp(self):
        self.rgb = np.zeros((120, 190, 3), dtype=np.uint8)
        self.bounds = (30, 40, 150, 80)
        self.chars = [
            dict(char="テ", conf=.95, bbox=(30, 40, 70, 80)),
            dict(char="イ", conf=.63, bbox=(70, 40, 110, 80), top_k=[("イ", .63), ("ィ", .29)]),
            dict(char="ハ", conf=.73, bbox=(110, 40, 150, 80), top_k=[("ハ", .73), ("バ", .18)]),
        ]

    def verify(self, *responses):
        with patch("backend.speaker_ocr.read_name", side_effect=responses) as read:
            result = verify_split_correction(self.rgb, self.bounds, self.chars, "テイハ", "", "/unused")
        self.assertLessEqual(read.call_count, 2)
        return result

    def test_kana_variants_require_matching_views_and_top_k_evidence(self):
        self.assertEqual(self.verify("ティバ", "ティバ"), "ティバ")
        self.assertEqual(self.verify("ティバ", "ティハ"), "")
        self.assertEqual(self.verify("ティパ", "ティパ"), "")
        self.assertEqual(self.verify("ティ", "ティ"), "")
        self.assertEqual(self.verify(FileNotFoundError()), "")
        with patch("backend.speaker_ocr.read_name") as read:
            self.assertEqual(verify_split_correction(self.rgb, self.bounds, self.chars[:-1], "テイハ", "", "."), "")
            read.assert_not_called()
        self.chars[1]["conf"] = .98
        with patch("backend.speaker_ocr.read_name") as read:
            self.assertEqual(verify_split_correction(self.rgb, self.bounds, self.chars, "テイハ", "", "."), "")
            read.assert_not_called()

    def test_rotated_glyph_needs_measured_tilt_and_agreement(self):
        self.chars[1]["top_k"] = [("イ", .63), ("ト", .26)]
        self.assertEqual(self.verify("ト", "ト"), "")
        block = self.rgb[40:80, 70:110]
        block[6:34, 7:32] = 255
        block[10:30, 11:28] = 0
        block[:] = deskew(block, 20)
        angle, strength = stroke_angle(block)
        self.assertAlmostEqual(angle, -20, delta=3)
        self.assertGreater(strength, .5)
        self.assertEqual(self.verify("ト", "ト"), "テトハ")
        self.assertEqual(self.verify("ト", "テ"), "")
        self.assertEqual(self.verify("レ", "レ"), "")


class ColorLabelTests(unittest.TestCase):
    def test_decorative_rule_requires_missing_ink_and_two_reads(self):
        rgb = np.full((40, 80, 3), 50, dtype=np.uint8)
        rgb[19:21, :] = 240
        ink = (224, 32, 72)
        rgb[12:28, 12:28] = rgb[12:28, 52:68] = ink
        chars = [dict(char=c, bbox=[x, 10, x + 20, 30], conf=.95)
                 for c, x in zip("朝一霧", (10, 30, 50))]

        def check():
            return verify_split_correction(rgb, [10, 10, 70, 30], chars, "朝一霧", "", "/unused")

        with patch("backend.speaker_ocr.read_name", side_effect=["朝霧", "朝霧"]) as read:
            self.assertEqual(check(), "朝霧")
            isolated, padded = (call.args[0] for call in read.call_args_list)
            self.assertGreater(isolated[10, 10, 0], isolated[10, 30, 0])
            self.assertGreater(padded.shape[1], isolated.shape[1])
        with patch("backend.speaker_ocr.read_name", side_effect=["朝霧", "朝一霧"]):
            self.assertEqual(check(), "")
        with patch("backend.speaker_ocr.read_name") as read:
            # A genuine stroke shares the foreground color of the adjacent glyphs.
            rgb[19:21, 33:47] = ink
            self.assertEqual(check(), "")
            # Mixed-color names cannot establish a common foreground.
            rgb[19:21, 33:47] = 240
            rgb[12:28, 52:68] = (32, 224, 72)
            self.assertEqual(check(), "")
            read.assert_not_called()


class MixedScriptTests(unittest.TestCase):
    def test_weak_letter_needs_agreement_on_kanji_and_neighbors(self):
        frame = np.zeros((90, 200, 3), dtype=np.uint8)
        box = (20, 20, 140, 60)
        chars = [dict(char="小"), dict(char="Y", conf=.25, top_k=[("Y", .25), ("木", .20), ("本", .15)]),
                 dict(char="君")]
        rows = [dict(chars=chars, bbox=box)]

        def verify(*responses):
            with patch("backend.speaker_candidates.read_name", side_effect=responses) as read:
                name = _verify_mixed_script("小本君", box, rows, itemgetter("bbox"), frame, "/unused")
            return name, read.call_count

        self.assertEqual(verify("小木君", "小木君"), ("小木君", 2))
        self.assertEqual(verify("小木君", "小本君"), ("小本君", 2))
        self.assertEqual(verify("小林君"), ("小本君", 1))
        self.assertEqual(verify(FileNotFoundError()), ("小本君", 1))
        chars[0]["char"] = "大"
        self.assertEqual(verify(), ("小本君", 0))
        chars[0]["char"] = "小"
        chars[1]["conf"] = .88
        self.assertEqual(verify(), ("小本君", 0))


class LayoutVerificationTests(unittest.TestCase):
    def test_slanted_footer_needs_dialogue_and_two_matching_reads(self):
        rgb = np.full((320, 1280, 3), 255, dtype=np.uint8)
        for x in range(950, 1100, 40):
            rgb[224:252, x:x+28] = 0
            rgb[230:246, x+6:x+22] = 255
        tilted = rgb.copy()
        tilted[178:298, 900:1150] = deskew(rgb[178:298, 900:1150], 5)
        box = [947, 218, 1103, 258]
        line = [100, 70, 900, 130]
        rows = [(line, "今日は良い天気ですね。", .95), (box, "カズナリ", .35)]
        dlgs = [(.9, line)]

        def recover(image, dialogues=dlgs, ui=(), boxes=None):
            return speaker_yolox._read_footer(image, rows, [], dialogues, ui, "/unused", boxes)

        with patch.object(speaker_yolox, "read_name") as read:
            self.assertEqual(recover(rgb), "")
            self.assertEqual(recover(tilted, dialogues=[]), "")
            self.assertEqual(recover(tilted, ui=[(.91, box)]), "")
            read.assert_not_called()
            boxes = []
            read.side_effect = ['カズ"ナリ', "カズノリ"]
            self.assertEqual(recover(tilted, boxes=boxes), "")
            self.assertEqual(boxes, [])
            read.side_effect = ['カズ"ナリ', "カズナリ"]
            self.assertEqual(recover(tilted, boxes=boxes), "カズナリ")
            self.assertEqual(boxes, [box])
            # A consistent but unsupported guess on a slanted UI label must abstain.
            read.side_effect = ["ヒカリ", "ヒカリ"]
            self.assertEqual(recover(tilted), "")


class SpeakerPipelineTests(unittest.TestCase):
    def setUp(self):
        self.plugin = main.Plugin()
        self.plugin.data_dir = self.enterContext(tempfile.TemporaryDirectory())
        self.plugin.config = dict(ocr_mode="bottom_40", enable_hud_filter=False,
                                  enable_vocr6_retry=True, enable_yolox_speakers=True)
        self.image = str(Path(self.plugin.data_dir, "frame.png"))
        Image.new("RGB", (640, 200)).save(self.image)
        self.body = self.row("「今日は良い天気ですね」", 100)

    @staticmethod
    def row(text, y):
        return dict(text=text, chars=[dict(char=c, conf=.95, bbox=[50+i*24, y, 74+i*24, y+24])
                                      for i, c in enumerate(text)])

    def test_visual_verification_is_opt_in_and_original_remains_restorable(self):
        label = self.row("テイア", 50)
        label["chars"][1].update(conf=.64, top_k=[("イ", .64), ("ィ", .28)])
        with (patch.object(main, "run_meiki_with_topk", return_value=[label, self.body]),
              patch.object(speaker_yolox, "detect_regions", return_value=[]),
              patch("backend.speaker_ocr.read_name", return_value="ティア") as read):
            for flag in ("enable_yolox_speakers", "enable_vocr6_retry"):
                with patch.dict(self.plugin.config, {flag: False}):
                    self.assertEqual(self.plugin._run_meiki_detailed(self.image, "crop")["speaker"], "テイア")
            read.assert_not_called()
            details = self.plugin._run_meiki_detailed(self.image, "crop")
        self.assertEqual(details["text"], self.body["text"])
        self.plugin._read_frame = AsyncMock(return_value=(details["text"], details))
        self.plugin.analyze_text = AsyncMock(return_value={})
        result, *_ = asyncio.run(self.plugin._analyze_frame(self.image, "crop"))
        self.assertEqual(result["ocr_speaker"], "ティア")
        self.assertEqual(result["ocr_speaker_original"], "テイア")

    def test_weak_proposals_survive_the_ui_pass_without_a_second_detection(self):
        line = self.plugin._result_box_bounds(self.body)
        weak = (60, 56, 134, 80)

        def detect(image, path, *, proposals_out, quoted_boxes):
            self.assertEqual(quoted_boxes, [line])
            proposals_out.append((weak, np.zeros(11)))
            return [(1, .92, line)]

        self.plugin.config["enable_textspot_names"] = True
        with (patch.object(main, "run_meiki_with_topk", return_value=[self.body]),
              patch.object(speaker_yolox, "detect_regions", side_effect=detect) as detector,
              patch("backend.speaker_candidates.name_regions", return_value=[]),
              patch("backend.speaker_rescore.rank", return_value=[(.98, weak)]) as rank,
              patch("backend.speaker_candidates.read_name", return_value="ミサキ")):
            details = self.plugin._run_meiki_detailed(self.image, "crop")
        detector.assert_called_once()
        rank.assert_called_once()
        self.assertEqual(rank.call_args.args[0][0][0], weak)
        self.assertEqual(details["text"], self.body["text"])
        self.assertEqual(details["speaker_candidate"], "ミサキ")
        self.assertIsNone(details["speaker_candidate_box"])
        self.assertEqual(details["detector_status"], "rescored_suggested")


class SpeakerLabelReviewTests(unittest.TestCase):
    def setUp(self):
        self.rgb = np.zeros((240, 640, 3), dtype=np.uint8)
        self.bounds = main.Plugin._result_box_bounds

    @staticmethod
    def row(text, x, y, w=24, conf=0.95):
        return dict(text=text, chars=[
            dict(char=c, conf=conf, bbox=[x + i * w, y, x + (i + 1) * w, y + 24])
            for i, c in enumerate(text)
        ])

    def test_matching_read_requires_distinct_crops_and_agreement(self):
        with patch("backend.speaker_ocr.read_name", side_effect=["ミサキ", "ミサキ"]):
            self.assertEqual(speaker_ocr.matching_read(self.rgb, [50, 50, 120, 80], ".", 0, 0.2), "ミサキ")
        with patch("backend.speaker_ocr.read_name", side_effect=["ミサキ", "ミサ"]):
            self.assertEqual(speaker_ocr.matching_read(self.rgb, [50, 50, 120, 80], ".", 0, 0.2), "")
        # A 0px box cannot produce distinct 0 and 0.01 crops.
        with patch("backend.speaker_ocr.read_name", return_value="ミサキ") as read:
            self.assertEqual(speaker_ocr.matching_read(self.rgb, [50, 50, 60, 60], ".", 0, 0.01), "")
            read.assert_called_once()

    def test_split_box_recovers_single_kanji_from_two_radicals(self):
        chars = [dict(char="木", conf=0.45, bbox=[50, 50, 64, 74]),
                 dict(char="寸", conf=0.50, bbox=[64, 50, 78, 74])]
        dets = [(0, 0.90, [48, 48, 80, 76])]
        with patch("backend.speaker_ocr.read_name", return_value="村"):
            self.assertEqual(
                speaker_ocr.verify_split_correction(self.rgb, [50, 50, 78, 74], chars, "木寸", "", ".", dets=dets),
                "村",
            )
        with patch("backend.speaker_ocr.read_name", side_effect=["村", "付"]):
            self.assertEqual(
                speaker_ocr.verify_split_correction(self.rgb, [50, 50, 78, 74], chars, "木寸", "", ".", dets=dets),
                "",
            )

    def test_review_label_handles_anonymous_menus_and_inline_names(self):
        from backend.speaker_labels import review_label

        q_row = self.row("???", 50, 40)
        d_row = self.row("「こんにちは」", 50, 90)
        dets = [(0, 0.85, [48, 38, 124, 66]), (1, 0.90, [48, 88, 220, 116])]
        self.assertEqual(
            review_label(self.rgb, [q_row, d_row], self.bounds, dets, ".", "", "abstained", []),
            ("???", "anonymous", []),
        )

        # Two aligned verb rows without quotes or speaker support should be vetoed as a menu.
        m1 = self.row("すすむ", 50, 40)
        m2 = self.row("もどる", 50, 90)
        self.assertEqual(
            review_label(self.rgb, [m1, m2], self.bounds, [(1, 0.80, [48, 88, 124, 116])], ".", "すすむ", "suggested", [[50, 40, 122, 64]]),
            ("", "abstained", []),
        )

        # Inline bracketed speaker before dialogue is promoted as display-only inline_suggested.
        inline_row = self.row("【ミサキ】「おはよう」", 50, 90)
        inline_dets = [(1, 0.90, [48, 88, 320, 116])]
        self.assertEqual(
            review_label(self.rgb, [inline_row], self.bounds, inline_dets, ".", "", "abstained", []),
            ("ミサキ", "inline_suggested", []),
        )
