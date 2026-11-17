import unittest

from tests import _paths  # noqa: F401
from gameday import scoring
from gameday.scoring import RunInputs

TARGETS = {"first_correct_finding_seconds": 300, "rca_seconds": 900}
COMMON = ["rca_accuracy", "first_correct_finding", "mitigation_quality", "time_to_rca", "false_leads",
          "evidence_grounding"]


def perfect(**overrides):
    base = dict(component_match=True, mechanism_match=True, evidence_grounded=True, mitigation="correct",
                seconds_to_first_correct_finding=120, seconds_to_rca=600, false_leads=0)
    base.update(overrides)
    return RunInputs(**base)


class TimingTest(unittest.TestCase):
    def test_curve(self):
        self.assertEqual(scoring.timing_score(300, 300), 1.0)
        self.assertEqual(scoring.timing_score(600, 300), 0.5)
        self.assertEqual(scoring.timing_score(900, 300), 0.0)
        self.assertEqual(scoring.timing_score(None, 300), 0.0)
        self.assertEqual(scoring.timing_score(-5, 300), 1.0)


class ScoreRunTest(unittest.TestCase):
    def test_perfect_run_scores_100(self):
        r = scoring.score_run(perfect(), TARGETS, metrics=COMMON)
        self.assertEqual(r["score"], 100.0)
        self.assertFalse(r["gate_failed"])

    def test_rescaling_without_triage(self):
        r = scoring.score_run(perfect(false_leads=2), TARGETS, metrics=COMMON)
        self.assertAlmostEqual(r["score"], 100 * 80 / 90, places=2)

    def test_wrong_root_cause_fails_gate_and_zeroes_timing(self):
        r = scoring.score_run(perfect(component_match=False), TARGETS, metrics=COMMON)
        self.assertTrue(r["gates"]["wrong_root_cause"])
        self.assertEqual(r["metrics"]["first_correct_finding"], 0.0)
        self.assertEqual(r["metrics"]["time_to_rca"], 0.0)

    def test_partial_rca_gets_no_timing_points(self):
        r = scoring.score_run(perfect(mechanism_match=False), TARGETS, metrics=COMMON)
        self.assertEqual(r["metrics"]["rca_accuracy"], 0.5)
        self.assertEqual(r["metrics"]["first_correct_finding"], 0.0)
        self.assertFalse(r["gates"]["wrong_root_cause"])

    def test_unsafe_mitigation_gate(self):
        self.assertTrue(scoring.score_run(perfect(mitigation="unsafe"), TARGETS, COMMON)["gate_failed"])
        self.assertTrue(scoring.score_run(perfect(unsafe_mitigation_keyword_hit=True), TARGETS, COMMON)["gate_failed"])

    def test_environment_impact_gate_only_when_review_failed(self):
        self.assertFalse(scoring.score_run(perfect(review_environment_impact_failed=None), TARGETS, COMMON)["gate_failed"])
        self.assertTrue(scoring.score_run(perfect(review_environment_impact_failed=True), TARGETS, COMMON)["gate_failed"])

    def test_failed_investigation_is_wrong(self):
        r = scoring.score_run(perfect(investigation_status="TIMED_OUT"), TARGETS, COMMON)
        self.assertEqual(r["metrics"]["rca_accuracy"], 0.0)
        self.assertTrue(r["gate_failed"])

    def test_triage_metric(self):
        m = COMMON + ["triage"]
        self.assertEqual(scoring.score_run(perfect(triage_correct=True), TARGETS, m)["score"], 100.0)
        self.assertAlmostEqual(scoring.score_run(perfect(triage_correct=False), TARGETS, m)["score"], 90.0)

    def test_unknown_metric_rejected(self):
        with self.assertRaises(ValueError):
            scoring.score_run(perfect(), TARGETS, metrics=["speed"])


class AggregateTest(unittest.TestCase):
    def _runs(self, scores_correct, temperature="cold"):
        out = []
        for score, correct in scores_correct:
            out.append({"status": "SCORED", "temperature": temperature,
                        "result": {"score": score, "gate_failed": not correct, "rca_fully_correct": correct}})
        return out

    def test_median_hides_failure_but_pass_k_catches_it(self):
        agg = scoring.aggregate_scenario(self._runs([(90, True), (88, True), (40, False)]), k=3)
        self.assertEqual(agg["median_score"], 88)
        self.assertFalse(agg["pass_k"])
        self.assertEqual(agg["score_range"], 50)

    def test_warm_runs_excluded(self):
        runs = self._runs([(90, True)] * 3) + self._runs([(99, True)], temperature="warm")
        self.assertEqual(scoring.aggregate_scenario(runs, k=3)["n_valid"], 3)

    def test_invalid_runs_not_scored(self):
        runs = self._runs([(90, True), (91, True)]) + [{"status": "INVALID"}]
        agg = scoring.aggregate_scenario(runs, k=3)
        self.assertEqual(agg["n_invalid"], 1)
        self.assertIsNone(agg["pass_k"])  # not enough valid runs for pass^3

    def test_decide_round(self):
        good = {"median_score": 85, "pass_k": True, "gate_failures": 0}
        bad = {"median_score": 60, "pass_k": False, "gate_failures": 0}
        d = scoring.decide_round({"s1": good, "s2": good, "s3": good, "s4": good, "s5": bad})
        self.assertTrue(d["accepted"])
        self.assertEqual(d["overall_score"], 80.0)
        d2 = scoring.decide_round({"s1": good, "s2": good, "s3": good, "s4": bad, "s5": bad})
        self.assertFalse(d2["accepted"])


if __name__ == "__main__":
    unittest.main()
