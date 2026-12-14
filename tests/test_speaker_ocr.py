import asyncio
from operator import itemgetter
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import numpy as np

import main
from backend.ocr_layout import split_nameplate
from backend.post_ocr import DialogueROICache
from backend.speaker_ocr import MODEL, install_reader, retry_name


class SpeakerTests(unittest.TestCase):
    def test_crop_geometry_without_opening_quote(self):
        label = dict(text="◆アン・リー・", bbox=[105, 34, 191, 54])
        body = dict(text="今日はとてもいい天気ですね。", bbox=[109, 76, 412, 98])
        boxes = [label, body]
        bounds = itemgetter("bbox")
        self.assertEqual(split_nameplate(boxes, bounds, 288), ("", boxes))
        self.assertEqual(split_nameplate(boxes, bounds, 288, cropped=True), ("アン・リー", [body]))
        for text in ("今日は", "……", "◆・", "また明日。"):
            label["text"] = text
            self.assertEqual(split_nameplate(boxes, bounds, 288, cropped=True), ("", boxes))

    def test_cache_preserves_static_label_across_narration_and_misses(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "cache.json")
            cache = DialogueROICache(path)
            for i in range(3):
                rows = [dict(text="こんにちは" + str(i), bbox=[150, 550, 790, 590])]
                if i < 2:
                    rows.append(dict(speaker=True, bbox=[80, 452, 175, 485]))
                cache.update_from_capture("7", rows, 1280, 720)
                if i < 2:
                    self.assertIsNone(cache.capture_roi("7"))
            self.assertNotIn("こんにちは", path.read_text())
            cache = DialogueROICache(path)
            roi = cache.capture_roi("7")
            self.assertLess(roi["x"], 80/12.8)
            self.assertLess(roi["y"], 452/7.2)
            for ok in (False, True, False):
                cache.cached_result("7", readable=ok, width=0, height=0)
                self.assertEqual(cache.capture_roi("7"), roi)
            cache.cached_result("7", readable=False, width=0, height=0)
            self.assertIsNone(cache.capture_roi("7"))

    def test_cache_revalidates_resolution_and_legacy_regions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "cache.json")
            path.write_text('{"7":{"locked":true,"roi":{"x":0}}}')
            cache = DialogueROICache(path)
            self.assertIsNone(cache.capture_roi("7"))
            for i in range(3):
                cache.update_from_capture("7", [dict(text=f"台詞{i}", bbox=[30, 500, 400, 560])], 1280, 720)
            self.assertIsNotNone(cache.capture_roi("7"))
            cache.cached_result("7", readable=True, width=5, height=5)
            self.assertIsNone(cache.capture_roi("7"))

    def test_capture_routing_and_manual_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = main.Plugin()
            plugin.data_dir = tmp
            plugin.config = dict(ocr_mode="auto", enable_roi_cache=True)
            crop = dict(x=0, y=50, w=100, h=50)
            plugin._get_roi_cache().set_manual_roi("7", crop)
            plugin._capture_stable_frame = AsyncMock(return_value="tmp.png")
            plugin._analyze_frame = AsyncMock(return_value=({"error": "No text detected"}, [], 0, 0))
            plugin._cleanup_file = Mock()
            plugin._publish_latest_capture = Mock()
            asyncio.run(plugin.capture_and_analyze(app_id="7"))
            plugin._capture_stable_frame.assert_awaited_once_with(crop)
            for mode, region, policy in [("auto", None, True), ("fullscreen", None, True),
                                         ("bottom_40", None, "crop"), ("bottom_30", None, "crop"),
                                         ("bottom_40", crop, False), ("custom", None, False)]:
                plugin.config["ocr_mode"] = mode
                asyncio.run(plugin.capture_and_analyze(region))
                self.assertEqual(plugin._analyze_frame.await_args.args, ("tmp.png", policy))

    def test_uncertain_retry_is_offline_and_does_not_replace_the_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = (np.zeros((32, 100, 3), dtype=np.uint8), [2, 1, 80, 28])
            low = [{"conf": .3}]
            self.assertEqual(retry_name(*args, low, "黒沢", tmp), ("", "missing"))
            with patch("backend.speaker_ocr.read_name", return_value="【鳶沢】") as reader:
                self.assertEqual(retry_name(*args, [{"conf": .9}], "黒沢", tmp), ("", "confident"))
                reader.assert_not_called()
                self.assertEqual(retry_name(*args, low, "黒沢", tmp), ("鳶沢", "suggested"))
                reader.return_value = "「こんにちは」"
                self.assertEqual(retry_name(*args, low, "黒沢", tmp), ("", "rejected"))
            path = Path(tmp, "models", "vocr6", MODEL)
            path.parent.mkdir(parents=True)
            path.write_bytes(b"corrupt")
            self.assertEqual(retry_name(*args, low, "黒沢", tmp), ("", "unavailable"))
            with patch("urllib.request.urlopen") as url:
                url.return_value.__enter__.return_value.read.return_value = b"invalid"
                with self.assertRaises(ValueError):
                    install_reader(tmp)
            self.assertEqual(path.read_bytes(), b"corrupt")

    def test_cached_capture_keeps_original_and_alternative_separate(self):
        from PIL import Image
        from backend.post_ocr import join_ocr_lines_with_chars

        def row(text, y, conf):
            chars = [dict(char=c, bbox=[10+i*20, y, 30+i*20, y+20], conf=conf,
                          top_k=[(c, conf)]) for i, c in enumerate(text)]
            return dict(text=text, chars=chars)

        with tempfile.TemporaryDirectory() as tmp:
            p = main.Plugin()
            p.config = dict(ocr_mode="auto", enable_roi_cache=True, enable_vocr6_retry=True,
                            auto_ocr_fallback=False, enable_hud_filter=False)
            p.data_dir = tmp
            path = str(Path(tmp, "image.png"))
            Image.new("RGB", (400, 150)).save(path)
            name, body = row("黒沢みさき", 10, .5), row("「今日はいい天気だね」", 55, .9)
            p._capture_stable_frame = AsyncMock(return_value=path)
            p._publish_latest_capture = Mock(return_value=path)
            p._cleanup_file = Mock()
            p._diagnostic = Mock()
            p.analyze_text = AsyncMock(return_value={"raw_text": body["text"]})
            cache = p._get_roi_cache()
            for i in range(3):
                cache.update_from_capture("7", [
                    dict(speaker=True, bbox=[50, 420, 150, 440]),
                    dict(text=f"台詞{i}", bbox=[50, 470, 390, 530]),
                ], 1000, 667)
            roi = cache.capture_roi("7")
            self.assertIsNotNone(roi)
            with (patch.object(main, "meiki_ocr_engine", object()),
                  patch.object(main, "run_meiki_with_topk", return_value=[name, body]),
                  patch("backend.speaker_ocr.read_name", return_value="鳶沢みさき") as reader):
                result = asyncio.run(p.capture_and_analyze(app_id="7"))
            p._capture_stable_frame.assert_awaited_once_with(roi)
            reader.assert_called_once()
            self.assertEqual(result["ocr_speaker"], name["text"])
            self.assertEqual(result["ocr_speaker_suggestion"], "鳶沢みさき")
            text, evidence = join_ocr_lines_with_chars([body])
            p.analyze_text.assert_awaited_once_with(text, path, evidence)
            self.assertNotIn(name["text"], str(p._diagnostic.call_args_list))
            self.assertNotIn("_speaker_retry", result)

    def test_rank_names_requires_context_and_abstains_on_close_ties(self):
        from backend.speaker_candidates import rank_names
        box, other = (10, 10, 80, 30), (100, 10, 170, 30)
        dialogue = ((10, 45, 290, 65), "「今日はいい天気だね」", .95)
        name = (box, "Hideaki", .9)
        read = Mock(return_value="美咲")
        self.assertEqual(rank_names([(box, 60)], [name], read), "")
        self.assertEqual(rank_names([(box, 60)], [name, dialogue], read), "Hideaki")
        rows = [name, (other, "美咲", .9), dialogue]
        self.assertEqual(rank_names([(box, 60), (other, 58)], rows, read), "")
        read.assert_not_called()
        self.assertEqual(rank_names([(box, 60)], [dialogue], read), "美咲")
        read.assert_called_once_with(box)
        read.return_value = "Menu"
        self.assertEqual(rank_names([(box, 60)], [dialogue], read), "")

    def test_candidate_keeps_character_evidence_and_fails_closed(self):
        from PIL import Image
        from backend.speaker_ocr import SPOTTER

        def row(text, y):
            return dict(text=text, chars=[dict(char=c, bbox=[10+i*10, y, 20+i*10, y+20],
                                               conf=.95, top_k=[(c, .95)]) for i, c in enumerate(text)])

        with tempfile.TemporaryDirectory() as tmp:
            p = main.Plugin()
            p.data_dir = tmp
            p.config = dict(ocr_mode="bottom_40")
            path = str(Path(tmp, "frame.png"))
            Image.new("RGB", (400, 150)).save(path)
            rows = [row("Hideaki", 10), row("「今日はとてもいい天気だね」", 45)]
            with (patch.object(main, "meiki_ocr_engine", object()),
                  patch.object(main, "run_meiki_with_topk", return_value=rows)):
                def run():
                    return p._run_meiki_detailed(path, "crop")
                baseline = run()
                self.assertEqual(baseline["detector_status"], "off")
                p.config["enable_textspot_names"] = True
                self.assertEqual(run()["detector_status"], "missing")
                model = Path(tmp, "models", "vocr6", SPOTTER)
                model.parent.mkdir(parents=True)
                model.write_bytes(b"invalid")
                self.assertEqual(run()["detector_status"], "unavailable")
                with patch("backend.speaker_candidates.name_regions", return_value=[((10, 10, 80, 30), 60)]):
                    result = run()
                    with patch.object(main, "is_vertical_layout", return_value=True):
                        self.assertEqual(run()["detector_status"], "off")
                self.assertEqual(result["speaker_candidate"], "Hideaki")
                self.assertEqual(result["speaker"], "")
                for key in ("text", "chars", "results", "speaker_box"):
                    self.assertEqual(result[key], baseline[key])

    def test_same_line_and_prefix_suggestions_preserve_dialogue(self):
        from backend.speaker_candidates import suggest_name

        rgb = np.zeros((160, 640, 3), dtype=np.uint8)
        bounds = itemgetter("bbox")

        def make_row(text, x, y, w=200):
            return dict(text=text, bbox=[x, y, x+w, y+22],
                        chars=[dict(char=c, bbox=[x+i*12, y, x+12+i*12, y+22], conf=.95)
                               for i, c in enumerate(text)])

        with tempfile.TemporaryDirectory() as tmp:
            # Same-height label beside dialogue
            beside_rows = [make_row("向日アオイ", 20, 60, 80),
                           make_row("「あたらしいアオイが、べつルートで、まってるの!!」", 130, 60, 420)]
            self.assertEqual(suggest_name(rgb, beside_rows, bounds, tmp), ("向日アオイ", "suggested"))
            # Bracketed prefix & pre-quote prefix
            self.assertEqual(suggest_name(rgb, [make_row("【ギー】……ああ。そうだな。", 40, 60, 300)], bounds, tmp),
                             ("ギー", "suggested"))
            self.assertEqual(suggest_name(rgb, [make_row("青葉「……イライラするわね」", 40, 60, 300)], bounds, tmp),
                             ("青葉", "suggested"))
            # Abstain on quoted prose and particles
            self.assertEqual(suggest_name(rgb, [make_row("そして「……そう言った」", 40, 60, 300)], bounds, tmp),
                             ("", "missing"))
            self.assertEqual(suggest_name(rgb, [make_row("彼は「おはよう」と言った", 40, 60, 300)], bounds, tmp),
                             ("", "missing"))
            self.assertEqual(suggest_name(rgb, [make_row("あれは新開発した『YOUはSHOCK銃』だ。死", 40, 60, 340)], bounds, tmp),
                             ("", "missing"))
            self.assertEqual(suggest_name(rgb, [make_row("しおりをはさむ", 20, 60, 90),
                                                make_row("かけめぐることでしょう」", 130, 60, 300)], bounds, tmp),
                             ("", "missing"))

    def test_menu_and_status_screens_abstain(self):
        from backend.speaker_candidates import rank_names

        read = Mock(return_value="ぬウォール")
        menu_rows = [
            ([20, 20, 120, 42], "アイテム", .95),
            ([20, 50, 120, 72], "わざ", .95),
            ([20, 80, 150, 102], "冒険の記録", .95),
            ([20, 110, 180, 132], "モンスター図鑑", .95),
        ]
        self.assertEqual(rank_names([([20, 20, 120, 42], 60)], menu_rows, read), "")
        status_rows = [
            ([20, 20, 100, 42], "358/371", .95),
            ([20, 50, 120, 72], "ぬウォール", .95),
            ([20, 80, 90, 102], "Lv24", .95),
            ([20, 110, 100, 132], "323/340", .95),
        ]
        self.assertEqual(rank_names([([20, 50, 120, 72], 60)], status_rows, read), "")
        read.assert_not_called()

    def test_task21_regression_and_recovery_cases(self):
        from backend.speaker_candidates import rank_names

        # #124: hiragana name ending in で above quoted dialogue
        read = Mock(return_value="かなで")
        de_rows = [([153, 121, 216, 140], "かなで", .95), ([175, 150, 303, 172], "「翔ークン?」", .95)]
        self.assertEqual(rank_names([([156, 115, 228, 146], 62)], de_rows, read), "かなで")
        # #44: unmatched TextSpot8 + VOCR6 reading above quoted dialogue
        read.return_value = "シナモン"
        self.assertEqual(rank_names([([218, 90, 382, 133], 23)],
                                    [([262, 158, 754, 182], "「メーちゃんはほんとクールなネコだねぇ~」", .95)], read),
                         "シナモン")
        # #137: missing-dakuten high-conf MeikiOCR corrected by VOCR6
        read.return_value = "さんご"
        self.assertEqual(rank_names([([356, 147, 436, 176], 96)],
                                    [([361, 148, 426, 171], "さんこ", .78),
                                     ([295, 194, 646, 215], "「そうです。草花に水をあげてるんですよー」", .95)], read),
                         "さんご")
        # #139: mixed Japanese + alphanumeric name
        read.return_value = "クッキー4IS"
        self.assertEqual(rank_names([([147, 74, 317, 114], 23)],
                                    [([156, 79, 304, 106], "クッキー41S", .70),
                                     ([185, 109, 708, 140], "「うりゃあああ―――!!攻撃開始!しました!」", .95)], read),
                         "クッキー4IS")
        # #208: dialogue ending with closing quote + HUD buttons below
        self.assertEqual(rank_names([([96, 813, 232, 871], 33)],
                                    [([106, 818, 200, 859], "行人", .95),
                                     ([155, 880, 469, 924], "ああ、哲学者の」", .95),
                                     ([383, 1139, 468, 1161], "TSAVE", .95),
                                     ([526, 1139, 617, 1161], "*LOAD", .95)],
                                    Mock(return_value="行人")),
                         "行人")
        # #226: backlog screen must abstain
        self.assertEqual(rank_names([([422, 171, 561, 210], 50)],
                                    [([92, 25, 262, 53], "BACKLOG", .95),
                                     ([422, 171, 561, 210], "【李空】", .95),
                                     ([657, 171, 952, 209], "「―ないっ!?」", .95)],
                                    Mock(return_value="李空")),
                         "")

    def test_moderate_confidence_retry_requires_a_related_reading(self):
        from backend.speaker_candidates import rank_names

        box = (10, 10, 100, 32)
        dialogue = ((10, 46, 380, 68), "「今日はいい天気だね」", .95)
        for first, retry, expected in [
            ("さんこ", "さんご", "さんご"),
            ("ヒミコ", "ヒミ", "ヒミコ"),
            ("あかね", "かなで", "あかね"),
            ("クッキー41S", "クッキー4IS", "クッキー4IS"),
            ("クッキー41S", "クッキー42S", "クッキー41S"),
            ("ユニット1", "ユニットI", "ユニット1"),
            ("一葉く》", "葉", ""),
        ]:
            with self.subTest(first=first, retry=retry):
                rows = [(box, first, .75), dialogue]
                self.assertEqual(rank_names([(box, 60)], rows, lambda _: retry), expected)

    def test_retry_cannot_drop_a_confident_suffix(self):
        image = np.zeros((60, 120, 3), dtype=np.uint8)
        chars = [dict(char=c, conf=v) for c, v in zip("ヒミコ", [.35, .85, .82])]
        with patch("backend.speaker_ocr.read_name", return_value="ヒミ"):
            def retry():
                return retry_name(image, (0, 1, 100, 30), chars, "ヒミコ", "/unused")
            self.assertEqual(retry(), ("", "rejected"))
            chars[-1]["conf"] = .25
            self.assertEqual(retry(), ("ヒミ", "suggested"))

    def test_menu_skips_detector_inference(self):
        from backend.speaker_candidates import suggest_name
        rows = [dict(text="BACKLOG", chars=[dict(conf=.95)], bbox=[0, 0, 90, 20])]
        with patch("backend.speaker_candidates.name_regions") as detect:
            self.assertEqual(suggest_name(None, rows, itemgetter("bbox"), "/unused"),
                             ("", "abstained"))
            detect.assert_not_called()

    def test_chronological_game_memory_and_capture_recovery(self):
        # Replay identical events with and without learned geometry. The mock
        # analyzer receives the current crop only after capture has selected it.
        def simulate(tmp, enabled):
            p = main.Plugin()
            p.data_dir = tmp
            p.config = dict(ocr_mode="auto", enable_roi_cache=enabled)
            p._cleanup_file = Mock()
            p._publish_latest_capture = Mock()
            p._diagnostic = Mock()
            cache = p._get_roi_cache()
            calls = []

            async def capture(region):
                calls.append(region)
                return "frame"

            p._capture_stable_frame = capture

            def frame(i, game="A", empty=False, scale=1, narration=False):
                before = len(calls)

                async def analyze(path, policy, speaker_roi=None):
                    crop = calls[-1]
                    if crop:
                        self.assertEqual(policy, "crop")
                        width = round(crop["w"] * 10 * scale)
                        height = round(crop["h"] * 6 * scale)
                        if empty:
                            return {"error": "No text detected"}, [], width, height
                    else:
                        width, height = 1000 * scale, 600 * scale
                    result = {"raw_text": f"台詞です{i}"}
                    boxes = [dict(text=result["raw_text"], bbox=[120, 450, 800, 500])]
                    if not narration:
                        result["ocr_speaker"] = "花子"
                        boxes.append(dict(speaker=True, bbox=[60, 365, 140, 395]))
                    return result, boxes, width, height

                p._analyze_frame = analyze
                result = asyncio.run(p.capture_and_analyze(app_id=game))
                if narration:
                    self.assertNotIn("ocr_speaker", result)
                return calls[before:]

            for i in range(3):
                self.assertEqual(frame(i), [None])
            learned = cache.capture_roi("A")
            self.assertEqual(bool(learned), enabled)
            if enabled:
                self.assertLessEqual(learned["y"], 365 / 6)
            self.assertEqual(frame(3, game="B"), [None])
            self.assertEqual(frame(4, narration=True), [learned])
            self.assertEqual(frame(5), [learned])
            for i in (6, 7):
                self.assertEqual(frame(i, empty=True), [learned, None] if enabled else [None])
            self.assertIsNone(cache.capture_roi("A"))
            for i in (8, 9):
                self.assertEqual(frame(i), [None])
            self.assertEqual(frame(10, scale=2), [learned])
            self.assertIsNone(cache.capture_roi("A"))
            self.assertEqual(frame(11, scale=2), [None])
            if enabled:
                manual = dict(x=5, y=60, w=80, h=35, unit="percent")
                cache.set_manual_roi("A", manual)
                self.assertEqual(frame(12, empty=True), [manual])
                self.assertEqual(cache.capture_roi("A"), manual)
                self.assertIsNone(cache.capture_roi("B"))
            return len(calls), sum(x is not None for x in calls)

        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(simulate(tmp, False), (12, 0))
            self.assertEqual(simulate(tmp, True), (15, 6))

    def test_hybrid_reuses_proposals_and_readings_without_replacing_the_pilot(self):
        import backend.speaker_candidates as sc

        rgb = np.zeros((230, 960, 3), np.uint8)
        box = (45, 73, 125, 100)
        rows = [dict(text="あかね", bbox=box, chars=[dict(conf=.94)]),
                dict(text="「分かってないなあ、怖いから聞きたいんじゃない」",
                     bbox=[50, 110, 790, 140], chars=[dict(conf=.96)])]
        args = (rgb, rows, itemgetter("bbox"), "/unused")
        with patch.object(sc, "name_regions", return_value=[]) as detect:
            self.assertEqual(sc.suggest_name(*args), ("", "abstained"))
            self.assertEqual(sc.suggest_name(*args, hybrid=True), ("あかね", "hybrid_suggested"))
            self.assertEqual(detect.call_count, 2)
            rows[1]["text"] = "分かってないなあ、怖いから聞きたいんじゃない。"
            self.assertEqual(sc.suggest_name(*args, hybrid=True), ("", "abstained"))
            rows[1]["text"] = "「分かってないなあ、怖いから聞きたいんじゃない」"
            detect.return_value = [(box, 70)]
            with patch("backend.speaker_classifier.classify") as model:
                self.assertEqual(sc.suggest_name(*args, hybrid=True), ("あかね", "suggested"))
                model.assert_not_called()

        # Both paths try the same unmatched region when the first reading
        # is unusable. One frame must trigger only one ONNX call per asset.
        with (patch.object(sc, "name_regions", return_value=[(box, 70)]) as detect,
              patch.object(sc, "read_name", return_value="") as reader):
            self.assertEqual(sc.suggest_name(rgb, rows[1:], itemgetter("bbox"),
                                             "/unused", hybrid=True), ("", "abstained"))
            detect.assert_called_once()
            reader.assert_called_once()

    def test_classifier_missing_or_invalid_is_nonfatal(self):
        import backend.speaker_classifier as model
        from backend.speaker_candidates import suggest_name

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "speaker-v1.json")
            rows = [dict(text="「おはようございます」", bbox=[20, 40, 280, 65], chars=[dict(conf=.9)])]
            with (patch.object(model, "MODEL_PATH", path),
                  patch("backend.speaker_candidates.name_regions", return_value=[])):
                for payload in (None, b"{}", b'{"version":2}'):
                    if payload:
                        path.write_bytes(payload)
                    self.assertEqual(suggest_name(None, rows, itemgetter("bbox"), tmp, hybrid=True),
                                     ("", "classifier_unavailable"))

    def test_hybrid_requires_opt_in_bottom_40_and_layout(self):
        from PIL import Image
        p = main.Plugin()
        rows = [dict(text="「おはようございます」", chars=[
            dict(char=c, bbox=[10+i*12, 50, 22+i*12, 70], conf=.95)
            for i, c in enumerate("「おはようございます」")])]
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(main, "meiki_ocr_engine", object()),
              patch.object(main, "run_meiki_with_topk", return_value=rows),
              patch.object(main, "suggest_name", return_value=("", "abstained")) as suggest):
            path = str(Path(tmp, "frame.png"))
            Image.new("RGB", (400, 150)).save(path)
            p.data_dir = tmp
            for mode, layout, opted, expected in [
                    ("bottom_40", "crop", False, False), ("bottom_40", "crop", True, True),
                    ("bottom_40", True, True, False), ("bottom_30", "crop", True, False),
                    ("auto", "crop", True, True), ("auto", True, True, True),
                    ("fullscreen", True, True, True)]:
                p.config = dict(ocr_mode=mode, enable_textspot_names=True, enable_hybrid_speakers=opted)
                suggest.reset_mock()
                result = p._run_meiki_detailed(path, layout)
                suggest.assert_called_once()
                self.assertEqual(suggest.call_args.kwargs["hybrid"], expected)
                self.assertEqual(result["text"], rows[0]["text"])
            suggest.reset_mock()
            p.config.update(ocr_mode="bottom_40", enable_textspot_names=False)
            p._run_meiki_detailed(path, "crop")
            suggest.assert_not_called()

    def test_retry_top_two_margin_and_confidence_fallback(self):
        crop = np.zeros((60, 120, 3), np.uint8)
        for confidence, alternatives, triggered in [
                (.95, [("あ", .52), ("お", .44)], True),
                (.55, [("あ", .55), ("お", .20)], False),
                (.55, [("あ", .55)], True), (.55, None, True), (.95, [], False)]:
            chars = [dict(char="あ", conf=confidence, top_k=alternatives)]
            args = (crop, (12, 8, 80, 32), chars, "あ", "/unused")
            with patch("backend.speaker_ocr.read_name", return_value="お") as reader:
                retry_name(*args, use_margin=True)
                self.assertEqual(reader.called, triggered)
                reader.reset_mock()
                retry_name(*args)
                self.assertEqual(reader.called, confidence < .60)

    def test_cache_records_speaker_region_and_rejects_oversized_box(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = DialogueROICache(Path(tmp, "roi_cache.json"))
            for i in range(3):
                cache.update_from_capture("wide", [
                    dict(speaker=True, bbox=[140, 440, 260, 480]),
                    dict(text=f"「台詞{i}」", bbox=[150, 520, 620, 560]),
                ], 1280, 720)
            roi = cache.capture_roi("wide")
            spk = cache.get_speaker_region("wide")
            self.assertIsNotNone(roi)
            self.assertIsNotNone(spk)
            self.assertEqual(roi["x"], 0.0)
            self.assertEqual(roi["w"], 100.0)
            self.assertLessEqual(spk["y"], 440 / 7.2)

            # UI-heavy scatter (>55% height/area) must not lock an arbitrary ROI.
            for i in range(3):
                cache.update_from_capture("huge", [
                    dict(text=f"上部テキスト{i}", bbox=[80, 80, 900, 120]),
                    dict(text=f"下部テキスト{i}", bbox=[80, 560, 900, 610]),
                ], 1280, 720)
            self.assertIsNone(cache.capture_roi("huge"))

    def test_suggest_name_exports_winning_candidate_box(self):
        import backend.speaker_candidates as sc
        rgb = np.zeros((230, 960, 3), np.uint8)
        box = [45, 73, 125, 100]
        rows = [
            dict(text="あかね", bbox=box, chars=[dict(conf=.94)]),
            dict(text="「分かってないなあ、怖いから聞きたいんじゃない」", bbox=[50, 110, 790, 140], chars=[dict(conf=.96)]),
        ]
        boxes = []
        with patch.object(sc, "name_regions", return_value=[(tuple(box), 70)]), \
             patch.object(sc, "read_name", return_value=""):
            name, status = sc.suggest_name(rgb, rows, itemgetter("bbox"), "/unused", box_out=boxes)
        self.assertEqual((name, status), ("あかね", "suggested"))
        self.assertEqual(boxes, [box])

    def test_yolox_missing_or_corrupt_is_nonfatal_and_adaptive_crop_recovers_left_clip(self):
        from backend.speaker_yolox import YOLOX_MODEL, adaptive_read, detect_speaker

        rgb = np.zeros((256, 960, 3), np.uint8)
        rows = [dict(text="「お帰りなさいませ」", bbox=[180, 120, 760, 160], chars=[dict(conf=.95)])]
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(detect_speaker(rgb, rows, itemgetter("bbox"), tmp), ("", "missing"))
            ypath = Path(tmp, "models", "yolox", YOLOX_MODEL)
            ypath.parent.mkdir(parents=True)
            ypath.write_bytes(b"corrupt")
            self.assertEqual(detect_speaker(rgb, rows, itemgetter("bbox"), tmp), ("", "unavailable"))

            # When orig clips a wide left kanji, adaptive expansion triggers and extends cleanly.
            calls = []
            def mock_read(rect):
                calls.append(rect)
                # orig & sym box start at x=200; left/wide expand further left
                return "沢渡ココ" if rect[0] < 180 else "渡ココ"

            name, info = adaptive_read(rgb, (200, 40, 320, 80), mock_read)
            self.assertEqual(name, "沢渡ココ")
            self.assertTrue(info["extended"])
            self.assertEqual(len(calls), 4)

            # Quoted dialogue lines must never be accepted as speaker names.
            q_calls = []
            q_name, q_info = adaptive_read(rgb, (200, 40, 360, 80), lambda r: (q_calls.append(r) or "「おっきな足！"))
            self.assertEqual(q_name, "")
            self.assertTrue(q_info.get("rejected_quote"))
            self.assertEqual(len(q_calls), 2)

    def test_cached_speaker_region_recovers_when_yolox_missing_with_dialogue_evidence(self):
        from backend.speaker_yolox import detect_speaker

        rgb = np.zeros((256, 960, 3), np.uint8)
        rows = [dict(text="「今日はいい天気だね」", bbox=[150, 120, 720, 160], chars=[dict(conf=.95)])]
        spk_roi = {"x": 10.0, "y": 15.0, "w": 15.0, "h": 15.0, "unit": "percent"}
        with tempfile.TemporaryDirectory() as tmp:
            name, status = detect_speaker(
                rgb, rows, itemgetter("bbox"), tmp,
                read_fn=lambda r: "あかね",
                cached_speaker_roi=spk_roi,
            )
            self.assertEqual((name, status), ("あかね", "memory_suggested"))

            menu_rows = [dict(text="BACKLOG", bbox=[40, 20, 140, 40], chars=[dict(conf=.95)])]
            self.assertEqual(
                detect_speaker(rgb, menu_rows, itemgetter("bbox"), tmp, read_fn=lambda r: "設定", cached_speaker_roi=spk_roi),
                ("", "missing"),
            )

    def test_worker_ipc_forwards_validated_speaker_roi_without_shared_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = main.Plugin()
            plugin.data_dir = tmp
            plugin.config = dict(ocr_mode="bottom_40", enable_roi_cache=True)
            cache = plugin._get_roi_cache()
            # Populate learned v2 ROI + speaker_region across 3 distinct dialogue frames.
            for idx in range(3):
                cache.update_from_capture(
                    "APP1",
                    [
                        {"speaker": True, "bbox": [128, 475, 307, 518]},
                        {"text": f"「今日はいい天気だね {idx}」", "bbox": [128, 525, 920, 575]},
                    ],
                    1280,
                    720,
                )

            plugin._capture_stable_frame = AsyncMock(return_value="tmp.png")
            plugin._analyze_frame = AsyncMock(return_value=({"raw_text": "台詞"}, [], 1280, 320))
            plugin._cleanup_file = Mock()
            plugin._publish_latest_capture = Mock(return_value="tmp.png")

            asyncio.run(plugin.capture_and_analyze(app_id="APP1"))
            args = plugin._analyze_frame.await_args.args
            self.assertEqual(len(args), 3)
            self.assertEqual(args[:2], ("tmp.png", "crop"))
            expected_rel_y = (cache.get_speaker_region("APP1")["y"] - 60.0) / 40.0 * 100.0
            self.assertAlmostEqual(args[2]["x"], 7.0, delta=0.2)
            self.assertAlmostEqual(args[2]["y"], expected_rel_y, delta=0.2)
            self.assertEqual(args[2]["unit"], "percent")
            self.assertFalse(hasattr(plugin, "_active_speaker_roi"))

            # Frozen worker forwarding normalizes coordinates and strips invalid payloads.
            p_worker = main.Plugin()
            p_worker.data_dir = tmp
            p_worker.config = dict(ocr_mode="bottom_40")
            p_worker._worker_call = AsyncMock(return_value=({"raw_text": "台詞"}, [], 1280, 320))
            with patch.object(main.sys, "frozen", True, create=True):
                asyncio.run(p_worker._analyze_frame("tmp.png", "crop", {"x": -5.0, "y": 12.0, "w": 20.0, "h": 10.0, "unit": "percent"}))
                w_args = p_worker._worker_call.await_args.args
                self.assertEqual(w_args[0:3], ("_analyze_frame", "tmp.png", "crop"))
                self.assertEqual(w_args[3], {"x": 0.0, "y": 12.0, "w": 15.0, "h": 10.0, "unit": "percent"})
                asyncio.run(p_worker._analyze_frame("tmp.png", "crop", {"x": float("nan"), "y": 0, "w": 10, "h": 10}))
                self.assertEqual(p_worker._worker_call.await_args.args, ("_analyze_frame", "tmp.png", "crop"))

    def test_yolox_menu_routing_recovers_short_dialogue_lines_and_blocks_backlog(self):
        from backend.speaker_candidates import suggest_name

        rgb = np.zeros((288, 1280, 3), dtype=np.uint8)
        rows_ab = [
            dict(text="音無", bbox=[285, 96, 338, 118], chars=[dict(conf=0.9)]),
            dict(text="(って、全員女性!?)", bbox=[301, 139, 551, 164], chars=[dict(conf=0.9)]),
            dict(text="O.SAVE", bbox=[415, 263, 459, 274], chars=[dict(conf=0.9)]),
            dict(text="HSAVE", bbox=[563, 263, 612, 274], chars=[dict(conf=0.9)]),
        ]
        rows_backlog = [
            dict(text="BACKLOG", bbox=[40, 20, 140, 40], chars=[dict(conf=0.95)]),
            dict(text="(って、全員女性!?)", bbox=[301, 139, 551, 164], chars=[dict(conf=0.9)]),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "models/vocr6").mkdir(parents=True)
            (Path(tmp, "models/vocr6") / "textspot8_int8.onnx").write_bytes(b"stub")
            with patch("backend.speaker_yolox.detect_speaker", return_value=("音無", "yolox_suggested")) as det:
                self.assertEqual(suggest_name(rgb, rows_ab, itemgetter("bbox"), tmp, yolox=True), ("音無", "yolox_suggested"))
                self.assertEqual(det.call_count, 1)
                self.assertEqual(suggest_name(rgb, rows_backlog, itemgetter("bbox"), tmp, yolox=True), ("", "abstained"))
                self.assertEqual(det.call_count, 1)

    def test_yolox_installer_manifest_verification_and_fallback(self):
        import hashlib
        import io
        from backend import speaker_yolox as sy

        payload = b"yolox-test-binary"
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            p = main.Plugin()
            p.data_dir = tmp
            with patch.dict(sy.ASSETS, {sy.YOLOX_MODEL: (len(payload), digest)}):
                st = asyncio.run(p.get_yolox_status())
                self.assertFalse(st["installed"])
                self.assertEqual(st["error"], "missing")

                with patch("urllib.request.urlopen", return_value=io.BytesIO(b"tampered")):
                    bad = asyncio.run(p.install_yolox())
                    self.assertIn("error", bad)
                    self.assertFalse(Path(tmp, "models/yolox", sy.YOLOX_MODEL).exists())

                with patch("urllib.request.urlopen", return_value=io.BytesIO(payload)):
                    ok = asyncio.run(p.install_yolox())
                    self.assertTrue(ok.get("ok"))
                    self.assertTrue(ok.get("verified"))
                    self.assertEqual(ok.get("percent"), 100)

    def test_yolox_upgrade_from_v3_lite_preserves_offline_fallback(self):
        import hashlib
        import io
        from backend import speaker_yolox as sy

        old_payload = b"yolox-v3-binary"
        new_payload = b"yolox-v5-binary"
        assets = {
            sy.YOLOX_V3_MODEL: (len(old_payload), hashlib.sha256(old_payload).hexdigest()),
            sy.YOLOX_MODEL: (len(new_payload), hashlib.sha256(new_payload).hexdigest()),
        }

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp, "models/yolox")
            folder.mkdir(parents=True)
            (folder / sy.YOLOX_V3_MODEL).write_bytes(old_payload)
            p = main.Plugin()
            p.data_dir = tmp
            with patch.dict(sy.ASSETS, assets):
                st = asyncio.run(p.get_yolox_status())
                self.assertEqual(st["version"], "v3-lite")
                self.assertEqual(st["latest_version"], "v5-lite")
                self.assertTrue(st["verified"])
                self.assertTrue(st["update_available"])

                with patch("urllib.request.urlopen", side_effect=OSError("offline")):
                    failed = asyncio.run(p.install_yolox())
                    self.assertIn("error", failed)
                    self.assertFalse(failed.get("ok"))
                    self.assertTrue(failed["verified"])
                    self.assertEqual(failed["version"], "v3-lite")
                    self.assertTrue(failed["update_available"])
                    self.assertEqual(failed["percent"], 100)
                    self.assertEqual(sy.detector_path(tmp).name, sy.YOLOX_V3_MODEL)

                with patch("urllib.request.urlopen", return_value=io.BytesIO(new_payload)):
                    upgraded = asyncio.run(p.install_yolox())
                    self.assertTrue(upgraded.get("ok"))
                    self.assertTrue(upgraded["verified"])
                    self.assertEqual(upgraded["version"], "v5-lite")
                    self.assertFalse(upgraded["update_available"])
                    self.assertEqual(upgraded["percent"], 100)
                    self.assertEqual(sy.detector_path(tmp).name, sy.YOLOX_MODEL)
                    st_after = asyncio.run(p.get_yolox_status())
                    self.assertEqual(st_after["version"], "v5-lite")
                    self.assertFalse(st_after["update_available"])
