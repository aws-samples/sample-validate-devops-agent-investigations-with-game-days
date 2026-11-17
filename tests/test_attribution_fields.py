"""Tests for the attribution sample's optional mitigation_verdict and repeat_cause columns (Part 2, v0.3)."""
import hashlib
import json
import os
import tempfile
import unittest

from tests import _paths
from attribution import pipeline, report, synthetic

ROOT = _paths.ROOT
NEW_COLUMNS = ("mitigation_verdict", "repeat_cause")
# sha256 of the seed-11 synthetic rows, original columns only, as generated before these columns existed.
# Part 2 quotes numbers from this data set, so a change here means updating the post's table.
ORIGINAL_FINGERPRINT = "bb15ff07cf3d307bea3033f722d242e9352991dcb4747ee728f1a616a39f3ee0"
ORIGINAL_FIELDS = [f for f in synthetic.FIELDS if f not in NEW_COLUMNS]


def incident(**extra):
    row = {"incident_id": "INC-1", "severity": "sev1", "category": "dependency", "team": "orders", "period": "after",
           "detected_at": "2026-11-01T10:00:00Z", "acknowledged_at": "2026-11-01T10:05:00Z",
           "root_cause_identified_at": "2026-11-01T10:40:00Z", "mitigated_at": "2026-11-01T11:00:00Z",
           "resolved_at": "2026-11-01T12:00:00Z"}
    row.update(extra)
    return row


def investigated(**extra):
    return incident(investigation_task_id="task-1", investigation_status="COMPLETED", verdict="correct", **extra)


class SyntheticDataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = synthetic.generate()
        cls.rows = [pipeline.enrich(r) for r in cls.raw]

    def test_original_columns_unchanged(self):
        canon = json.dumps([{k: r.get(k, "") for k in ORIGINAL_FIELDS} for r in self.raw],
                           sort_keys=True, separators=(",", ":"))
        self.assertEqual(hashlib.sha256(canon.encode()).hexdigest(), ORIGINAL_FINGERPRINT)

    def test_new_columns_where_they_belong(self):
        self.assertTrue(all(r["repeat_cause"] in ("true", "false") for r in self.raw))
        for r in self.raw:
            if r.get("mitigation_verdict"):
                self.assertTrue(r.get("investigation_task_id"), r["incident_id"])
        self.assertTrue(any(r.get("investigation_task_id") and not r.get("mitigation_verdict") for r in self.raw))
        self.assertEqual(synthetic.FIELDS[-2:], list(NEW_COLUMNS))

    def test_old_report_is_unchanged_without_the_new_columns(self):
        stripped = [pipeline.enrich({k: v for k, v in r.items() if k not in NEW_COLUMNS}) for r in self.raw]
        old = report.build(stripped)
        self.assertNotIn("## Repeat and new incidents", old)
        self.assertNotIn("## Mitigation verdicts", old)
        new_lines = iter(report.build(self.rows).splitlines())
        self.assertTrue(all(any(line == x for x in new_lines) for line in old.splitlines()),
                        "every line of the report without the new columns appears, in order, in the full report")

    def test_sample_report_in_docs_is_current(self):
        with open(os.path.join(ROOT, "docs", "sample_report.md")) as f:
            self.assertEqual(f.read(), report.build(self.rows),
                             "regenerate docs/sample_report.md: python -m attribution synth x.csv && "
                             "python -m attribution report x.csv > docs/sample_report.md (drop the final newline)")

    def test_csv_round_trip(self):
        path = os.path.join(tempfile.mkdtemp(), "incidents.csv")
        synthetic.write_csv(self.raw, path)
        self.assertEqual(report.build(pipeline.load(path)), report.build(self.rows))


class ParsingTest(unittest.TestCase):
    def test_repeat_values(self):
        for value, label in (("true", "repeat"), ("Yes", "repeat"), ("1", "repeat"), ("false", "new"), ("no", "new"),
                             ("", "unknown"), (None, "unknown")):
            self.assertEqual(pipeline.enrich(incident(repeat_cause=value))["repeat"], label, value)
        with self.assertRaises(ValueError):
            pipeline.enrich(incident(repeat_cause="maybe"))

    def test_mitigation_values(self):
        self.assertEqual(pipeline.enrich(investigated(mitigation_verdict=" Unsafe "))["mitigation_verdict"], "unsafe")
        self.assertIsNone(pipeline.enrich(investigated(mitigation_verdict=""))["mitigation_verdict"])
        with self.assertRaises(ValueError):
            pipeline.enrich(investigated(mitigation_verdict="ok"))

    def test_mitigation_verdict_needs_an_investigation(self):
        with self.assertRaises(ValueError):
            pipeline.enrich(incident(mitigation_verdict="correct"))


class SummaryTest(unittest.TestCase):
    def test_absent_columns_give_none(self):
        rows = [pipeline.enrich(investigated()), pipeline.enrich(incident())]
        self.assertIsNone(pipeline.mitigation_summary(rows))
        self.assertIsNone(pipeline.repeat_summary(rows))

    def test_mitigation_counts_and_coverage(self):
        rows = [pipeline.enrich(investigated(incident_id=f"I{i}", mitigation_verdict=v))
                for i, v in enumerate(["correct", "correct", "partial", "unsafe", ""])]
        rows.append(pipeline.enrich(incident(incident_id="I9")))                 # no investigation: not counted
        rows.append(pipeline.enrich(investigated(incident_id="I8", period="before", mitigation_verdict="correct")))
        m = pipeline.mitigation_summary(rows)
        self.assertEqual((m["investigations"], m["graded"], m["coverage"]), (5, 4, 0.8))
        self.assertEqual(m["counts"], {"correct": 2, "partial": 1, "missing": 0, "unsafe": 1})
        self.assertEqual(m["shares"]["unsafe"], 0.25)
        self.assertIn("1 plan(s) graded unsafe", report.build(rows))

    def test_repeat_mix_and_strata(self):
        rows = [pipeline.enrich(incident(incident_id=f"I{i}", period=p, repeat_cause=v))
                for i, (p, v) in enumerate([("before", "true"), ("before", "false"), ("after", "true"),
                                            ("after", "true"), ("after", "false"), ("after", "")])]
        r = pipeline.repeat_summary(rows)
        self.assertEqual(r["mix"]["before"], {"closed": 2, "known": 2, "repeat": 1, "repeat_share": 0.5, "unknown": 0})
        self.assertEqual(r["mix"]["after"]["repeat_share"], 0.667)
        self.assertEqual(r["mix"]["after"]["unknown"], 1)
        self.assertEqual(set(r["time_to_diagnose"]), {"sev1|repeat", "sev1|new", "sev1|unknown"})
        self.assertIn("descriptive only", r["time_to_diagnose"]["sev1|repeat"]["change"]["note"])


if __name__ == "__main__":
    unittest.main()
