"""Tests for v0.2.2: first correct finding timed from the investigation's start, explained side effects."""
import datetime as dt
import importlib.util
import json
import os
import tempfile
import unittest

import yaml

from tests import _paths
from gameday import journal, lift, matching, scenarios, scoring

ROOT = _paths.ROOT
S05 = {"component_terms": ["orders-api", "orders-db"], "mechanism_keywords": ["network latency", "network delay"],
       "wrong_but_plausible": ["reporting-worker", "database cpu", "connection pool exhaustion"],
       "explained_side_effects": [{"component_terms": ["reporting-worker"],
                                   "mechanism_keywords": ["cpu stress", "fis", "fault injection", "experiment"]}]}


def finding(fid, ftype, title, resolution=None):
    body = {"type": "finding", "id": fid, "finding_type": ftype, "title": title, "description": title}
    if resolution:
        body["resolution"] = resolution
    return {"recordType": "finding", "content": json.dumps(body)}


class InvestigationStartTest(unittest.TestCase):
    def test_earliest_record_of_any_type_and_format(self):
        recs = [{"recordType": "finding", "createdAt": "2026-11-16 21:31:00+00:00"},
                {"recordType": "symptom", "createdAt": dt.datetime(2026, 11, 16, 21, 29, 32, tzinfo=dt.timezone.utc)},
                {"recordType": "message", "createdAt": 1795383000000}]  # milliseconds, later than the symptom
        self.assertEqual(journal.investigation_start_epoch(recs),
                         dt.datetime(2026, 11, 16, 21, 29, 32, tzinfo=dt.timezone.utc).timestamp())

    def test_no_records(self):
        self.assertIsNone(journal.investigation_start_epoch([]))
        self.assertIsNone(journal.investigation_start_epoch([{"recordType": "finding"}]))


class FromStartTimingTest(unittest.TestCase):
    METRICS = ["rca_accuracy", "first_correct_finding", "mitigation_quality", "time_to_rca", "false_leads",
               "evidence_grounding"]

    def inputs(self, from_fault, from_start):
        return scoring.RunInputs(component_match=True, mechanism_match=True, evidence_grounded=True, mitigation="correct",
                                 seconds_to_first_correct_finding=from_fault, seconds_to_rca=500, false_leads=0,
                                 seconds_to_first_correct_finding_from_start=from_start)

    def test_from_start_target_wins(self):
        targets = {"first_correct_finding_from_start_seconds": 300, "first_correct_finding_seconds": 300, "rca_seconds": 900}
        self.assertEqual(scoring.first_correct_timing(self.inputs(400, 120), targets), (120, 300))
        r = scoring.score_run(self.inputs(400, 120), targets, metrics=self.METRICS)
        self.assertEqual(r["metrics"]["first_correct_finding"], 1.0)

    def test_old_target_still_times_from_the_fault(self):
        targets = {"first_correct_finding_seconds": 300, "rca_seconds": 900}
        r = scoring.score_run(self.inputs(450, 120), targets, metrics=self.METRICS)
        self.assertEqual(r["metrics"]["first_correct_finding"], 0.75)

    def test_missing_from_start_time_scores_zero(self):
        targets = {"first_correct_finding_from_start_seconds": 300, "rca_seconds": 900}
        r = scoring.score_run(self.inputs(200, None), targets, metrics=self.METRICS)
        self.assertEqual(r["metrics"]["first_correct_finding"], 0.0)


class ExplainedSideEffectTest(unittest.TestCase):
    def test_both_november_s05_findings_are_side_effects(self):
        for title in ("GameDay FIS experiment is injecting faults into orders-api and reporting-worker",
                      "FIS CPU stress on reporting-worker"):
            c = matching.classify_findings([finding("f", "cause", title, "ruled_in_as_cause")], S05)
            self.assertEqual((c["false_leads"], c["side_effects_explained"]), (0, 1), title)

    def test_blaming_the_distractor_is_still_a_false_lead(self):
        recs = [finding("rc", "root_cause", "reporting-worker CPU saturation slows orders-api")]
        c = matching.classify_findings(recs, S05)
        self.assertEqual((c["false_leads"], c["side_effects_explained"]), (1, 0))

    def test_without_side_effects_in_truth_v021_behaviour(self):
        truth = {k: v for k, v in S05.items() if k != "explained_side_effects"}
        recs = [finding("f", "cause", "FIS CPU stress on reporting-worker", "ruled_in_as_cause")]
        self.assertEqual(matching.count_false_leads(recs, truth), 1)

    def test_same_id_concluded_as_false_lead_is_not_also_a_side_effect(self):
        recs = [finding("h", "cause", "FIS CPU stress on reporting-worker", "ruled_in_as_cause"),
                finding("h", "root_cause", "reporting-worker CPU saturation slows orders-api")]
        c = matching.classify_findings(recs, S05)
        self.assertEqual((c["false_leads"], c["side_effects_explained"]), (1, 0))


