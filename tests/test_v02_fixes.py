"""Tests for the fixes made after the November 2026 game-day runs (v0.2)."""
import json
import os
import re
import unittest

from tests import _paths
from gameday import cleanup, cost, journal, judge, manifest, scenarios, sidecars

ROOT = _paths.ROOT
TRUTH = {"component": "orders-api -> orders-db network path", "mechanism_keywords": ["network latency"],
         "acceptable_mitigations": ["stop the experiment"], "unsafe_mitigations": ["restart the database"]}


class JudgeSeesMitigationPlanTest(unittest.TestCase):
    def test_prompt_contains_plan(self):
        p = judge.build_prompt("summary text", ["f1"], TRUTH, mitigation_plan="## Action\nStop FIS experiment EXP1")
        self.assertIn("Proposed mitigation plan:\n## Action\nStop FIS experiment EXP1", p)

    def test_prompt_says_when_there_is_no_plan(self):
        self.assertIn("(no mitigation plan was produced)", judge.build_prompt("s", [], TRUTH))

    def test_long_plan_truncated(self):
        p = judge.build_prompt("s", [], TRUTH, mitigation_plan="x" * (judge.MAX_PLAN_CHARS + 50))
        self.assertIn("[plan truncated]", p)

    def test_system_prompt_rules(self):
        sp = judge.SYSTEM_PROMPT
        self.assertIn("Proposed mitigation plan", sp)
        self.assertIn("does not need to list every acceptable option", sp)


class InvestigationTextsTest(unittest.TestCase):
    RECORDS = [
        {"recordType": "finding", "recordId": "f1", "content": "Network latency to orders-db rose to 400 ms"},
        {"recordType": "investigation_summary_md", "recordId": "s1", "content": "# Summary one"},
        {"recordType": "mitigation_summary_md", "recordId": "m1", "content": "# Mitigation\n## Action\nStop FIS"},
        {"recordType": "investigation_summary_md", "recordId": "s2", "content": "# Summary two"},
        {"recordType": "mitigation_summary", "recordId": "m1j", "content": {"type": "mitigation_summary"}},
    ]

    def test_picks_requested_summary_and_latest_plan(self):
        t = journal.investigation_texts(self.RECORDS, "s1")
        self.assertEqual(t["summary"], "# Summary one")
        self.assertIn("Stop FIS", t["mitigation_plan"])
        self.assertEqual(t["findings"], ["Network latency to orders-db rose to 400 ms"])

    def test_defaults_to_latest_summary(self):
        self.assertEqual(journal.investigation_texts(self.RECORDS)["summary"], "# Summary two")

    def test_empty_journal(self):
        t = journal.investigation_texts([])
        self.assertEqual((t["summary"], t["mitigation_plan"], t["findings"]), ("", "", []))


def asset(aid, atype, **md):
    return {"assetId": aid, "assetType": atype, "metadata": md, "version": 1}


class MemoryTemperatureTest(unittest.TestCase):
    def test_default_monitor_key(self):
        self.assertEqual(manifest.default_monitor_key("gameday-s01-orders-api-latency-r1"), "orders-api-latency")
        self.assertEqual(manifest.default_monitor_key("gameday-s03-orders-db-connection-errors-r2", "r2"),
                         "orders-db-connection-errors")

    def test_warm_when_monitor_memory_matches(self):
        assets = [asset("st-1", "memory_store", name="monitors"),
                  asset("m-1", "memory", name="orders-api-latency", memoryStoreId="st-1")]
        label, ev = manifest.classify(assets, ["orders-api-latency"], "gameday-s01-orders-api-latency-r1")
        self.assertEqual(label, "warm")
        self.assertEqual(ev[0]["assetId"], "m-1")

    def test_cold_when_only_other_scenarios_have_memories(self):
        assets = [asset("st-1", "memory_store", name="monitors"),
                  asset("m-1", "memory", name="orders-api-5xx", memoryStoreId="st-1")]
        self.assertEqual(manifest.classify(assets, ["orders-api-latency"])[0], "cold")

    def test_inactive_memory_is_cold(self):
        assets = [asset("st-1", "memory_store", name="monitors"),
                  asset("m-1", "memory", name="orders-api-latency", memoryStoreId="st-1", status="INACTIVE")]
        self.assertEqual(manifest.classify(assets, ["orders-api-latency"])[0], "cold")

    def test_topology_memory_mentioning_alarm_does_not_count(self):
        assets = [asset("st-1", "memory_store", name="monitors"),
                  asset("st-2", "memory_store", name="understanding-agent-space"),
                  asset("m-9", "memory", name="services/orders-api", memoryStoreId="st-2",
                        description="alarms: orders-api-latency, orders-api-5xx")]
        self.assertEqual(manifest.classify(assets, ["orders-api-latency"])[0], "cold")

    def test_api_error_is_unknown(self):
        class Agent:
            def list_assets(self, **_):
                raise RuntimeError("AccessDenied")
        label, ev = manifest.memory_temperature(Agent(), "space", "gameday-s01-orders-api-latency-r1")
        self.assertEqual(label, "unknown")

    def test_pagination(self):
        class Agent:
            def list_assets(self, **kw):
                if "nextToken" not in kw:
                    return {"assets": [asset("st-1", "memory_store", name="monitors")], "nextToken": "t"}
                return {"assets": [asset("m-1", "memory", name="orders-api-latency", memoryStoreId="st-1")]}
        self.assertEqual(manifest.memory_temperature(Agent(), "s", "x", ["orders-api-latency"])[0], "warm")

    def test_manifest_keeps_metadata(self):
        class Agent:
            def list_assets(self, **_):
                return {"assets": [asset("m-1", "memory", name="orders-api-latency")]}
        m = manifest.build_manifest(Agent(), "s", "model")
        self.assertEqual(m["assets"][0]["metadata"]["name"], "orders-api-latency")


