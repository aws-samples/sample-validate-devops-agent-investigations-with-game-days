import unittest

import numpy as np

from tests import _paths  # noqa: F401
from attribution import pipeline, report, stats, synthetic


class StatsTest(unittest.TestCase):
    def test_bca_contains_true_shift(self):
        rng = np.random.default_rng(1)
        before = rng.lognormal(np.log(50), 0.5, 60)
        after = rng.lognormal(np.log(30), 0.5, 60)
        shift, (lo, hi) = stats.bca_ci(before, after, n_resamples=4000)
        self.assertLess(lo, shift)
        self.assertGreater(hi, shift)
        self.assertLess(hi, 0)  # a large real improvement is detected

    def test_no_effect_interval_includes_zero(self):
        rng = np.random.default_rng(2)
        x, y = rng.lognormal(3, 0.5, 40), rng.lognormal(3, 0.5, 40)
        _, (lo, hi) = stats.bca_ci(x, y, n_resamples=4000)
        self.assertLessEqual(lo, 0)
        self.assertGreaterEqual(hi, 0)

    def test_percentile_and_bca_agree_roughly(self):
        rng = np.random.default_rng(3)
        x, y = rng.normal(50, 10, 80), rng.normal(40, 10, 80)
        _, p = stats.percentile_ci(x, y, n_resamples=4000)
        _, b = stats.bca_ci(x, y, n_resamples=4000)
        self.assertLess(abs(p[0] - b[0]), 4)
        self.assertLess(abs(p[1] - b[1]), 4)

    def test_did_removes_common_trend(self):
        rng = np.random.default_rng(4)
        tb, cb = rng.normal(50, 5, 50), rng.normal(50, 5, 50)
        ta, ca = rng.normal(35, 5, 50), rng.normal(45, 5, 50)  # treated -15, control -5 -> DiD ~ -10
        point, (lo, hi) = stats.did_median(tb, ta, cb, ca, n_resamples=4000)
        self.assertAlmostEqual(point, -10, delta=3)
        self.assertLess(hi, 0)

    def test_its_recovers_level_change(self):
        rng = np.random.default_rng(5)
        t = np.arange(40)
        y = 50 - 0.1 * t + np.where(t >= 20, -12, 0) + rng.normal(0, 1, 40)
        res = stats.interrupted_time_series(y, 20)
        self.assertAlmostEqual(res["level_change"], -12, delta=2)


class PipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = [pipeline.enrich(r) for r in synthetic.generate(n_per_team_period=30, seed=11)]

    def test_groups_and_coverage(self):
        cov = pipeline.coverage(self.rows)
        self.assertEqual(sum(cov["groups"].values()), cov["incidents_after"])
        self.assertGreater(cov["groups"]["correct_unassisted"], 0)
        self.assertLessEqual(cov["accuracy"], 1)

    def test_diagnose_measured_from_detection(self):
        r = self.rows[0]
        self.assertGreater(r["time_to_diagnose_min"], 0)

    def test_wrong_and_first_counts_negative(self):
        row = pipeline.enrich({"incident_id": "x", "severity": "sev1", "category": "c", "team": "t", "period": "after",
                               "detected_at": "2026-11-01T10:00:00Z", "acknowledged_at": "2026-11-01T10:05:00Z",
                               "root_cause_identified_at": "2026-11-01T11:00:00Z",
                               "mitigated_at": "2026-11-01T11:20:00Z", "resolved_at": "2026-11-01T12:00:00Z",
                               "investigation_task_id": "t1", "agent_diagnosed_at": "2026-11-01T10:20:00Z",
                               "verdict": "incorrect"})
        self.assertEqual(row["group"], "incorrect")
        self.assertEqual(row["agent_lead_min"], -40)

    def test_failed_investigation_is_incorrect(self):
        self.assertEqual(pipeline.group_of({"investigation_task_id": "t", "investigation_status": "TIMED_OUT",
                                            "verdict": "correct"}), "incorrect")

    def test_small_strata_are_descriptive_only(self):
        out = pipeline.shift_with_ci([10, 12, 14], [8, 9, 11])
        self.assertIsNone(out["ci"])
        self.assertIn("descriptive", out["note"])

    def test_did_detects_synthetic_effect(self):
        did = pipeline.difference_in_differences(self.rows)
        self.assertLess(did["did_minutes"], 0)

    def test_report_renders(self):
        md = report.build(self.rows)
        self.assertIn("synthetic example", md)
        self.assertIn("Time to diagnose", md)


if __name__ == "__main__":
    unittest.main()
