"""Tests for the v0.2.1 runner fixes: atomic lock, replacement runs, learning lift, account masking."""
import json
import os
import unittest

from botocore.exceptions import ClientError

from tests import _paths
from gameday import lift, manifest, masking, replacements, store

ROOT = _paths.ROOT


class ConditionalTable:
    """Just enough of a DynamoDB Table for store.acquire_lock and store.release_lock."""

    def __init__(self):
        self.items = {}

    @staticmethod
    def _fail():
        return ClientError({"Error": {"Code": "ConditionalCheckFailedException", "Message": "x"}}, "PutItem")

    def _free_or_mine(self, key, me):
        cur = self.items.get(key, {}).get("run_id")
        return cur is None or cur == me

    def put_item(self, Item, ConditionExpression=None, ExpressionAttributeValues=None):  # noqa: N803
        key = (Item["pk"], Item["sk"])
        if ConditionExpression and not self._free_or_mine(key, ExpressionAttributeValues[":me"]):
            raise self._fail()
        self.items[key] = dict(Item)

    def update_item(self, Key, UpdateExpression, ConditionExpression, ExpressionAttributeValues):  # noqa: N803
        key = (Key["pk"], Key["sk"])
        if not self._free_or_mine(key, ExpressionAttributeValues[":me"]):
            raise self._fail()
        self.items.setdefault(key, dict(Key))["run_id"] = None


class AtomicLockTest(unittest.TestCase):
    def setUp(self):
        self.t = ConditionalTable()
        self._orig = store._TABLE
        store._TABLE = self.t

    def tearDown(self):
        store._TABLE = self._orig

    def holder(self):
        return self.t.items.get(("SPACE#sp", "CURRENT"), {}).get("run_id")

    def test_first_run_takes_free_lock(self):
        self.assertTrue(store.acquire_lock("sp", "a", execution_arn="arn:1"))
        self.assertEqual(self.holder(), "a")

    def test_second_run_cannot_take_held_lock(self):
        store.acquire_lock("sp", "a")
        self.assertFalse(store.acquire_lock("sp", "b"))
        self.assertEqual(self.holder(), "a")

    def test_retry_by_holder_is_idempotent(self):
        store.acquire_lock("sp", "a")
        self.assertTrue(store.acquire_lock("sp", "a"))

    def test_released_lock_can_be_taken(self):
        store.acquire_lock("sp", "a")
        self.assertTrue(store.release_lock("sp", "a"))
        self.assertTrue(store.acquire_lock("sp", "b"))

    def test_release_by_non_holder_fails(self):
        store.acquire_lock("sp", "a")
        self.assertFalse(store.release_lock("sp", "b"))
        self.assertEqual(self.holder(), "a")

    def test_prepare_run_writes_lock_with_one_conditional_call(self):
        src = open(os.path.join(ROOT, "src", "gameday", "handlers", "prepare_run.py")).read()
        self.assertIn("store.acquire_lock(", src)
        self.assertNotIn('"CURRENT", run_id=', src)  # no unconditional put of the lock


def run(rid, scenario, idx):
    return {"round": "r", "scenario_id": scenario, "run_index": idx, "run_id": rid, "execution_arn": "arn"}


