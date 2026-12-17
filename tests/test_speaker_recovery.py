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

    def test_extended_weak_name_keeps_padding_but_stops_before_dialogue(self):
        box = (290, 101, 360, 121)
        dialogue = [([275, 122, 620, 144], "「こんにちは」")]
        def read(rect):
            self.assertLessEqual(rect[3], 122)
            return "レオン" if rect == (270, 100, 380, 122) else "オン"

        for agree, expected in [(5, "レオン"), (3, "")]:
            info = dict(extended=True, agree=agree, views_used=7)
            with patch.object(speaker_yolox, "adaptive_read", return_value=("レオン", info)):
                self.assertEqual(speaker_yolox._confirm_fallback(
                    self.rgb, box, read, [], dialogue, [], [], True), expected)

    def test_quoted_dialogue_cannot_suppress_a_weak_name_above_it(self):
        grid, strides = speaker_yolox._grid_and_strides(960, 256)
        pred = np.zeros((len(grid), 8), np.float32)
        pred[0, :2] = [240, 90] / strides[0] - grid[0]
        pred[0, 2:4] = np.log([160, 24] / strides[0])
        pred[0, 4:6] = .95
        session = Mock()
        session.get_inputs.return_value = [Mock(name="images")]
        session.run.return_value = [pred[None]]
        quoted = (160, 78, 320, 102)
        name = (160, 36, 250, 60)
        weak = []
        with patch.object(speaker_yolox, "load_yolox_session", return_value=session), patch.object(
                speaker_rescore, "proposals", return_value=[(quoted, 1), (name, 2)]):
            result = speaker_yolox.detect_regions(self.rgb[:256, :960], Path("unused"),
                                                   proposals_out=weak, quoted_boxes=[quoted])
        self.assertEqual(result, [])
        self.assertEqual(weak, [(name, 2)])
        session.run.assert_called_once()

    def test_drop_cap_requires_two_isolated_reads_and_respects_confident_initials(self):
        rgb = self.rgb
        rgb[40:100, 60:120] = (230, 70, 80)
        rgb[50:90, 70:110] = 0
        row = dict(text="渡ココ", bbox=[120, 60, 240, 100],
                   chars=[dict(bbox=[120, 60, 160, 100], conf=.95)])
        def recover(reader):
            return speaker_yolox._recover_drop_cap(rgb, row["bbox"], row["text"], [row], itemgetter("bbox"), reader)
        self.assertEqual(recover(Mock(return_value="沢")), "沢渡ココ")
        self.assertEqual(recover(Mock(side_effect=["沢", "川"])), "渡ココ")
        row["chars"][0]["bbox"] = [75, 60, 120, 100]
        self.assertEqual(recover(Mock(return_value="沢")), "渡ココ")

    def test_retry_requires_two_more_matching_views_and_weak_character_evidence(self):
        from backend.speaker_ocr import verify_split_correction
        chars = [dict(char=c, conf=v, bbox=[x, 40, x+25, 64])
                 for c, v, x in zip("アメトリ", [.95, .91, .24, .88], [30, 60, 80, 100])]
        def verify():
            return verify_split_correction(self.rgb, [30, 40, 125, 64], chars, "アメトリ", "アメリ", ".")
        with patch("backend.speaker_ocr.read_name", side_effect=["アメリ", "アメ"]):
            self.assertEqual(verify(), "")
        with patch("backend.speaker_ocr.read_name", return_value="アメリ") as reader:
            self.assertEqual(verify(), "アメリ")
            chars[2]["conf"] = .85
            self.assertEqual(verify(), "")
            self.assertEqual(reader.call_count, 2)

    def test_legacy_detector_is_available_offline_and_new_download_has_priority(self):
        import hashlib
        sy = speaker_yolox
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sy.ASSETS, {
                sy.YOLOX_V3_MODEL: (3, hashlib.sha256(b"old").hexdigest()),
                sy.YOLOX_MODEL: (3, hashlib.sha256(b"new").hexdigest())}):
            folder = Path(tmp, "models/yolox")
            folder.mkdir(parents=True)
            (folder / sy.YOLOX_V3_MODEL).write_bytes(b"old")
            self.assertEqual(sy.yolox_model_status(tmp)["version"], "v3-lite")
            self.assertEqual(sy.yolox_model_status(tmp)["latest_version"], "v5-lite")
            self.assertTrue(sy.yolox_model_status(tmp)["verified"])
            self.assertTrue(sy.yolox_model_status(tmp)["update_available"])
            self.assertFalse(sy.yolox_model_status(tmp, sy.YOLOX_MODEL)["installed"])
            (folder / sy.YOLOX_MODEL).write_bytes(b"bad")
            self.assertEqual(sy.yolox_model_status(tmp)["error"], "invalid_digest")
            self.assertFalse(sy.yolox_model_status(tmp)["update_available"])
            (folder / sy.YOLOX_MODEL).write_bytes(b"new")
            self.assertEqual(sy.yolox_model_status(tmp)["version"], "v5-lite")
            self.assertTrue(sy.yolox_model_status(tmp)["verified"])
            self.assertFalse(sy.yolox_model_status(tmp)["update_available"])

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

    def test_confirmed_names_resolve_near_miss_and_preserve_distinct_high_conf_names(self):
        confirmed = ["沢渡ココ", "桜羽エマ", "美田みゆ", "真由美"]
        with patch.object(speaker_yolox, "detect_regions", return_value=[
            (0, .78, (290, 100, 355, 122)), (1, .86, (275, 144, 628, 166)),
        ]):
            # Prefix clip and 1-char OCR confusions snap uniquely to confirmed game names.
            self.assertEqual(self.detect(lambda _: "渡ココ", confirmed_names=confirmed), ("沢渡ココ", "yolox_suggested"))
            self.assertEqual(self.detect(lambda _: "女羽エマ", confirmed_names=confirmed), ("桜羽エマ", "yolox_suggested"))
            self.assertEqual(self.detect(lambda _: "美中みゆ", confirmed_names=confirmed), ("美田みゆ", "yolox_suggested"))
            # Distinct high-confidence reading matching MeikiOCR must NOT be overwritten.
            import main
            mayuko = [dict(text="真由子", chars=[dict(char=c, conf=0.98, bbox=[290 + i * 20, 100, 310 + i * 20, 122]) for i, c in enumerate("真由子")]),
                      dict(text="「こんにちは」", chars=[dict(char="「", conf=0.99, bbox=[275, 144, 628, 166])])]
            res = speaker_yolox.detect_speaker(self.rgb, mayuko, main.Plugin._result_box_bounds, "/unused", read_fn=lambda _: "真由子", confirmed_names=confirmed)
            self.assertEqual(res, ("真由子", "yolox_suggested"))

    def test_confirmed_names_cache_persistence_and_ipc_routing(self):
        import asyncio
        from unittest.mock import AsyncMock, Mock
        import main
        from backend.post_ocr import DialogueROICache

        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp, "cache.json")
            cache = DialogueROICache(cache_path)
            cache.record_confirmed_name("42", "【沢渡ココ】")
            cache.record_confirmed_name("42", "桜羽エマ")
            cache2 = DialogueROICache(cache_path)
            self.assertEqual(cache2.get_confirmed_names("42"), ["沢渡ココ", "桜羽エマ"])

            plugin = main.Plugin()
            plugin.data_dir = tmp
            plugin.config = dict(ocr_mode="auto", enable_roi_cache=True, enable_textspot_names=True, enable_yolox_speakers=True)
            plugin._capture_stable_frame = AsyncMock(return_value="tmp.png")
            plugin._cleanup_file = Mock()
            plugin._publish_latest_capture = Mock()
            plugin._analyze_frame = AsyncMock(side_effect=[
                ({"raw_text": "「こんにちは」", "ocr_speaker": "沢渡ココ"}, [], 1280, 720),
                ({"raw_text": "「またね」"}, [], 1280, 720),
            ])
            asyncio.run(plugin.capture_and_analyze(app_id="99"))
            asyncio.run(plugin.capture_and_analyze(app_id="99"))
            second_args = plugin._analyze_frame.await_args_list[1].args
            self.assertEqual(second_args[0], "tmp.png")
            self.assertEqual(second_args[1], True)
            self.assertEqual(second_args[3], ["沢渡ココ"])

    def test_detector_subband_slices_upper_screen_dialogue_for_auto_and_fullscreen(self):
        import main
        rgb = np.zeros((800, 1280, 3), dtype=np.uint8)
        rows = [
            dict(text="「上の台詞です。」", chars=[dict(char="「", bbox=[180, 180, 520, 210])]),
        ]
        sub_rgb, sub_rows, _, y0 = main.Plugin._detector_subband(rgb, rows, rows, None, 1280, 800)
        self.assertLess(sub_rgb.shape[0], 500)
        self.assertGreaterEqual(sub_rgb.shape[0], 300)
        self.assertLess(y0, 180)
        shifted_y = sub_rows[0]["chars"][0]["bbox"][1]
        self.assertEqual(shifted_y + y0, 180)

    def test_angle_bracket_inline_and_short_dialogue_with_quickbar(self):
        from backend import speaker_candidates as sc

        rows_inline = [
            ([36, 150, 305, 168], "〈松太郎〉:この私が心配?", 0.8),
        ]
        self.assertEqual(sc._inline_or_beside_candidate(rows_inline), "松太郎")

        rows_short = [
            ([228, 97, 315, 120], "女の子", 0.93),
            ([260, 140, 358, 165], "よっと。", 0.80),
            ([869, 259, 907, 277], "SAVE", 0.91),
            ([929, 259, 964, 276], "LOAD", 0.90),
            ([985, 260, 1029, 277], "Q.SAVE", 0.85),
            ([1050, 260, 1092, 277], "Q.LOAD", 0.83),
        ]
        self.assertFalse(sc._looks_like_menu_or_status(rows_short))
        self.assertTrue(sc._has_dialogue_sentence(rows_short))

    def test_yolox_workflow_filters_ui_strips_unsplit_speaker_and_guards_fallback(self):
        import asyncio
        from unittest.mock import AsyncMock, Mock
        from PIL import Image
        import main
        from backend import speaker_yolox as sy
        from backend.speaker_workflow import (
            apply_yolox_post_ocr,
            filter_yolox_ui_rows,
            should_skip_manga_fallback,
        )

        # 1. Coexisting UI toolbar dropped while dialogue row protected.
        dlg_row = dict(text="「星の世界へ」", bbox=[100, 120, 480, 150], chars=[dict(char="星", conf=0.95)])
        ui_row = dict(text="しおり", bbox=[680, 200, 740, 222], chars=[dict(char="し", conf=0.95)])
        dets_mixed = [(1, 0.85, (95, 115, 490, 155)), (2, 0.82, (675, 198, 745, 225))]
        kept, pure_ui = filter_yolox_ui_rows([dlg_row, ui_row], itemgetter("bbox"), dets_mixed)
        self.assertEqual([r["text"] for r in kept], ["「星の世界へ」"])
        self.assertFalse(pure_ui)

        # 2. Compact menu grid cleared, standalone long story choice stays readable while flagged pure_ui.
        short_menu = [dict(text="評価", bbox=[40, 80, 80, 100]), dict(text="店舗", bbox=[40, 110, 80, 130])]
        long_choice = [dict(text="駅前の喫茶店で友達と合流する", bbox=[120, 90, 520, 118])]
        dets_ui = [(2, 0.88, (35, 78, 530, 135))]
        self.assertEqual(filter_yolox_ui_rows(short_menu, itemgetter("bbox"), dets_ui), ([], True))
        self.assertEqual(filter_yolox_ui_rows(long_choice, itemgetter("bbox"), dets_ui), (long_choice, True))

        # 3. Unsplit speaker promotion protects dialogue_text overlap and preserves speaker_original.
        hdr = dict(text="【古河】", bbox=[80, 70, 160, 96], chars=[dict(conf=0.92)])
        body = dict(text="おはよう", bbox=[80, 115, 240, 145], chars=[dict(conf=0.95)])
        dets_spk = [(0, 0.78, (80, 70, 160, 96)), (1, 0.86, (75, 110, 250, 150))]
        wf = apply_yolox_post_ocr(
            [hdr, body], itemgetter("bbox"),
            speaker="", candidate="古河", candidate_box=[80, 70, 160, 96], dets=dets_spk,
        )
        self.assertEqual(wf["speaker"], "古河")
        self.assertEqual(wf["speaker_original"], "【古河】")
        self.assertEqual(wf["speaker_candidate"], "")
        self.assertEqual([r["text"] for r in wf["results"]], ["おはよう"])
        # Dialogue containment guard refuses to strip real dialogue matching text.
        guarded = apply_yolox_post_ocr(
            [hdr, body], itemgetter("bbox"),
            speaker="", candidate="古河", candidate_box=[80, 70, 160, 96],
            dets=[(1, 0.86, (70, 65, 250, 150))],
        )
        self.assertEqual(guarded["speaker"], "")
        self.assertEqual(len(guarded["results"]), 2)

        # 4. Integrated _run_meiki_detailed + _read_frame MangaOcr skip + pure_ui ROI cache guard.
        with tempfile.TemporaryDirectory() as tmp:
            img_path = str(Path(tmp, "frame.png"))
            Image.new("RGB", (800, 240)).save(img_path)
            p = main.Plugin()
            p.data_dir = tmp
            p.config = dict(
                ocr_mode="bottom_40", ocr_engine="meikiocr", enable_hud_filter=True,
                enable_textspot_names=True, enable_yolox_speakers=True,
                enable_faint_clahe=False, auto_ocr_fallback=True, enable_roi_cache=True,
            )
            fake_rows = [
                dict(text="【古河】", bbox=[80, 70, 160, 96], chars=[dict(char=c, conf=0.9, bbox=[80 + i * 18, 70, 98 + i * 18, 96]) for i, c in enumerate("【古河】")]),
                dict(text="おはよう", bbox=[80, 115, 240, 145], chars=[dict(char=c, conf=0.95, bbox=[80 + i * 20, 115, 100 + i * 20, 145]) for i, c in enumerate("おはよう")]),
                dict(text="しおり", bbox=[680, 200, 740, 222], chars=[dict(char=c, conf=0.92, bbox=[680 + i * 18, 200, 698 + i * 18, 222]) for i, c in enumerate("しおり")]),
            ]
            dets_full = dets_spk + [(2, 0.85, (675, 198, 745, 225))]

            def fake_suggest(rgb, orig, bounds, data_dir, **kwargs):
                if kwargs.get("dets_out") is not None:
                    kwargs["dets_out"].extend(dets_full)
                if kwargs.get("box_out") is not None:
                    kwargs["box_out"].append([80, 70, 160, 96])
                return "古河", "yolox_suggested"

            with patch.object(main, "meiki_ocr_engine", object()), \
                 patch.object(main, "run_meiki_with_topk", return_value=fake_rows), \
                 patch.object(main, "suggest_name", side_effect=fake_suggest):
                det = p._run_meiki_detailed(img_path, "crop")
                self.assertEqual(det["speaker"], "古河")
                self.assertEqual(det["speaker_original"], "【古河】")
                self.assertEqual(det["text"], "おはよう")
                self.assertEqual(det["speaker_candidate"], "")

                # Legacy behavior untouched when enable_yolox_speakers=False.
                p.config["enable_yolox_speakers"] = False
                legacy = p._run_meiki_detailed(img_path, "crop")
                self.assertEqual(legacy["speaker"], "")
                self.assertEqual(legacy["speaker_candidate"], "古河")
                self.assertIn("【古河】", legacy["text"])
                self.assertIn("しおり", legacy["text"])

            # should_skip_manga_fallback reuses dets cleanly without extra ONNX call, and protects pure UI screens.
            self.assertTrue(should_skip_manga_fallback(img_path, tmp, dets=dets_ui))
            self.assertFalse(should_skip_manga_fallback(img_path, tmp, dets=dets_spk))

            p.config["enable_yolox_speakers"] = True
            p._load_manga_ocr_sync = Mock(return_value=Mock())
            with patch.object(p, "_run_meiki_detailed", return_value={
                "text": "長い選択肢テスト用文字列", "box_count": 1, "mean_conf": 0.40,
                "is_vertical": False, "pure_ui": True, "yolox_dets": dets_ui,
            }):
                asyncio.run(p._read_frame(img_path, "crop"))
                p._load_manga_ocr_sync.assert_not_called()

            # capture_and_analyze skips DialogueROICache writes on pure_ui screens.
            p._capture_stable_frame = AsyncMock(return_value=img_path)
            p._cleanup_file = Mock()
            p._publish_latest_capture = Mock(return_value=img_path)
            p._analyze_frame = AsyncMock(return_value=(
                {"raw_text": "選択肢メニュー", "_pure_ui": True},
                [{"text": "選択肢メニュー", "bbox": [120, 90, 520, 118]}],
                800, 240,
            ))
            cache = p._get_roi_cache()
            with patch.object(cache, "update_from_capture") as upd:
                res = asyncio.run(p.capture_and_analyze(app_id="77"))
                upd.assert_not_called()
                self.assertNotIn("_pure_ui", res)

    def test_vocr6_line_retry_degenerate_crop_and_yolox_decoupled_from_textspot(self):
        import asyncio
        from unittest.mock import AsyncMock, Mock
        from PIL import Image
        import main
        from backend.speaker_ocr import read_name, retry_line

        self.assertEqual(read_name(np.zeros((0, 20, 3), dtype=np.uint8), Path("unused.onnx")), "")
        self.assertEqual(read_name(np.zeros((20, 0, 3), dtype=np.uint8), Path("unused.onnx")), "")

        rgb = np.zeros((240, 800, 3), dtype=np.uint8)
        chars_low = [
            dict(char="「", conf=0.95, bbox=[100, 120, 120, 150]),
            dict(char="こ", conf=0.95, bbox=[120, 120, 150, 150]),
            dict(char="れ", conf=0.95, bbox=[150, 120, 180, 150]),
            dict(char="て", conf=0.40, bbox=[180, 120, 210, 150]),
            dict(char="」", conf=0.95, bbox=[450, 120, 480, 150]),
        ]
        with patch("backend.speaker_ocr.read_name", return_value="「これで大丈夫?」"):
            text, status = retry_line(rgb, [100, 120, 480, 150], chars_low, "「これて大丈夫?」", "/tmp")
            self.assertEqual(status, "retried")
            self.assertEqual(text, "「これで大丈夫?」")

        with tempfile.TemporaryDirectory() as tmp:
            img_path = str(Path(tmp, "frame.png"))
            Image.new("RGB", (800, 240)).save(img_path)
            p = main.Plugin()
            p.data_dir = tmp
            p.config = dict(
                ocr_mode="bottom_40",
                enable_hud_filter=True,
                enable_textspot_names=False,
                enable_yolox_speakers=True,
                enable_vocr6_retry=True,
            )
            fake_rows = [
                dict(text="「これて大丈夫?」", bbox=[100, 120, 480, 150], chars=chars_low),
                dict(text="しおり", bbox=[680, 200, 740, 222], chars=[dict(char="し", conf=0.95, bbox=[680, 200, 700, 222])]),
            ]
            dets_mixed = [(1, 0.85, (95, 115, 490, 155)), (2, 0.82, (675, 198, 745, 225))]
            with patch.object(main, "meiki_ocr_engine", object()), \
                 patch.object(main, "run_meiki_with_topk", return_value=fake_rows), \
                 patch("backend.speaker_yolox.detect_regions", return_value=dets_mixed) as det_mock, \
                 patch("backend.speaker_ocr.read_name", return_value="「これで大丈夫?」"):
                det = p._run_meiki_detailed(img_path, "crop")
                det_mock.assert_called_once()
                self.assertEqual(det["text"], "「これで大丈夫?」")

            # Parent records dialogue_history in capture_and_analyze; _WorkerRemoteError keeps worker alive.
            p._capture_stable_frame = AsyncMock(return_value=img_path)
            p._cleanup_file = Mock()
            p._publish_latest_capture = Mock(return_value=img_path)
            p._analyze_frame = AsyncMock(return_value=({"raw_text": "「テスト台詞」"}, [], 800, 240))
            asyncio.run(p.capture_and_analyze(app_id="10"))
            self.assertEqual(p.dialogue_history, ["「テスト台詞」"])

            fake_proc = Mock(returncode=None)
            p.engine_process = fake_proc
            p._send_worker_request = AsyncMock(side_effect=main._WorkerRemoteError("bad input"))
            with self.assertRaises(main._WorkerRemoteError):
                asyncio.run(p._worker_call("analyze_text", "x"))
            fake_proc.kill.assert_not_called()
            self.assertIs(p.engine_process, fake_proc)