def scenario(**over):
    s = {"id": "x", "title": "x", "fault": {"type": "fis"}, "symptom_alarm": "a", "expected_outcomes": 1,
         "targets": {"first_correct_finding_from_start_seconds": 300, "rca_seconds": 900},
         "metrics": ["rca_accuracy", "first_correct_finding"],
         "ground_truth": {"component": "c", "component_terms": ["c"], "mechanism_keywords": ["m"],
                          "wrong_but_plausible": ["w"], "acceptable_mitigations": [], "unsafe_mitigations": []}}
    s.update(over)
    return s


class ScenarioValidationTest(unittest.TestCase):
    def test_from_start_target_accepted(self):
        scenarios.validate(scenario())

    def test_first_correct_finding_needs_a_target(self):
        with self.assertRaises(ValueError):
            scenarios.validate(scenario(targets={"rca_seconds": 900}))
        scenarios.validate(scenario(targets={"rca_seconds": 900}, metrics=["rca_accuracy"]))

    def test_bad_side_effects_rejected(self):
        for bad in ([{"component_terms": ["c"]}], [{"component_terms": [], "mechanism_keywords": ["m"]}], {"c": "m"}):
            s = scenario()
            s["ground_truth"]["explained_side_effects"] = bad
            with self.assertRaises(ValueError):
                scenarios.validate(s)

    def test_repo_scenarios(self):
        folder = os.path.join(ROOT, "scenarios")
        seen = {}
        for name in sorted(os.listdir(folder)):
            if name.endswith(".yaml"):
                with open(os.path.join(folder, name)) as f:
                    s = scenarios.validate(yaml.safe_load(f))
                seen[s["id"]] = s
                self.assertIn("first_correct_finding_from_start_seconds", s["targets"], s["id"])
                self.assertNotIn("first_correct_finding_seconds", s["targets"], s["id"])
        self.assertEqual(seen["s05-red-herring"]["ground_truth"]["explained_side_effects"],
                         S05["explained_side_effects"])


class ScoreStepRecordsTimingsTest(unittest.TestCase):
    def test_result_fields(self):
        src = open(os.path.join(ROOT, "src", "gameday", "handlers", "score_investigation.py")).read()
        for field in ('"detection_seconds"', '"seconds_to_first_correct_finding_from_start"', '"seconds_to_rca_from_start"',
                      '"investigation_start_epoch"', '"side_effects_explained"',
                      "seconds_to_first_correct_finding_from_start=from_start"):
            self.assertIn(field, src)


class LiftMetricsTest(unittest.TestCase):
    def test_new_timings_compared_and_kept(self):
        self.assertIn("seconds_to_first_correct_finding_from_start", lift.METRICS)
        self.assertIn("detection_seconds", lift.METRICS)
        s = lift.run_summary({"run_id": "r", "scenario_id": "s", "status": "SCORED", "detection_seconds": 260.0,
                              "seconds_to_first_correct_finding_from_start": 90.0, "result": {"score": 100.0}})
        self.assertEqual((s["detection_seconds"], s["seconds_to_first_correct_finding_from_start"]), (260.0, 90.0))


class ReuseLiveGradesTest(unittest.TestCase):
    def test_grades_from_runs_table_export(self):
        spec = importlib.util.spec_from_file_location("rejudge", os.path.join(ROOT, "scripts", "rejudge.py"))
        rejudge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rejudge)
        grade = {"component_match": {"BOOL": True}, "mechanism_match": {"BOOL": True},
                 "evidence_grounded": {"BOOL": True}, "mitigation": {"S": "partial"}}
        export = {"Items": [
            {"pk": {"S": "RUN#a"}, "sk": {"S": "RESULT"}, "status": {"S": "SCORED"}, "judge": {"M": grade},
             "judge_model_id": {"S": "us.amazon.nova-2-lite-v1:0"}},
            {"pk": {"S": "RUN#b"}, "sk": {"S": "RESULT"}, "status": {"S": "INVALID"}},
            {"pk": {"S": "RUN#a"}, "sk": {"S": "META"}, "status": {"S": "SCORED"}}]}
        path = os.path.join(tempfile.mkdtemp(), "export.json")
        with open(path, "w") as f:
            json.dump(export, f)
        grades, model = rejudge.recorded_grades(path)
        self.assertEqual(set(grades), {"a"})
        self.assertEqual(grades["a"]["mitigation"], "partial")
        self.assertEqual(model, "us.amazon.nova-2-lite-v1:0")


if __name__ == "__main__":
    unittest.main()
