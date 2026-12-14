from operator import itemgetter
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

from backend.post_ocr import DialogueROICache
from backend import speaker_rescore, speaker_yolox


class SpeakerRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.rgb = np.zeros((320, 1280, 3), dtype=np.uint8)
        self.rows = [dict(text="「今日はいい天気ですね。」", bbox=[275, 144, 628, 166])]
        self.roi = dict(x=20, y=30, w=11, h=8)

    def detect(self, reader, **kwargs):
        return speaker_yolox.detect_speaker(
            self.rgb, self.rows, itemgetter("bbox"), "/unused", read_fn=reader, **kwargs)

    def test_speaker_crop_tracks_text_height_and_requires_repeated_geometry(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "cache.json"
            cache = DialogueROICache(path)
            for i, x in enumerate([40, 290, 291]):
                cache.update_from_capture("game", [
                    dict(speaker=True, bbox=[x, 581, x + 64, 599]),
                    dict(text=f"「おはようございます{i}」", bbox=[275, 624, 628, 646]),
                ], 1280, 800)
            roi = DialogueROICache(path).get_speaker_region("game")
            self.assertAlmostEqual(roi["y"] * 8, 578)
            self.assertAlmostEqual(roi["h"] * 8, 24)
            self.assertGreater(roi["x"] * 12.8, 240)
            self.assertIsNone(cache.get_speaker_region("other"))
            cache.update_from_capture("game", [dict(speaker=True, bbox=[0, 350, 105, 370])], 1280, 800)
            self.assertIsNone(cache.get_speaker_region("game"))

    def test_memory_reads_current_pixels_and_does_not_relearn_padding(self):
        boxes = []
        with patch.object(speaker_yolox, "detect_regions", return_value=[]):
            for text in ["レオン", "サクラ"]:
                name, status = self.detect(lambda _: "・" + text, cached_speaker_roi=self.roi, box_out=boxes)
                self.assertEqual((name, status), (text, "memory_suggested"))
            for text in ["", "ラ", "しー", "「次の台詞」"]:
                self.assertEqual(self.detect(lambda _: text, cached_speaker_roi=self.roi), ("", "abstained"))
        self.assertEqual(boxes, [])

    def test_unlinked_dialogue_ui_and_narration_do_not_trigger_a_read(self):
        reader = Mock(return_value="レオン")
        for text, box, dets in [
            ("「また明日ね」", [800, 145, 1200, 166], []),
            ("「また明日ね」", [275, 145, 625, 166], [(2, .89, (260, 96, 390, 120))]),
            ("窓の外では雨が降っていた。", [275, 145, 625, 166], []),
        ]:
            self.rows = [dict(text=text, bbox=box)]
            with patch.object(speaker_yolox, "detect_regions", return_value=dets):
                self.assertEqual(self.detect(reader, cached_speaker_roi=self.roi), ("", "abstained"))
        reader.assert_not_called()

    def test_recovery_reuses_low_objectness_anchors_and_requires_crop_agreement(self):
        # Scores ~.02 are below the normal detector cutoff. Model input is
        # 960x256, top-left letterboxed from a 1280x320 frame.
        grid, strides = speaker_yolox._grid_and_strides(960, 256)
        pred = np.zeros((len(grid), 8), np.float32)

        def anchor(i, x, y, w, h, scores):
            pred[i, :2] = np.array([x, y]) * .75 / strides[i] - grid[i]
            pred[i, 2:4] = np.log(np.array([w, h]) * .75 / strides[i])
            pred[i, 4:] = scores

        anchor(0, 445, 155, 370, 24, [.9, .001, .975, .001])
        for i in range(1, 9):
            anchor(i, 331, 109.5, 102, 25, [.0265, .817 if i == 1 else .728, .001, .003])

        session = Mock()
        session.get_inputs.return_value = [Mock(name="images")]
        session.run.return_value = [pred[None]]
        boxes = []
        with patch.object(speaker_yolox, "load_yolox_session", return_value=session):
            self.assertEqual(self.detect(lambda _: "◆レオン◆", box_out=boxes),
                             ("レオン", "rescored_suggested"))
            session.run.assert_called_once()
            self.assertEqual(boxes, [])
            self.assertEqual(self.detect(Mock(side_effect=["レオン", "レオン", "サクラ"])),
                             ("", "abstained"))
            # One isolated peak is insufficient.
            pred[2:, 4] = 0
            reader = Mock()
            self.assertEqual(self.detect(reader), ("", "abstained"))
            reader.assert_not_called()

    def test_bundled_model_integrity(self):
        speaker_rescore.load_model.cache_clear()
        with patch.object(speaker_rescore, "MODEL_PATH", Mock(read_bytes=lambda: b"{}")):
            with self.assertRaises(ValueError):
                speaker_rescore.load_model()
        self.assertEqual(speaker_rescore.load_model()["version"], 4)

    def test_train_selection_keeps_later_frames_and_excludes_reserved_games(self):
        from scripts.pseudo_label_5k import select_train
        train = [dict(split="train", series_group="one", vn_id="1", sha256=str(i), filename=str(i))
                 for i in range(4)]
        val = dict(split="val", series_group="two", vn_id="2", sha256="val")
        self.assertEqual(select_train(train + [val]), train)
        self.assertEqual(select_train(train + [val], 2), train[:2])
        for field in ["series_group", "vn_id", "sha256"]:
            with self.assertRaises(ValueError):
                select_train(train + [{**val, field: train[0][field]}])

    def test_detected_speaker_takes_priority_over_memory(self):
        boxes = []
        with patch.object(speaker_yolox, "detect_regions", return_value=[
            (0, .78, (290, 100, 355, 122)), (1, .86, (275, 144, 628, 166)),
        ]):
            result = self.detect(lambda _: "サクラ", cached_speaker_roi=self.roi, box_out=boxes)
        self.assertEqual(result, ("サクラ", "yolox_suggested"))
        self.assertEqual(boxes, [[290, 100, 355, 122]])

    def test_cached_views_must_agree_when_widened_horizontally(self):
        def read(rect):
            return "新田美波" if rect[2] - rect[0] > 165 and rect[1] == 96 else "新田美"
        with patch.object(speaker_yolox, "detect_regions", return_value=[]):
            self.assertEqual(self.detect(read, cached_speaker_roi=self.roi), ("", "abstained"))