class ReplacementTest(unittest.TestCase):
    RUNS = [run("a1", "s03", 1), run("a2", "s03", 2), run("a3", "s03", 3),
            run("b1", "s05", 1), run("b2", "s05", 2), run("b3", "s05", 3),
            run("c1", "s01", 1), run("c2", "s01", 2), run("c3", "s01", 3)]

    def ids(self):
        n = iter(range(100))
        return lambda: f"new{next(n)}"

    def test_invalid_and_failed_runs_are_replaced(self):
        status = {"a2": "INVALID", "b1": "FAILED"}.get
        out, replaced = replacements.plan(self.RUNS, lambda r: status(r, "SCORED"), 3, 3, new_id=self.ids())
        self.assertEqual([(r["scenario_id"], r["run_index"], r["replaces"]) for r in out],
                         [("s03", 4, "a2"), ("s05", 4, "b1")])
        self.assertEqual(replaced, ["a2", "b1"])
        self.assertEqual(out[1]["replaces_status"], "FAILED")

    def test_low_scores_are_never_replaced(self):
        out, _ = replacements.plan(self.RUNS, lambda r: "SCORED", 3, 3)
        self.assertEqual(out, [])

    def test_budget_limits_replacements(self):
        status = {"a1": "INVALID", "a2": "INVALID", "b1": "INVALID"}.get
        out, _ = replacements.plan(self.RUNS, lambda r: status(r, "SCORED"), 3, 2, new_id=self.ids())
        self.assertEqual([r["replaces"] for r in out], ["a1", "a2"])
        self.assertEqual([r["run_index"] for r in out], [4, 5])

    def test_run_without_result_is_replaced(self):
        out, _ = replacements.plan(self.RUNS, lambda r: None if r == "c3" else "SCORED", 3, 3)
        self.assertEqual((out[0]["replaces"], out[0]["replaces_status"]), ("c3", "NO_RESULT"))

    def test_already_replaced_run_is_skipped_and_replacement_can_be_replaced(self):
        runs = self.RUNS + [{**run("new0", "s03", 4), "replaces": "a2"}]
        status = {"a2": "INVALID", "new0": "INVALID"}.get
        out, _ = replacements.plan(runs, lambda r: status(r, "SCORED"), 3, 3, already_replaced=["a2"],
                                   new_id=self.ids())
        self.assertEqual([(r["replaces"], r["run_index"]) for r in out], [("new0", 5)])

    def test_not_replaced_once_scenario_has_enough_scored_runs(self):
        runs = self.RUNS + [run("x4", "s03", 4)]
        status = {"a2": "INVALID"}.get
        out, _ = replacements.plan(runs, lambda r: status(r, "SCORED"), 3, 3)
        self.assertEqual(out, [])


class StateMachineLoopTest(unittest.TestCase):
    def test_replacement_loop(self):
        asl = json.load(open(os.path.join(ROOT, "statemachine", "runner.asl.json")))
        st = asl["States"]
        self.assertEqual(st["RunScenarios"]["Next"], "PlanReplacements")
        self.assertEqual(st["PlanReplacements"]["Next"], "ReplacementsChoice")
        choice = st["ReplacementsChoice"]
        self.assertEqual(choice["Choices"][0], {"Variable": "$.runs[0]", "IsPresent": True, "Next": "RunScenarios"})
        self.assertEqual(choice["Default"], "SummarizeRound")
        self.assertEqual(st["PlanReplacements"]["Catch"][0]["Next"], "SummarizeRound")


def rr(scenario, value, status="SCORED", metric="investigation_seconds"):
    return {"scenario_id": scenario, "status": status, metric: value}


class LiftTest(unittest.TestCase):
    def test_faster_in_every_scenario(self):
        base = [rr(s, v) for s in ("a", "b", "c") for v in (300, 310, 290)]
        cur = [rr(s, v) for s in ("a", "b", "c") for v in (250, 260, 255)]
        m = lift.compare(base, cur, metrics=("investigation_seconds",))["metrics"]["investigation_seconds"]
        self.assertEqual((m["scenarios_compared"], m["scenarios_lower"]), (3, 3))
        self.assertAlmostEqual(m["overall_change_pct"], (255 / 300 - 1) * 100, places=0)
        self.assertEqual(m["test"]["method"], "exact")
        self.assertLess(m["test"]["p_one_sided_lower"], 0.01)

    def test_no_difference_is_not_significant(self):
        base = [rr(s, v) for s in ("a", "b") for v in (300, 250, 280)]
        cur = [rr(s, v) for s in ("a", "b") for v in (290, 260, 275)]
        t = lift.compare(base, cur, metrics=("investigation_seconds",))["metrics"]["investigation_seconds"]["test"]
        self.assertGreater(t["p_two_sided"], 0.2)

    def test_unscored_and_missing_values_ignored(self):
        base = [rr("a", 300), rr("a", None), rr("a", 900, status="INVALID")]
        cur = [rr("a", 200), rr("b", 100)]
        m = lift.compare(base, cur, metrics=("investigation_seconds",))["metrics"]["investigation_seconds"]
        self.assertEqual(m["scenarios_compared"], 1)
        self.assertEqual(m["per_scenario"]["a"]["n_baseline"], 1)

    def test_scenario_differences_cannot_create_an_effect(self):
        # Same values in both rounds; scenario b is 10x slower than a. Stratification keeps p high.
        base = [rr("a", v) for v in (100, 110)] + [rr("b", v) for v in (1000, 1100)]
        cur = [rr("a", v) for v in (110, 100)] + [rr("b", v) for v in (1100, 1000)]
        t = lift.compare(base, cur, metrics=("investigation_seconds",))["metrics"]["investigation_seconds"]["test"]
        self.assertEqual(t["p_two_sided"], 1.0)

    def test_run_summary_keeps_baseline_fields(self):
        s = lift.run_summary({"run_id": "x", "scenario_id": "s", "status": "SCORED", "investigation_seconds": 5,
                              "seconds_to_first_correct_finding": 3, "result": {"score": 99.0}})
        self.assertEqual((s["score"], s["investigation_seconds"], s["seconds_to_first_correct_finding"]), (99.0, 5, 3))


