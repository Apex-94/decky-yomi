"""Safety properties of the offline hybrid experiment."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "scripts"), *sys.path]):
    from validate_speakers import annotate, metrics, rank, retry_stats


class HybridEvaluationTests(unittest.TestCase):
    @staticmethod
    def candidate(name="明日香", quoted=True, logit=4):
        features = [0.] * 26
        features[0] = logit
        features[19] = float(quoted)
        return name, features

    def test_retry_regression_is_counted_separately(self):
        rows = [dict(split="花子", ref="花子", alternative="花", retry=True),
                dict(split="美", ref="美咲", alternative="美咲", retry=True),
                dict(split="美", ref="美咲", alternative="", retry=True)]
        self.assertEqual(retry_stats(rows, "retry"), dict(attempts=3, fix=1, harm=1))

    def test_zero_candidates_do_not_disappear_from_denominators(self):
        rows = [dict(ref="真琴", proposal=""), dict(ref="", proposal=""),
                dict(ref=None, proposal="")]
        self.assertEqual(metrics(rows, "proposal"), dict(miss=1, absent_ok=1))

    def test_requires_quoted_dialogue_and_distinct_runner_up_margin(self):
        model = dict(w=[1.], bias=0.)
        for name in ("???", "一葉く》", "今日は。"):
            self.assertEqual(rank([self.candidate(name)], model)[0], "")
        self.assertEqual(rank([self.candidate(quoted=False)], model)[0], "")
        self.assertEqual(rank([self.candidate(), self.candidate()], model)[0], "明日香")
        rows = []
        for split, proposal, menu, eligible, candidates in [
                ("千夏", "", False, False, [self.candidate()]),
                ("", "美咲", False, True, [self.candidate()]),
                ("", "", True, True, [self.candidate()]),
                ("", "", False, False, [self.candidate()]),
                ("", "", False, True, [self.candidate(), self.candidate("悠", logit=3)]),
                ("", "", False, True, [self.candidate()])]:
            rows.append(dict(split=split, proposal=proposal, menu=menu, eligible=eligible,
                             confidence=None, margin=None, full=candidates))
        annotate(rows, {"full": model})
        self.assertEqual([r["full_60_20"] for r in rows], ["千夏", "美咲", "", "", "", "明日香"])
        self.assertEqual([r["split"] for r in rows], ["千夏", "", "", "", "", ""])
