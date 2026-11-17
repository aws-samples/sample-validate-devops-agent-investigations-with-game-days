"""Tests for v0.2.2's cost timing fix: incomplete readings are provisional and re-measured."""
import json
import os
import time
import unittest

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")  # the handlers create boto3 clients on import

from tests import _paths
from gameday import cost
from gameday.handlers import finish_run, summarize_round

ROOT = _paths.ROOT
ENV = {"AGENT_SPACE_ID": "space", "PRICE_PER_AGENT_SECOND": "0.0083", "PASS_K": "3"}


class FakeStore:
    def __init__(self, items=None):
        self.items = {k: dict(v) for k, v in (items or {}).items()}

    def get(self, pk, sk):
        item = self.items.get((pk, sk))
        return json.loads(json.dumps(item)) if item else None

    def put(self, pk, sk, **attrs):
        self.items[(pk, sk)] = json.loads(json.dumps(attrs, default=str))

    def update(self, pk, sk, **attrs):
        self.items.setdefault((pk, sk), {}).update(json.loads(json.dumps(attrs, default=str)))

    def release_lock(self, space, run_id):
        return True


class FakeCloudWatch:
    """Returns the given investigation seconds for ConsumedInvestigationTime, nothing for evaluation."""

    def __init__(self, seconds):
        self.seconds = seconds
        self.calls = 0

    def get_metric_data(self, MetricDataQueries, StartTime, EndTime):  # noqa: N803 - boto3 argument names
        name = MetricDataQueries[0]["MetricStat"]["Metric"]["MetricName"]
        if name == "ConsumedInvestigationTime":
            self.calls += 1
            return {"MetricDataResults": [{"Values": [self.seconds]}]}
        return {"MetricDataResults": [{"Values": []}]}


def scored(run_id, ended_ago, start_to_end=300.0, **extra):
    end = time.time() - ended_ago
    return {"status": "SCORED", "round": "r", "scenario_id": "s03-aurora-failover", "run_index": 1,
            "temperature": "cold", "t0_epoch": end - start_to_end - 90, "investigation_start_epoch": end - start_to_end,
            "investigation_end_epoch": end, "cost_status": "pending",
            "result": {"score": 100.0, "gate_failed": False, "rca_fully_correct": True, "metrics": {}}, **extra}


class HandlerTestCase(unittest.TestCase):
    MODULE = None

    def setUp(self):
        self.saved_env = {k: os.environ.get(k) for k in ENV}
        os.environ.update(ENV)
        self.saved = (self.MODULE.store, self.MODULE.cw)

    def tearDown(self):
        self.MODULE.store, self.MODULE.cw = self.saved
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class AssessTest(unittest.TestCase):
    def test_statuses(self):
        self.assertEqual(cost.assess(0, 300), "zero")
        self.assertEqual(cost.assess(2, 300), "provisional")       # the November s03 readings
        self.assertEqual(cost.assess(149, 300), "provisional")
        self.assertEqual(cost.assess(150, 300), "measured")
        self.assertEqual(cost.assess(310, 300), "measured")        # complete readings were 1.02-1.31x
        self.assertEqual(cost.assess(2, None), "measured")         # no investigation length known: as before

    def test_wall_seconds(self):
        self.assertEqual(cost.investigation_wall_seconds({"investigation_start_epoch": 100, "investigation_end_epoch": 400}),
                         300.0)
        self.assertIsNone(cost.investigation_wall_seconds({"investigation_end_epoch": 400}))
        self.assertIsNone(cost.investigation_wall_seconds({"investigation_start_epoch": 400, "investigation_end_epoch": 400}))


class FinishRunTest(HandlerTestCase):
    MODULE = finish_run

    def run_finish(self, seconds):
        finish_run.store = FakeStore({("RUN#a", "RESULT"): scored("a", ended_ago=360)})
        finish_run.cw = FakeCloudWatch(seconds)
        finish_run.handler({"run_id": "a", "round": "r", "scenario_id": "s03-aurora-failover", "run_index": 1,
                            "result": {"status": "SCORED"}}, None)
        return finish_run.store.items[("RUN#a", "RESULT")]

    def test_partial_reading_is_provisional(self):
        res = self.run_finish(2)
        self.assertEqual((res["cost_status"], res["investigation_seconds"]), ("provisional", 2))
        self.assertIn("cost_measured_at", res)

    def test_complete_reading_is_measured(self):
        self.assertEqual(self.run_finish(310)["cost_status"], "measured")


class SummarizeRoundTest(HandlerTestCase):
    MODULE = summarize_round
    EVENT = {"round": "r", "runs": [{"run_id": "a", "scenario_id": "s03-aurora-failover", "run_index": 1}]}

    def summarize(self, seconds, ended_ago, status="provisional"):
        summarize_round.store = FakeStore({("RUN#a", "RESULT"): scored("a", ended_ago, cost_status=status,
                                                                       investigation_seconds=2)})
        summarize_round.cw = FakeCloudWatch(seconds)
        return summarize_round.store

    def test_remeasures_and_completes(self):
        st = self.summarize(268, ended_ago=600)
        out = summarize_round.handler(dict(self.EVENT), None)
        res = st.items[("RUN#a", "RESULT")]
        self.assertEqual((res["cost_status"], res["investigation_seconds"]), ("measured", 268))
        self.assertEqual(out["decision"]["cost_provisional_runs"], [])
        self.assertEqual(out["decision"]["investigation_seconds"], 268)

    def test_still_incomplete_and_recent_raises_after_writing_decision(self):
        st = self.summarize(2, ended_ago=300)
        with self.assertRaises(summarize_round.CostPending):
            summarize_round.handler(dict(self.EVENT), None)
        decision = st.items[("ROUND#r", "DECISION")]["decision"]
        self.assertEqual(decision["cost_provisional_runs"], ["a"])

    def test_gives_up_after_the_settle_time(self):
        st = self.summarize(2, ended_ago=cost.COST_SETTLE_SECONDS + 60)
        out = summarize_round.handler(dict(self.EVENT), None)
        self.assertEqual(out["decision"]["cost_provisional_runs"], ["a"])
        self.assertEqual(st.items[("RUN#a", "RESULT")]["cost_status"], "provisional")

    def test_measured_runs_are_not_queried_again(self):
        self.summarize(999, ended_ago=600, status="measured")
        summarize_round.handler(dict(self.EVENT), None)
        self.assertEqual(summarize_round.cw.calls, 0)


class StateMachineRetryTest(unittest.TestCase):
    def test_summarize_round_retries_cost_pending_long_enough(self):
        with open(os.path.join(ROOT, "statemachine", "runner.asl.json")) as f:
            sr = json.load(f)["States"]["SummarizeRound"]
        retry = sr["Retry"][0]
        self.assertEqual(retry["ErrorEquals"], ["CostPending"])
        self.assertEqual(retry.get("BackoffRate"), 1.0)
        self.assertGreater(retry["IntervalSeconds"] * retry["MaxAttempts"], cost.COST_SETTLE_SECONDS)


if __name__ == "__main__":
    unittest.main()