class LearningLiftScriptTest(unittest.TestCase):
    def setUp(self):
        import importlib.util
        import tempfile
        spec = importlib.util.spec_from_file_location("learning_lift", os.path.join(ROOT, "scripts", "learning_lift.py"))
        self.ll = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.ll)
        self.dir = tempfile.mkdtemp()

    def write(self, name, data):
        path = os.path.join(self.dir, name)
        with open(path, "w") as f:
            json.dump(data, f)
        return path

    def test_reads_runs_table_export_and_first_file_wins(self):
        export = {"Items": [
            {"pk": {"S": "RUN#a"}, "sk": {"S": "RESULT"}, "round": {"S": "r2"}, "scenario_id": {"S": "s01"},
             "run_index": {"N": "1"}, "status": {"S": "SCORED"}, "investigation_seconds": {"N": "250"},
             "seconds_to_first_correct_finding": {"NULL": True}, "result": {"M": {"score": {"N": "99.5"}}}},
            {"pk": {"S": "RUN#b"}, "sk": {"S": "RESULT"}, "round": {"S": "r1"}, "scenario_id": {"S": "s01"},
             "run_index": {"N": "1"}, "status": {"S": "SCORED"}, "investigation_seconds": {"N": "0"}},
            {"pk": {"S": "RUN#a"}, "sk": {"S": "META"}, "round": {"S": "r2"}}]}
        rescored = {"runs": [{"pk": "RUN#b", "round": "r1", "scenario_id": "s01", "run_index": 1, "status": "SCORED",
                              "seconds_to_first_correct_finding": 300.0, "result": {"score": 98.0}}]}
        runs = self.ll.load_runs([self.write("rescore.json", rescored), self.write("export.json", export)])
        by = {r["run_id"]: r for r in runs}
        self.assertEqual(set(by), {"a", "b"})
        self.assertEqual(by["b"]["seconds_to_first_correct_finding"], 300.0)  # from the first file
        self.assertEqual((by["a"]["investigation_seconds"], by["a"]["score"]), (250.0, 99.5))

    def write_csv(self, name, rows):
        path = os.path.join(self.dir, name)
        with open(path, "w") as f:
            f.write("round,scenario_id,run_index,investigation_seconds,investigation_cost_usd\n")
            f.writelines(f"{r},{s},{i},{sec},{sec * 0.0083:.4f}\n" for r, s, i, sec in rows)
        return path

    def s03_export(self):
        # Round 2026Q4-r2-cold: FinishRun recorded s03 at 2 agent-seconds; CloudWatch later showed 268.
        return self.write("export.json", {"Items": [
            {"pk": {"S": "RUN#c"}, "sk": {"S": "RESULT"}, "round": {"S": "r2"}, "scenario_id": {"S": "s03"},
             "run_index": {"N": "1"}, "status": {"S": "SCORED"}, "investigation_seconds": {"N": "2"},
             "investigation_cost_usd": {"N": "0.0166"}, "result": {"M": {"score": {"N": "100"}}}}]})

    def test_recorded_cost_wins_by_default(self):
        runs = self.ll.load_runs([self.s03_export()], [self.write_csv("c.csv", [("r2", "s03", 1, 268)])])
        self.assertEqual((runs[0]["investigation_seconds"], runs[0]["cost_source"]), (2.0, "runs"))

    def test_cost_wins_replaces_recorded_cost(self):
        runs = self.ll.load_runs([self.s03_export()], [self.write_csv("c.csv", [("r2", "s03", 1, 268)])],
                                 cost_wins=True)
        self.assertEqual((runs[0]["investigation_seconds"], runs[0]["cost_source"]), (268.0, "cost file"))
        self.assertAlmostEqual(runs[0]["investigation_cost_usd"], 268 * 0.0083, places=4)

    def test_cost_files_repeatable_first_file_wins(self):
        first = self.write_csv("first.csv", [("r2", "s03", 1, 268)])
        second = self.write_csv("second.csv", [("r2", "s03", 1, 999), ("r1", "s03", 1, 301)])
        cost = self.ll.load_costs([first, second])
        self.assertEqual(float(cost[("r2", "s03", 1)]["investigation_seconds"]), 268.0)
        self.assertEqual(float(cost[("r1", "s03", 1)]["investigation_seconds"]), 301.0)

    def test_cli_accepts_two_cost_files_and_cost_wins(self):
        r1 = self.write("r1.json", {"runs": [{"pk": "RUN#d", "round": "r1", "scenario_id": "s03", "run_index": 1,
                                              "status": "SCORED", "result": {"score": 100.0}}]})
        out = os.path.join(self.dir, "lift.json")
        res = self.ll.main(["--runs", r1, "--runs", self.s03_export(),
                            "--cost", self.write_csv("a.csv", [("r1", "s03", 1, 301)]),
                            "--cost", self.write_csv("b.csv", [("r2", "s03", 1, 268)]), "--cost-wins",
                            "--baseline", "r1", "--current", "r2", "--out", out])
        per = res["metrics"]["investigation_seconds"]["per_scenario"]["s03"]
        self.assertEqual((per["median_baseline"], per["median_current"]), (301.0, 268.0))


