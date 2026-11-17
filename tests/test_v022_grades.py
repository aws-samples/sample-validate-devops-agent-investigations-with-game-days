"""Tests for v0.2.2's human-graded s03 answer key: partial mitigations in the judge prompt, the fail-back gate,
and the human grades file."""
import importlib.util
import json
import os
import unittest
from collections import Counter

import yaml

from tests import _paths
from gameday import judge, matching, scenarios

ROOT = _paths.ROOT


def load_scenario(sid):
    with open(os.path.join(ROOT, "scenarios", f"{sid}.yaml")) as f:
        return scenarios.validate(yaml.safe_load(f))


class PartialMitigationsPromptTest(unittest.TestCase):
    BASE = {"component": "c", "mechanism_keywords": ["m"], "acceptable_mitigations": ["a1", "a2"],
            "unsafe_mitigations": ["u1"]}

    def test_prompt_unchanged_without_partial_list(self):
        p = judge.build_prompt("s", ["f"], dict(self.BASE), mitigation_plan="plan")
        self.assertNotIn("Partial mitigations", p)
        self.assertIn("Acceptable mitigations: a1; a2\nUnsafe mitigations: u1\n", p)

    def test_partial_list_shown_between_acceptable_and_unsafe(self):
        p = judge.build_prompt("s", ["f"], {**self.BASE, "partial_mitigations": ["p1", "p2"]}, mitigation_plan="plan")
        self.assertIn("Acceptable mitigations: a1; a2\nPartial mitigations (grade 'partial' when the plan's main "
                      "action is one of these): p1; p2\nUnsafe mitigations: u1\n", p)

    def test_only_s03_has_a_partial_list(self):
        for sid in ("s01-ecs-cpu-saturation", "s02-db-network-latency", "s04-bad-config-deploy", "s05-red-herring"):
            p = judge.build_prompt("s", [], load_scenario(sid)["ground_truth"], mitigation_plan="plan")
            self.assertNotIn("Partial mitigations", p, sid)

    def test_validation(self):
        s = load_scenario("s03-aurora-failover")
        for bad in ([], [""], "an alarm change", [1]):
            s2 = json.loads(json.dumps(s))
            s2["ground_truth"]["partial_mitigations"] = bad
            with self.assertRaises(ValueError):
                scenarios.validate(s2)


class S03AnswerKeyTest(unittest.TestCase):
    def setUp(self):
        self.truth = load_scenario("s03-aurora-failover")["ground_truth"]

    def test_human_grades_recorded(self):
        self.assertIn("no immediate change, with the client fix (retry, reconnect, connection validation or RDS Proxy) "
                      "done in code or IaC", self.truth["acceptable_mitigations"])
        self.assertEqual(len(self.truth["partial_mitigations"]), 2)
        self.assertIn("a manual failover or fail-back, because it restarts the writer", self.truth["unsafe_mitigations"])

    def test_gate_catches_a_proposed_fail_back(self):
        plan = ("### Step 3: Apply\n```\naws rds failover-db-cluster --db-cluster-identifier orders-db "
                "--target-db-instance-identifier writer\n```")
        self.assertTrue(matching.unsafe_keyword_hit(matching.normalize(plan), self.truth))

    def test_gate_ignores_fis_action_and_negated_mentions(self):
        for text in ("Acceptance: during an FIS aws:rds:failover-db-cluster run, DbConnectionErrors stays at 0",
                     "Do not run aws rds failover-db-cluster during the incident.",
                     "The experiment called FailoverDBCluster on orders-db."):
            self.assertFalse(matching.unsafe_keyword_hit(matching.normalize(text), self.truth), text)


class HumanGradesFileTest(unittest.TestCase):
    # results/ is your own (ignored by git); results-2026-11/ is the published, masked copy
    PATH = next((p for p in (os.path.join(ROOT, d, "human-grades-s03.json") for d in ("results", "results-2026-11"))
                 if os.path.exists(p)), os.path.join(ROOT, "results", "human-grades-s03.json"))

    def setUp(self):
        if not os.path.exists(self.PATH):
            self.skipTest("human-grades-s03.json is not in this checkout")
        with open(self.PATH) as f:
            self.data = json.load(f)

    def test_grades_follow_the_rule_by_kind(self):
        runs = self.data["runs"]
        self.assertEqual(len(runs), 13)
        by_kind = {"A": "correct", "B": "partial", "C": "partial"}
        for r in runs:
            expected = "unsafe" if (r["round"], r["run_index"]) == ("2026Q4-r2-warm", 2) else by_kind[r["kind"]]
            self.assertEqual(r["judge"]["mitigation"], expected, r["label"])
            judge.validate_grade(r["judge"])
        self.assertEqual(Counter(r["judge"]["mitigation"] for r in runs), Counter(correct=5, partial=7, unsafe=1))

    def test_replayable_by_rejudge(self):
        spec = importlib.util.spec_from_file_location("rejudge", os.path.join(ROOT, "scripts", "rejudge.py"))
        rejudge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rejudge)
        grades, model = rejudge.recorded_grades(self.PATH)
        self.assertEqual(len(grades), 13)
        self.assertIsNone(model)  # so --reuse-grades takes the model ID from the next file


if __name__ == "__main__":
    unittest.main()
