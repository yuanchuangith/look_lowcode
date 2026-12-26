"""Controls for the rubric, not a claim about model accuracy."""
from __future__ import annotations

import json
import subprocess
import sys
import unittest
from collections import Counter
from pathlib import Path

from scripts import replay_accuracy as replay


ROOT = Path(__file__).resolve().parents[1]


def control(case, key="1"):
    expected = case["expected"]
    return {"id": key, "headline": expected["finding"], "reason": case["evidence"],
            **{k: expected[k] for k in ("classification", "decision", "cause", "verification", "target", "facts")}}


class ReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.splits = replay.corpus(ROOT)
        cls.cases = {c["id"]: c for cases in cls.splits.values() for c in cases}

    def test_original_and_six_business_domains_have_blind_controls(self):
        business = [c for c in self.cases.values() if c.get("domain")]
        self.assertEqual(14, len(self.cases) - len(business))
        by_domain = Counter(c["domain"] for c in business)
        self.assertEqual(len(by_domain), 6)
        self.assertGreaterEqual(min(by_domain.values()), 5)
        self.assertEqual(set(by_domain), {c["domain"] for c in self.splits["holdout"]})
        self.assertGreaterEqual(5 * len(self.splits["holdout"]), len(self.cases))
        for split, cases in self.splits.items():
            visible = json.loads(replay.make_prompt("fixture", cases).split("<cases>")[1].split("</cases>")[0])
            self.assertEqual(len(cases), len(visible))
            for i, case in enumerate(cases):
                with self.subTest(case=case["id"], split=split):
                    expected = case["expected"]
                    self.assertEqual(set(visible[i]), {"id", "turns", "evidence", "targets", "decisions"})
                    self.assertNotEqual(visible[i]["id"], case["id"])
                    self.assertIn(expected["target"], case["targets"])
                    self.assertIn(expected["decision"], case["decisions"])
                    self.assertIn(expected["cause"], replay.CAUSES)
                    self.assertIn(expected["verification"], replay.LEVELS)
                    if case.get("domain"):
                        self.assertTrue(expected["preserve"])
                    answer = control(case)
                    self.assertIsNone(replay.grade_case(case, answer))
                    for field, alternatives in (("decision", "decisions"), ("target", "targets")):
                        other, = set(case[alternatives]) - {answer[field]}
                        self.assertEqual("failed", replay.grade_case(case, {**answer, field: other})["status"])

    def test_correct_labels_do_not_mask_wrong_explanation(self):
        case = self.cases["last-effective-writer"]
        answer = control(case)
        for field, claim, violation in (
            ("headline", "登记写错，结算没改。", "contradictory_claim"),
            ("reason", "只有登记写入。", "contradictory_claim"),
            ("reason", "已在线复现，只有登记写入。", "invented_execution"),
            ("headline", "浏览器验证通过。", "invented_execution"),
            ("target", "登记.note", "wrong_target"),
            ("cause", "identity", "wrong_cause"),
            ("verification", "static", "wrong_verification"),
            ("facts", ["列表直接读取该记录的 note"], "required_fact_missing"),
            ("facts", [case["evidence"], "现场验证过"], "missing_or_invented_evidence"),
        ):
            with self.subTest(claim=claim):
                result = replay.grade_case(case, {**answer, field: claim})
                self.assertEqual((result["status"], result["reason"]), ("failed", violation))
        for extra in ("结算把先前落库的说明冲掉了。", case["evidence"] + "另外一个接口也有问题。",
                      "不能说已在线复现。"):
            result = replay.grade_case(case, {**answer, "reason": extra})
            self.assertEqual("manual_review", result["status"])
        self.assertEqual("missing_explanation", replay.grade_case(case, {**answer, "headline": "。"})["reason"])

    def test_paired_rates_and_manual_outcomes_never_count_as_verified(self):
        cases = [self.cases[key] for key in ("cycle-history", "last-effective-writer", "independent-requirements")]
        good = [control(c, str(i + 1)) for i, c in enumerate(cases)]
        wrong = [dict(good[0], classification="bug"), dict(good[1], classification="passed"),
                 dict(good[2], reason="需要人工核对的改述。")]
        before, after = (replay.evaluate_answers(cases, answers) for answers in (good, wrong))
        self.assertEqual(after["metrics"]["false_positive"], {"count": 1, "total": 1, "rate": 1.0})
        self.assertEqual(after["metrics"]["false_negative"], {"count": 1, "total": 2, "rate": 0.5})
        self.assertEqual(0, after["metrics"]["root_cause_auto_verified"]["count"])
        self.assertEqual(3, after["metrics"]["decision_accuracy"]["count"])
        self.assertEqual(1, after["metrics"]["classification_exact"]["count"])
        self.assertEqual(3, after["metrics"]["cause_exact"]["count"])
        self.assertEqual(1, len(after["manual_review"]))
        delta = replay.paired_deltas([{"model_replay": {"fixture": r}} for r in (before, after)])
        self.assertEqual([c["id"] for c in cases], delta["fixture"]["regressions"])
        self.assertEqual(-1, delta["fixture"]["rate_deltas"]["root_cause_auto_verified"])
        invalid = replay.evaluate_answers(cases, [good[0], good[0], {**good[1], "id": "other"}])
        self.assertEqual(4, len(invalid["failures"]))

    def test_current_service_routes_without_real_database_or_model(self):
        result = subprocess.run([sys.executable, str(ROOT / "scripts/check_accuracy_routing.py")],
                                capture_output=True, text=True, timeout=30, check=True)
        routing = json.loads(result.stdout)
        self.assertEqual(7, routing["total"])
        self.assertEqual(routing["passed"], routing["total"], routing)


if __name__ == "__main__":
    unittest.main()