class MaskingTest(unittest.TestCase):
    ACCT = "123456789012"

    def test_arn_and_bare_id_masked(self):
        text = (f"alarm arn:aws:cloudwatch:us-east-1:{self.ACCT}:alarm:gameday-s01 in account {self.ACCT}, "
                f"image {self.ACCT}.dkr.ecr.us-east-1.amazonaws.com/orders")
        out, n = masking.mask_text(text)
        self.assertNotIn(self.ACCT, out)
        self.assertEqual(n, 3)
        self.assertIn("arn:aws:cloudwatch:us-east-1:111122223333:alarm:gameday-s01", out)

    def test_longer_numbers_untouched(self):
        out, n = masking.mask_text(f"arn:aws:iam::{self.ACCT}:role/x ts 1{self.ACCT}9")
        self.assertIn(f"1{self.ACCT}9", out)
        self.assertEqual(n, 1)

    def test_extra_id_masked_without_arn(self):
        out, n = masking.mask_text(f"account {self.ACCT}", extra=[self.ACCT])
        self.assertEqual((out, n), ("account 111122223333", 1))

    def test_mask_json_records(self):
        recs = [{"recordType": "finding", "content": json.dumps({"title": f"role arn:aws:iam::{self.ACCT}:role/r"})}]
        out, n = masking.mask(recs)
        self.assertEqual(n, 1)
        self.assertIn("111122223333", out[0]["content"])

    def test_score_step_masks_archive_by_default(self):
        src = open(os.path.join(ROOT, "src", "gameday", "handlers", "score_investigation.py")).read()
        self.assertIn('os.environ.get("MASK_ACCOUNT_IDS", "true")', src)
        self.assertIn("Body=json.dumps(archived", src)


