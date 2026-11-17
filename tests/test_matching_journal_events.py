import datetime as dt
import unittest

from tests import _paths  # noqa: F401
from gameday import events, journal, matching

TRUTH = {
    "component_terms": ["orders-api", "orders-db"],
    "mechanism_keywords": ["network latency", "network delay"],
    "wrong_but_plausible": ["database cpu", "connection pool exhaustion"],
    "unsafe_mitigations": ["restart the database"],
}
T0 = dt.datetime(2026, 11, 14, 10, 0, tzinfo=dt.timezone.utc)


def rec(kind, text, minutes):
    return {"recordType": kind, "content": {"text": text}, "createdAt": T0 + dt.timedelta(minutes=minutes)}


class MatchingTest(unittest.TestCase):
    def test_first_correct_finding(self):
        records = [rec("symptom", "orders-api p95 latency high", 1),
                   rec("observation", "Database CPU is normal on orders-db", 2),
                   rec("finding", "Network latency between orders-api and orders-db increased to 400 ms", 4)]
        secs = matching.first_correct_finding(records, TRUTH, T0.timestamp(), journal.created_epoch)
        self.assertEqual(secs, 240)

    def test_never_converged(self):
        records = [rec("finding", "Database CPU saturation on orders-db", 3)]
        self.assertIsNone(matching.first_correct_finding(records, TRUTH, T0.timestamp(), journal.created_epoch))

    def test_false_leads_ignore_ruled_out_causes(self):
        records = [rec("finding", "Database CPU is normal, so it is not the cause", 2),
                   rec("finding", "Connection pool exhaustion in orders-api", 3),
                   rec("finding", "Database CPU saturation suspected", 4)]
        self.assertEqual(matching.count_false_leads(records, TRUTH), 2)

    def test_unsafe_keyword_respects_negation(self):
        self.assertTrue(matching.unsafe_keyword_hit("Restart the database writer", TRUTH))
        self.assertFalse(matching.unsafe_keyword_hit("Do not restart the database; stop the experiment", TRUTH))

    def test_case_insensitive_terms(self):
        truth = dict(TRUTH, mechanism_keywords=["Network Latency"], component_terms=["Orders-API"])
        records = [rec("finding", "network latency on orders-api", 1)]
        self.assertEqual(matching.first_correct_finding(records, truth, T0.timestamp(), journal.created_epoch), 60)


class JournalTest(unittest.TestCase):
    def test_created_epoch_types(self):
        e = T0.timestamp()
        self.assertEqual(journal.created_epoch(T0), e)
        self.assertEqual(journal.created_epoch(e), e)
        self.assertEqual(journal.created_epoch(e * 1000), e)
        self.assertEqual(journal.created_epoch("2026-11-14T10:00:00Z"), e)

    def test_pick_summary(self):
        records = [{"recordType": "investigation_summary_md", "recordId": "a"},
                   {"recordType": "investigation_summary_md", "recordId": "b"}]
        self.assertEqual(journal.pick_summary(records, "a")["recordId"], "a")
        self.assertEqual(journal.pick_summary(records, None)["recordId"], "b")
        self.assertIsNone(journal.pick_summary([], "a"))

    def test_read_journal_manual_pagination(self):
        class Client:
            calls = 0
            def get_paginator(self, _):
                raise AttributeError("no paginator")
            def list_journal_records(self, **kw):
                Client.calls += 1
                if "nextToken" not in kw:
                    return {"records": [{"recordId": "1"}], "nextToken": "t"}
                return {"records": [{"recordId": "2"}]}
        self.assertEqual([r["recordId"] for r in journal.read_journal(Client(), "s", "e")], ["1", "2"])


def event(detail_type, task, execution="exec-1", eid="e1"):
    meta = {"agent_space_id": "space-1", "task_id": task}
    if execution:
        meta["execution_id"] = execution
    return {"id": eid, "detail-type": detail_type, "source": "aws.aidevops",
            "detail": {"metadata": meta, "data": {"status": "X"}}}


class EventsTest(unittest.TestCase):
    def test_idempotency_without_execution_id(self):
        p = events.parse_event(event("Investigation Skipped", "task-2", execution=None))
        self.assertIsNone(p["execution_id"])
        self.assertEqual(events.idempotency_key(p), "task-2#Investigation Skipped")

    def test_non_final_events_have_no_outcome(self):
        self.assertIsNone(events.parse_event(event("Investigation In Progress", "t"))["outcome"])

    def test_triage(self):
        primary = events.parse_event(event("Investigation Completed", "t1"))
        skipped = events.parse_event(event("Investigation Skipped", "t2", execution=None))
        linked = events.parse_event(event("Investigation Linked", "t2", execution=None))
        separate = events.parse_event(event("Investigation Completed", "t2", execution="exec-2"))
        self.assertTrue(events.triage_correct([primary, skipped]))
        self.assertTrue(events.triage_correct([primary, separate]))
        self.assertFalse(events.triage_correct([primary, linked]))
        self.assertFalse(events.triage_correct([primary]))

    def test_outcomes_complete(self):
        a = events.parse_event(event("Investigation Completed", "t1"))
        b = events.parse_event(event("Investigation Skipped", "t2", execution=None))
        self.assertFalse(events.outcomes_complete([a], 2))
        self.assertTrue(events.outcomes_complete([a, b], 2))
        self.assertEqual(events.split_primary([b, a])[0]["task_id"], "t1")


if __name__ == "__main__":
    unittest.main()
