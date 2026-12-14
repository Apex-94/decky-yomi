import unittest
from operator import itemgetter

from backend.ocr_layout import (filter_dialogue_extras, filter_menu_groups, recover_next_reply,
                                split_nameplate, vertical_split)


class DialogueLayoutTest(unittest.TestCase):
    def test_detached_label_stays_recoverable(self):
        label = dict(text="【千夏】", bounds=[90, 450, 160, 470])
        body = dict(text="「買い物に行こうよ」", bounds=[100, 480, 300, 500])
        boxes = [label, body]
        self.assertEqual(split_nameplate(boxes, itemgetter("bounds"), 720), (label["text"], [body]))
        for other in (dict(label, text="今日は"), dict(label, is_vertical=True),
                      dict(label, bounds=None), dict(label, bounds=[90, 100, 160, 120])):
            boxes = [other, body]
            self.assertEqual(split_nameplate(boxes, itemgetter("bounds"), 720), ("", boxes))

    def test_separate_small_hud_group_preserves_dialogue_mentioning_controls(self):
        body = [dict(text="メニューを開いて", bounds=[100, 500, 340, 520]),
                dict(text="スキップを選ぶ。", bounds=[100, 530, 340, 550])]
        side = [dict(text="項目", bounds=[500, y, 530, y + 12]) for y in (500, 520, 540)]
        footer = [dict(text="操作", bounds=[x, 670, x + 30, 682]) for x in (80, 190, 300)]
        for group in (side, footer):
            boxes = body + group
            self.assertEqual(filter_menu_groups(boxes, itemgetter("bounds"), 720), body)
            boxes[0] = dict(body[0], is_vertical=True)
            self.assertEqual(filter_menu_groups(boxes, itemgetter("bounds"), 720), boxes)

    def test_vertical_cut_uses_clear_gap_near_center(self):
        chars = [{"bbox": [0, y, 18, y + 18]} for y in range(0, 400, 20)]
        column = dict(chars=chars, is_vertical=True)
        self.assertEqual(vertical_split(column, 0, 398), 199)
        self.assertIsNone(vertical_split(dict(column, is_vertical=False), 0, 398))
        self.assertIsNone(vertical_split(dict(column, chars=chars[:5]), 0, 98))
        for char in chars:
            char["bbox"][3] += 3
        self.assertIsNone(vertical_split(column, 0, 401))

    def test_recover_aligned_reply_with_absolute_coordinates(self):
        import numpy as np
        image = np.zeros((500, 400, 3), dtype=np.uint8)
        lines = [dict(text="「今日は", bounds=[20, 10, 380, 30]),
                 dict(text="晴れ。」", bounds=[18, 40, 110, 60])]
        reply = dict(text="「え？」", bounds=[21, 10, 91, 30],
                     chars=[dict(bbox=[21, 10, 35, 30], conf=0.8)])
        def probe(row):
            self.assertEqual(row.shape, (40, 400, 3))
            return [dict(reply, text="メニュー"), dict(reply, bounds=[180, 10, 250, 30]), reply]
        result = recover_next_reply(lines, itemgetter("bounds"), image, probe)
        self.assertEqual(result, lines + [reply])
        self.assertEqual(reply["chars"][0]["bbox"], [21, 70, 35, 90])
        lines[-1]["text"] = "まだ続く"
        self.assertIs(recover_next_reply(lines, itemgetter("bounds"), image, self.fail), lines)

    def test_inline_speaker_requires_hanging_indent(self):
        text = "山田「駅まで"
        chars = [dict(char=c, bbox=[20*i, 440, 20*i+20, 460]) for i, c in enumerate(text)]
        first = dict(text=text, bounds=[0, 440, 120, 460], chars=chars)
        second = dict(text="歩こう」", bounds=[60, 470, 140, 490])
        speaker, lines = split_nameplate([first, second], itemgetter("bounds"), 600)
        self.assertEqual(speaker, "山田")
        self.assertEqual(lines[0]["text"], "「駅まで")
        self.assertEqual(lines[0]["chars"], chars[2:])
        second["bounds"][0] = 0
        self.assertFalse(split_nameplate([first, second], itemgetter("bounds"), 600)[0])

    def test_short_reply_and_offset_tab(self):
        name = dict(text="香織", bounds=[110, 400, 150, 420])
        short = dict(text="「うん」", bounds=[100, 435, 180, 455])
        self.assertEqual(split_nameplate([name, short], itemgetter("bounds"), 600), ("香織", [short]))
        name["bounds"] = [10, 400, 50, 420]
        body = [dict(text="買い物の帰りに", bounds=[150, 445, 290, 465]),
                dict(text="駅に寄ります。", bounds=[150, 475, 290, 495])]
        self.assertEqual(split_nameplate([name, *body], itemgetter("bounds"), 600), ("香織", body))
        self.assertFalse(split_nameplate([name, body[0]], itemgetter("bounds"), 600)[0])

    def test_parallel_subtitles_need_a_completed_japanese_line(self):
        jp = dict(text="いつかまたここで会いましょう。", bounds=[50, 430, 390, 450])
        translation = dict(text="希望有一天，我們可以在這裡再次見面。", bounds=[50, 460, 410, 480])
        def filtered(*rows):
            return filter_dialogue_extras(list(rows), itemgetter("bounds"), 600)
        self.assertEqual(filtered(jp, translation), [jp])
        self.assertEqual(filtered(translation), [translation])
        for other in (dict(translation, text="東京都立中央図書館"),
                      dict(translation, text="東京都千代田区丸之内中央郵便局"),
                      dict(translation, text="東京都新宿区の出身です。"),
                      dict(translation, is_vertical=True)):
            self.assertEqual(filtered(jp, other), [jp, other])
        unfinished = dict(jp, text="さてこれから向かうのは")
        self.assertEqual(filtered(unfinished, translation), [unfinished, translation])

    def test_low_confidence_decoration_needs_separate_body_rows(self):
        top = dict(text="いつもここから", bounds=[200, 420, 380, 440])
        bottom = dict(text="出発します。", bounds=[200, 450, 380, 470])
        logo = dict(text="冒険物語", bounds=[10, 430, 150, 460], chars=[dict(conf=.5)])
        boxes = [top, logo, bottom]
        self.assertEqual(filter_dialogue_extras(boxes, itemgetter("bounds"), 600), [top, bottom])
        logo["chars"][0]["conf"] = .95
        self.assertEqual(filter_dialogue_extras(boxes, itemgetter("bounds"), 600), boxes)

    def test_unquoted_reply_needs_visual_separation(self):
        label = dict(text="鈴木", bounds=[50, 400, 90, 420])
        body = dict(text="みんなによろしくね", bounds=[65, 435, 245, 455])
        self.assertEqual(split_nameplate([label, body], itemgetter("bounds"), 600), ("鈴木", [body]))
        for other in (dict(label, bounds=[50, 410, 90, 430]), dict(label, text="鈴木の")):
            self.assertFalse(split_nameplate([other, body], itemgetter("bounds"), 600)[0])

    def test_quoted_ellipsis_and_ascii_bracketed_nameplates(self):
        name = dict(text="さくら", bounds=[317, 163, 373, 184])
        ellipsis = dict(text="「0..000|", bounds=[284, 196, 338, 215])
        self.assertEqual(split_nameplate([name, ellipsis], itemgetter("bounds"), 300, cropped=True),
                         ("さくら", [ellipsis]))
        ascii_tab = dict(text="[Jack?]", bounds=[180, 140, 250, 162])
        quote = dict(text="「本当なのか？」", bounds=[240, 174, 420, 196])
        self.assertEqual(split_nameplate([ascii_tab, quote], itemgetter("bounds"), 300, cropped=True),
                         ("[Jack?]", [quote]))

    def test_hud_filter_keeps_quoted_ellipsis_dialogue(self):
        from backend.post_ocr import filter_hud_and_ui_boxes
        boxes = [
            {"text": "さくら", "chars": [{"char": c, "bbox": [317 + i * 18, 163, 335 + i * 18, 184]} for i, c in enumerate("さくら")]},
            {"text": "「0..000|", "chars": [{"char": c, "bbox": [284 + i * 7, 196, 291 + i * 7, 215]} for i, c in enumerate("「0..000|")]},
        ]
        kept = filter_hud_and_ui_boxes(boxes, img_w=1280, img_h=300)
        self.assertEqual([b["text"] for b in kept], ["さくら", "「0..000|"])