def mem(aid, atype, **md):
    return {"assetId": aid, "assetType": atype, "metadata": md, "version": 3, "updatedAt": "2026-11-16 09:58:00+00:00"}


class MemoryRecordTest(unittest.TestCase):
    """Names Monitors gave memories on 16 November, and memories no name check can catch."""
    MONITORS = mem("st-1", "memory_store", name="monitors")

    def test_separator_variants_match(self):
        for name in ("orders-api-latency", "orders_api_latency", "orders api latency", "ordersapilatency",
                     "Orders-API-Latency"):
            assets = [self.MONITORS, mem("m-1", "memory", name=name, memory_store_id="st-1", status="ACTIVE")]
            self.assertEqual(manifest.classify(assets, ["orders-api-latency"])[0], "warm", name)

    def test_folded_names_of_other_monitors_dont_match(self):
        assets = [self.MONITORS, mem("m-1", "memory", name="ordersapi5xx", memory_store_id="st-1")]
        self.assertEqual(manifest.classify(assets, ["orders-api-latency"])[0], "cold")

    def test_inactive_folded_name_is_cold(self):
        assets = [self.MONITORS,
                  mem("m-1", "memory", name="ordersapilatency", memory_store_id="st-1", status="INACTIVE")]
        self.assertEqual(manifest.classify(assets, ["orders-api-latency"])[0], "cold")

    def test_separator_only_key_matches_nothing(self):
        assets = [self.MONITORS, mem("m-1", "memory", name="anything", memory_store_id="st-1")]
        self.assertEqual(manifest.classify(assets, ["-", "_"])[0], "cold")

    def test_record_lists_every_active_memory_whatever_its_name(self):
        assets = [self.MONITORS, mem("st-2", "memory_store", name="tool-use-best-practices"),
                  mem("m-1", "memory", name="latency on the orders service", memory_store_id="st-1"),
                  mem("m-2", "memory", name="categories/mitigation-proposals", memory_store_id="st-2"),
                  mem("m-3", "memory", name="ordersapi5xx", memory_store_id="st-1", status="INACTIVE")]
        self.assertEqual(manifest.classify(assets, ["orders-api-latency"])[0], "cold")  # the name check misses m-1
        rec = manifest.active_memories(assets)
        self.assertEqual(rec["active_memory_count"], 2)
        self.assertEqual(rec["active_learning_memory_count"], 1)
        self.assertEqual([(r["assetId"], r["store"], r["learning"]) for r in rec["active_memories"]],
                         [("m-1", "monitors", True), ("m-2", "tool-use-best-practices", False)])
        self.assertEqual({r["version"] for r in rec["active_memories"]}, {3})
        self.assertTrue(all(r["updatedAt"] for r in rec["active_memories"]))

    def test_label_and_record_come_from_one_listing(self):
        calls = []

        class Agent:
            def list_assets(self, **kw):
                calls.append(kw)
                return {"assets": [MemoryRecordTest.MONITORS,
                                   mem("m-1", "memory", name="ordersapilatency", memory_store_id="st-1")]}
        label, evidence, rec = manifest.memory_state(Agent(), "s", "gameday-s01-orders-api-latency-r1",
                                                     ["orders-api-latency"])
        self.assertEqual((label, evidence[0]["assetId"], rec["active_memory_count"], len(calls)),
                         ("warm", "m-1", 1, 1))

    def test_listing_error_is_recorded(self):
        class Agent:
            def list_assets(self, **_):
                raise RuntimeError("AccessDenied")
        label, _, rec = manifest.memory_state(Agent(), "s", "x", ["orders-api-latency"])
        self.assertEqual(label, "unknown")
        self.assertIsNone(rec["active_memories"])
        self.assertIn("AccessDenied", rec["memory_listing_error"])

    def test_prepare_run_stores_the_record_in_meta(self):
        src = open(os.path.join(ROOT, "src", "gameday", "handlers", "prepare_run.py")).read()
        self.assertIn("manifest.memory_state(", src)
        self.assertIn("**memories, **run)", src)


if __name__ == "__main__":
    unittest.main()
