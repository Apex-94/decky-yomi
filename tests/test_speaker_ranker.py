"""Check evidence isolation, frame competition and the frozen cascade."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    from train_speaker_ranker import candidates, probabilities, suggest


class SpeakerRankerTests(unittest.TestCase):
    def setUp(self):
        self.vec = [0.] * 26
        self.vec[19] = 1.
        self.rows = [["花》", self.vec, ["花", "花", "風", ""], 0.]]
        self.models = {"layout": {"w": [0.] * 26, "bias": 0.},
                       "fusion": {"w": [0.] * 32, "bias": 5.}}

    def test_views_require_consensus_and_dialogue(self):
        self.assertEqual(list(candidates(self.rows * 2, "fusion")), ["花"])
        self.assertFalse(candidates(self.rows, "layout"))
        self.vec[19] = 0.
        self.assertFalse(candidates(self.rows, "fusion"))

    def test_null_and_competition_are_per_frame(self):
        p = probabilities(np.zeros(3), np.array([0, 0, 2]))
        np.testing.assert_allclose(p, [1/3, 1/3, 1/2])

    def test_existing_outputs_and_guards(self):
        for eligible, menu, pilot, expected in [(True, False, "", "花"), (True, False, "空", "空"),
                                                (False, False, "", ""), (True, True, "", "")]:
            self.assertEqual(suggest(self.rows, self.models, eligible=eligible, menu=menu, pilot=pilot), expected)

    def test_uncertain_association_blocks_confident_spelling(self):
        self.rows[0][0] = "花"
        self.assertEqual(suggest(self.rows, self.models, eligible=True, menu=False, pilot=""), "")
