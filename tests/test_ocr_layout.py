import unittest
from operator import itemgetter

from backend.ocr_layout import filter_menu_groups, split_nameplate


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