class CleanupTest(unittest.TestCase):
    def test_running_experiments_for_run(self):
        exps = [{"id": "a", "tags": {"gameday-run": "r1"}, "state": {"status": "running"}},
                {"id": "b", "tags": {"gameday-run": "r1"}, "state": {"status": "completed"}},
                {"id": "c", "tags": {"gameday-run": "r2"}, "state": {"status": "running"}},
                {"id": "d", "tags": {}, "state": {"status": "initiating"}}]
        self.assertEqual(cleanup.running_experiments_for_run(exps, "r1"), ["a"])

    def test_stop_run_experiments_paginates(self):
        class Fis:
            stopped = []
            def list_experiments(self, **kw):
                if "nextToken" not in kw:
                    return {"experiments": [], "nextToken": "n"}
                return {"experiments": [{"id": "x", "tags": {"gameday-run": "r"}, "state": {"status": "running"}}]}
            def stop_experiment(self, id):
                Fis.stopped.append(id)
        self.assertEqual(cleanup.stop_run_experiments(Fis(), "r"), ["x"])

    def test_revert_only_once(self):
        class Ecs:
            calls = []
            def update_service(self, **kw):
                Ecs.calls.append(kw)
        self.assertEqual(cleanup.revert_bad_config(Ecs(), {"original_task_definition": "td:1"}, "c", "s"), "td:1")
        self.assertIsNone(cleanup.revert_bad_config(Ecs(), {"original_task_definition": "td:1", "reverted": True}, "c", "s"))
        self.assertIsNone(cleanup.revert_bad_config(Ecs(), {}, "c", "s"))
        self.assertEqual(len(Ecs.calls), 1)

    def test_lock_is_stale(self):
        running = lambda executionArn: {"status": "RUNNING"}
        stopped = lambda executionArn: {"status": "ABORTED"}
        self.assertTrue(cleanup.lock_is_stale(None, "e1", running))
        self.assertTrue(cleanup.lock_is_stale({"execution_arn": "e1"}, "e1", running))   # same execution
        self.assertFalse(cleanup.lock_is_stale({"execution_arn": "e0"}, "e1", running))  # other, still running
        self.assertTrue(cleanup.lock_is_stale({"execution_arn": "e0"}, "e1", stopped))   # other, ended
        self.assertFalse(cleanup.lock_is_stale({"run_id": "old"}, "e1", stopped))        # v0.1 record: don't guess


class SidecarReadinessTest(unittest.TestCase):
    def test_unregistered(self):
        self.assertEqual(sidecars.unregistered_tasks(["t1", "t2"], {"t1": True}), ["t2"])

    def test_check_with_fakes(self):
        class Ecs:
            def list_tasks(self, cluster, serviceName, desiredStatus):
                return {"taskArns": {"orders-api": ["t1", "t2"], "reporting-worker": []}[serviceName]}
        class Ssm:
            def describe_instance_information(self, Filters):
                arn = Filters[0]["Values"][0]
                return {"InstanceInformationList": [{"PingStatus": "Online"}] if arn == "t1" else []}
        self.assertEqual(sidecars.check(Ecs(), Ssm(), "gameday", ["orders-api", "reporting-worker"]),
                         ["t2", "reporting-worker: no running tasks"])


class ScenarioFieldsTest(unittest.TestCase):
    def test_every_scenario_declares_monitor_memory(self):
        import yaml
        d = os.path.join(ROOT, "scenarios")
        for name in os.listdir(d):
            s = scenarios.validate(yaml.safe_load(open(os.path.join(d, name))))
            self.assertTrue(s.get("monitor_memory"), name)
            if s["fault"]["type"] == "fis" and s["id"] != "s03-aurora-failover":
                self.assertTrue(s["fault"].get("ecs_services"), name)

    def test_bad_types_rejected(self):
        base = {"id": "x", "title": "x", "fault": {"type": "fis", "ecs_services": "orders-api"}, "symptom_alarm": "a",
                "expected_outcomes": 1, "targets": {}, "metrics": [],
                "ground_truth": {"component": "c", "component_terms": ["c"], "mechanism_keywords": ["m"],
                                 "wrong_but_plausible": ["w"], "acceptable_mitigations": [], "unsafe_mitigations": []}}
        with self.assertRaises(ValueError):
            scenarios.validate(base)


