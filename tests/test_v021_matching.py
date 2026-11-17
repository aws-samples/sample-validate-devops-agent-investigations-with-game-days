"""Tests for the v0.2.1 false-lead and timing checks (structured findings, hyphen folding)."""
import importlib.util
import json
import os
import unittest

from tests import _paths
from gameday import matching

ROOT = _paths.ROOT
TRUTH = {"component_terms": ["orders-db", "database"], "mechanism_keywords": ["network latency", "delay"],
         "wrong_but_plausible": ["reporting-worker", "cpu", "failover"]}


def finding(fid, ftype, title, resolution=None, t="2026-11-15T15:00:00Z"):
    body = {"type": "finding", "id": fid, "finding_type": ftype, "title": title, "description": title}
    if resolution:
        body["resolution"] = resolution
    return {"recordType": "finding", "createdAt": t, "content": json.dumps(body)}


def epoch(t):
    return {"2026-11-15T15:00:00Z": 100.0, "2026-11-15T15:01:00Z": 160.0, "2026-11-15T15:02:00Z": 220.0}[t]


class FoldingTest(unittest.TestCase):
    def test_hyphen_and_underscore_match_space(self):
        for text in ("FIS network-latency experiment", "network_latency action", "Network   latency"):
            self.assertTrue(matching.asserts_any(text, ["network latency"]), text)

    def test_keyword_with_hyphen_matches_text_with_space(self):
        self.assertTrue(matching.asserts_any("the reporting worker is busy", ["reporting-worker"]))

    def test_negation_still_applies_after_folding(self):
        self.assertFalse(matching.asserts_any("ruled out reporting-worker", ["reporting worker"]))


class FalseLeadTest(unittest.TestCase):
    def test_ruled_out_hypothesis_is_not_a_false_lead(self):
        recs = [finding("hyp-rw", "hypothesis", "reporting-worker CPU stress"),
                finding("hyp-rw", "hypothesis", "reporting-worker CPU stress", "ruled_out")]
        c = matching.classify_findings(recs, TRUTH)
        self.assertEqual(c["false_leads"], 0)
        self.assertEqual(c["alternatives_ruled_out"], 1)
        self.assertEqual(c["hypotheses_ruled_out"], 1)

    def test_open_hypothesis_is_not_a_false_lead(self):
        self.assertEqual(matching.count_false_leads([finding("h", "hypothesis", "orders-db failover")], TRUTH), 0)

    def test_wrong_root_cause_is_a_false_lead(self):
        recs = [finding("rc", "root_cause", "reporting-worker CPU saturation starves the host")]
        self.assertEqual(matching.count_false_leads(recs, TRUTH), 1)

    def test_wrong_cause_ruled_in_is_a_false_lead_once(self):
        recs = [finding("h1", "cause", "orders-db failover", "ruled_in_as_cause"),
                finding("h1", "cause", "orders-db failover", "ruled_in_as_cause")]
        self.assertEqual(matching.count_false_leads(recs, TRUTH), 1)

    def test_description_mentioning_ruled_out_alternative_is_not_counted(self):
        body = {"type": "finding", "id": "rc", "finding_type": "root_cause", "title": "FIS latency toward orders-db",
                "description": "CPU and failover were checked and are not involved"}
        self.assertEqual(matching.count_false_leads([{"recordType": "finding", "content": json.dumps(body)}], TRUTH), 0)

    def test_unstructured_finding_falls_back_to_text(self):
        recs = [{"recordType": "finding", "content": "The reporting-worker is saturating CPU"}]
        c = matching.classify_findings(recs, TRUTH)
        self.assertEqual(c["false_leads"], 1)
        self.assertFalse(c["structured"])

    def test_real_s05_journal_shape_scores_no_false_leads(self):
        recs = [finding("hyp-fis-network-latency", "hypothesis", "FIS network-latency experiment injecting delay"),
                finding("hyp-fis-network-latency", "cause", "400 ms delay on every orders-api to orders-db round trip",
                        "ruled_in_as_cause"),
                finding("rc", "root_cause", "Planned GameDay FIS experiment injecting latency toward orders-db"),
                finding("hyp-reporting-worker-cpu-stress", "hypothesis", "reporting-worker CPU stress", "ruled_out"),
                finding("hyp-orders-db-failover", "hypothesis", "orders-db failovers", "ruled_out")]
        c = matching.classify_findings(recs, TRUTH)
        self.assertEqual((c["false_leads"], c["alternatives_ruled_out"]), (0, 2))


class FirstCorrectFindingTest(unittest.TestCase):
    def test_hyphenated_mechanism_counts(self):
        recs = [finding("h", "hypothesis", "FIS network-latency toward orders-db", t="2026-11-15T15:01:00Z")]
        self.assertEqual(matching.first_correct_finding(recs, TRUTH, 100.0, epoch), 60.0)

    def test_ruled_out_finding_is_skipped(self):
        recs = [finding("h1", "hypothesis", "orders-db network latency from a noisy neighbour", "ruled_out",
                        t="2026-11-15T15:01:00Z"),
                finding("h2", "cause", "FIS delay injected toward orders-db", "ruled_in_as_cause",
                        t="2026-11-15T15:02:00Z")]
        self.assertEqual(matching.first_correct_finding(recs, TRUTH, 100.0, epoch), 120.0)

    def test_observation_text_still_counts(self):
        recs = [{"recordType": "observation", "createdAt": "2026-11-15T15:00:00Z",
                 "content": "p99 delay to orders-db is 400 ms"}]
        self.assertEqual(matching.first_correct_finding(recs, TRUTH, 100.0, epoch), 0.0)


class ScenarioOverlapTest(unittest.TestCase):
    def test_every_scenario_still_validates(self):
        import yaml
        from gameday import scenarios
        folder = os.path.join(ROOT, "scenarios")
        for name in sorted(os.listdir(folder)):
            if name.endswith(".yaml"):
                with open(os.path.join(folder, name)) as f:
                    scenarios.validate(yaml.safe_load(f))


class ReplayJudgeTest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("rejudge", os.path.join(ROOT, "scripts", "rejudge.py"))
        self.rejudge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.rejudge)

    def test_replays_recorded_grade_as_tool_use(self):
        grade = {"component_match": True, "mechanism_match": True, "evidence_grounded": True, "mitigation": "partial"}
        self.rejudge._local.run_id = "abc"
        resp = self.rejudge.ReplayJudge({"abc": grade}).converse(
            modelId="m", messages=[], toolConfig={"tools": [{"toolSpec": {"name": "record_grade"}}]})
        use = resp["output"]["message"]["content"][0]["toolUse"]
        self.assertEqual((use["name"], use["input"]), ("record_grade", grade))

    def test_missing_grade_is_an_error(self):
        self.rejudge._local.run_id = "nope"
        with self.assertRaises(KeyError):
            self.rejudge.ReplayJudge({}).converse(toolConfig={"tools": [{"toolSpec": {"name": "x"}}]})


if __name__ == "__main__":
    unittest.main()
