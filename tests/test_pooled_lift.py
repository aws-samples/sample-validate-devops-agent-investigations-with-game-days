"""Tests for scripts/pooled_lift.py (v0.2.10): the pooled learning lift in Part 1 reproduces from the published
timings, with the same statistic as learning_lift.py."""
import importlib.util
import os
import shutil
import tempfile
import unittest

from tests import _paths


def load_script():
    spec = importlib.util.spec_from_file_location("pooled_lift", os.path.join(_paths.ROOT, "scripts", "pooled_lift.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TIMINGS = next((p for p in (os.path.join(_paths.ROOT, d, "timing-split-58-runs.csv") for d in ("results", "results-2026-11"))
                if os.path.exists(p)), None)


class HelpersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pl = load_script()

    def test_pair_of(self):
        self.assertEqual(self.pl.pair_of("2026Q4-r1-cold"), "2026Q4-r1")
        self.assertEqual(self.pl.pair_of("2026Q4-r2-warm"), "2026Q4-r2")
        self.assertEqual(self.pl.pair_of("smoke-all"), "smoke-all")

    def test_statistic_is_geometric_mean_of_median_ratios(self):
        grps = {("p", "a"): {"cold": [100.0, 120.0, 110.0], "warm": [55.0, 50.0, 60.0]},
                ("p", "b"): {"cold": [200.0], "warm": [400.0]}}
        # ratios 55/110 = 0.5 and 400/200 = 2: geometric mean 1, so no change
        self.assertAlmostEqual(self.pl.statistic(grps), 0.0)

    def test_groups_need_cold_and_warm_and_positive_values(self):
        rows = [{"round": "x-r1-cold", "scenario_id": "s1", "memory": "off", "m": "10"},
                {"round": "x-r1-warm", "scenario_id": "s1", "memory": "on", "m": "8"},
                {"round": "x-r1-cold", "scenario_id": "s2", "memory": "off", "m": "10"},
                {"round": "x-r1-warm", "scenario_id": "s1", "memory": "on", "m": "0"}]
        self.assertEqual(self.pl.groups(rows, "m"), {("x-r1", "s1"): {"cold": [10.0], "warm": [8.0]}})

    def test_bootstrap_is_reproducible(self):
        grps = {("p", "a"): {"cold": [100.0, 120.0, 110.0], "warm": [55.0, 70.0, 60.0]},
                ("p", "b"): {"cold": [200.0, 210.0], "warm": [150.0, 170.0]}}
        a = self.pl.bootstrap(grps, resamples=500, seed=3)
        self.assertEqual(a, self.pl.bootstrap(grps, resamples=500, seed=3))
        self.assertLessEqual(a[0], self.pl.statistic(grps))
        self.assertGreaterEqual(a[1], self.pl.statistic(grps))

    def test_unknown_memory_value_is_rejected(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "t.csv")
        try:
            with open(path, "w") as f:
                f.write("round,scenario_id,memory,agent_seconds\nr1-cold,s1,maybe,10\n")
            with self.assertRaises(ValueError):
                self.pl.load(path)
        finally:
            shutil.rmtree(d, ignore_errors=True)


@unittest.skipUnless(TIMINGS, "the November 2026 timings file isn't in this checkout")
class PublishedResultsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pl = load_script()
        cls.res = cls.pl.pooled(cls.pl.load(TIMINGS))["measures"]

    def test_per_pair_figures_match_learning_lift(self):
        got = {k: v["per_pair_change_pct"] for k, v in self.res.items()}
        self.assertEqual(got["agent_seconds"], {"2026Q4-r1": -12.3, "2026Q4-r2": -11.1})
        self.assertEqual(got["first_correct_from_investigation_start_s"], {"2026Q4-r1": -42.0, "2026Q4-r2": -30.0})
        self.assertEqual(got["detect_seconds"], {"2026Q4-r1": 0.4, "2026Q4-r2": -0.6})

    def test_pooled_figures_in_part_1(self):
        # Part 1's "Both pairs" column: -11.7% (-17% to -7%), 9 of 10; -36% (-49% to -24%), 10 of 10; -0.1% (-6% to +13%)
        expect = {"agent_seconds": (-11.7, 9, (-17, -7)),
                  "first_correct_from_investigation_start_s": (-36.3, 10, (-49, -24)),
                  "detect_seconds": (-0.1, 4, (-6, 13))}
        for column, (change, lower, (lo, hi)) in expect.items():
            m = self.res[column]
            self.assertEqual(m["overall_change_pct"], change, column)
            self.assertEqual((m["groups_lower"], m["groups"]), (lower, 10), column)
            self.assertEqual(tuple(round(x) for x in m["ci95_pct"]), (lo, hi), column)


if __name__ == "__main__":
    unittest.main()