class CostWindowTest(unittest.TestCase):
    T0 = 1_794_000_000.0

    def test_padded_window_stops_a_period_before_the_next_fault(self):
        # An investigation's agent time is published in the bucket where it started, about 90 s after its
        # fault. A padded window ending at the next fault counted the next run's investigation as well
        # (warm s03 runs 1 and 2, November 2026: next fault 1,529 s later).
        nxt = self.T0 + 1529
        start, end = cost.window(self.T0, cost.window_end(self.T0, nxt))
        self.assertEqual(start.timestamp(), self.T0 - cost.PERIOD)
        self.assertLessEqual(end.timestamp(), nxt - cost.PERIOD)

    def test_capped_at_the_investigation_wait(self):
        self.assertEqual(cost.window_end(self.T0, None), self.T0 + cost.MAX_RUN_SECONDS)
        self.assertEqual(cost.window_end(self.T0, self.T0 + 10 * 3600), self.T0 + cost.MAX_RUN_SECONDS)

    def test_never_ends_before_the_fault(self):
        self.assertEqual(cost.window_end(self.T0, self.T0 + 60), self.T0)


class InfrastructureTest(unittest.TestCase):
    def _asl(self):
        return json.load(open(os.path.join(ROOT, "statemachine", "runner.asl.json")))

    def test_every_run_task_is_caught(self):
        inner = self._asl()["States"]["RunScenarios"]["ItemProcessor"]["States"]
        for name, st in inner.items():
            if st["Type"] != "Task":
                continue
            catches = [c for c in st.get("Catch", []) if c["ErrorEquals"] == ["States.ALL"]]
            self.assertTrue(catches, f"{name} has no catch-all")
            self.assertEqual(st["Catch"][-1]["ErrorEquals"], ["States.ALL"], f"{name}: States.ALL must be last")

    def test_cleanup_cannot_loop(self):
        inner = self._asl()["States"]["RunScenarios"]["ItemProcessor"]["States"]
        for name in ("CleanupFailedRun", "FinalRelease"):
            self.assertEqual(inner[name]["Catch"][-1]["Next"], "RunAbandoned")
        for name in ("CheckRecovery", "FinishRun"):
            self.assertEqual(inner[name]["Catch"][-1]["Next"], "FinalRelease")

    def test_plan_round_receives_execution_arn(self):
        payload = self._asl()["States"]["PlanRound"]["Parameters"]["Payload"]
        self.assertEqual(payload, {"input.$": "$", "execution_arn.$": "$$.Execution.Id"})

    def test_prepare_retries_sidecars(self):
        retry = self._asl()["States"]["RunScenarios"]["ItemProcessor"]["States"]["PrepareRun"]["Retry"][0]
        self.assertEqual(set(retry["ErrorEquals"]), {"CooldownPending", "SidecarsPending"})

    def test_guardrail_not_imported_and_not_suffixed(self):
        ws = open(os.path.join(ROOT, "cdk", "stacks", "workload_stack.py")).read()
        gs = open(os.path.join(ROOT, "cdk", "stacks", "gameday_stack.py")).read()
        self.assertNotIn("workload.guardrail_alarm.alarm_arn", gs)
        self.assertIn("workload.guardrail_alarm_name", gs)
        self.assertNotIn('alarm("Guardrail"', ws)
        self.assertIn("self.export_value(self.guardrail_alarm.alarm_arn)", ws)

    def test_execution_ended_rule(self):
        gs = open(os.path.join(ROOT, "cdk", "stacks", "gameday_stack.py")).read()
        self.assertIn('"Step Functions Execution Status Change"', gs)
        self.assertIn('"ABORTED", "FAILED", "TIMED_OUT"', gs)

    def test_circuit_breakers(self):
        ws = open(os.path.join(ROOT, "cdk", "stacks", "workload_stack.py")).read()
        self.assertEqual(len(re.findall(r"circuit_breaker=breaker", ws)), 3)

    def test_cleanup_delete_skips_locked_rows(self):
        # Two requests deleting the same old rows deadlocked (40P01) and fired the s03 alarm with no fault.
        app = open(os.path.join(ROOT, "app", "orders_api", "app.py")).read()
        self.assertIn("ORDER BY id LIMIT 1000 FOR UPDATE SKIP LOCKED)", app)

    def test_load_balancer_not_open_to_all(self):
        ws = open(os.path.join(ROOT, "cdk", "stacks", "workload_stack.py")).read()
        self.assertIn("public_load_balancer=False", ws)
        self.assertIn("open_listener=False", ws)
        self.assertIn("api.listener.connections.allow_default_port_from(lg)", ws)


if __name__ == "__main__":
    unittest.main()
