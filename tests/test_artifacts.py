"""Static checks on the state machine, FIS templates and scenarios. No AWS calls."""
import json
import os
import re
import unittest

import yaml

from tests import _paths
from gameday import scenarios
from stacks.fis_cfn import fill, to_cfn

ROOT = _paths.ROOT
SUBS = {"ClusterName": "gameday", "OrdersApiService": "orders-api", "ReportingWorkerService": "reporting-worker",
        "DbSubnetCidrs": "10.0.4.0/24,10.0.5.0/24", "DbClusterArn": "arn:aws:rds:us-east-1:111122223333:cluster:orders-db",
        "GuardrailAlarmArn": "arn:aws:cloudwatch:us-east-1:111122223333:alarm:guard",
        "FisRoleArn": "arn:aws:iam::111122223333:role/fis"}
NETWORK_ACTIONS = {"aws:ecs:task-network-latency", "aws:ecs:task-network-blackhole-port",
                   "aws:ecs:task-network-packet-loss"}


def load_asl():
    with open(os.path.join(ROOT, "statemachine", "runner.asl.json")) as f:
        return json.load(f)


def walk_states(states):
    for name, st in states.items():
        yield name, st, states
        if st["Type"] == "Map":
            yield from walk_states(st["ItemProcessor"]["States"])


class StateMachineTest(unittest.TestCase):
    def test_transitions_resolve_and_all_states_reachable(self):
        asl = load_asl()

        def check(block):
            states, start = block["States"], block["StartAt"]
            self.assertIn(start, states)
            seen, todo = set(), [start]
            while todo:
                n = todo.pop()
                if n in seen:
                    continue
                seen.add(n)
                st = states[n]
                nexts = [st.get("Next"), st.get("Default")] + [c["Next"] for c in st.get("Choices", [])] + \
                        [c["Next"] for c in st.get("Catch", [])]
                for x in filter(None, nexts):
                    self.assertIn(x, states, f"{n} -> {x}")
                    todo.append(x)
                if st["Type"] == "Map":
                    check(st["ItemProcessor"])
            self.assertEqual(seen, set(states), "unreachable states")
        check(asl)

    def test_task_token_wait_has_timeout_and_catch(self):
        for name, st, _ in walk_states(load_asl()["States"]):
            if st.get("Resource", "").endswith(".waitForTaskToken"):
                self.assertEqual(st["TimeoutSeconds"], 2700)
                self.assertEqual(st["Catch"][0]["ErrorEquals"], ["States.Timeout"])

    def test_runs_are_sequential(self):
        self.assertEqual(load_asl()["States"]["RunScenarios"]["MaxConcurrency"], 1)

    def test_substitutions_match_stack(self):
        text = open(os.path.join(ROOT, "statemachine", "runner.asl.json")).read()
        placeholders = set(re.findall(r"\$\{(\w+)\}", text))
        stack = open(os.path.join(ROOT, "cdk", "stacks", "gameday_stack.py")).read()
        handlers = set(re.findall(r'"(\w+)": \("\w+", \d+\)', stack)) - {"Listener"}
        self.assertEqual(placeholders, {f"{h}Fn" for h in handlers} | {"TableName"})


class FisTemplateTest(unittest.TestCase):
    def templates(self):
        d = os.path.join(ROOT, "fis_templates")
        for name in sorted(os.listdir(d)):
            with open(os.path.join(d, name)) as f:
                yield name, json.loads(fill(f.read(), SUBS))

    def test_structure(self):
        for name, t in self.templates():
            self.assertTrue(t["stopConditions"], name)
            self.assertEqual(t["stopConditions"][0]["source"], "aws:cloudwatch:alarm")
            for aname, action in t["actions"].items():
                for k, v in action.get("parameters", {}).items():
                    self.assertIsInstance(v, str, f"{name}:{aname}.{k} must be a string")
                for tgt in action.get("targets", {}).values():
                    self.assertIn(tgt, t["targets"], f"{name}:{aname}")
                for dep in action.get("startAfter", []):
                    self.assertIn(dep, t["actions"])
                if action["actionId"] in NETWORK_ACTIONS:
                    self.assertEqual(action["parameters"].get("useEcsFaultInjectionEndpoints"), "true")
            net = [a for a in t["actions"].values() if a["actionId"] in NETWORK_ACTIONS]
            self.assertLessEqual(len(net), 1, f"{name}: network actions can't run in parallel")
            self.assertNotIn("scenario", json.dumps(t.get("tags", {})).lower(), "tags must stay opaque")

    def test_cfn_conversion(self):
        for name, t in self.templates():
            cfn = to_cfn(t)
            self.assertEqual(set(cfn), {"Description", "Targets", "Actions", "StopConditions", "RoleArn", "Tags"})
            for a in cfn["Actions"].values():
                self.assertIn("ActionId", a)

    def test_unfilled_placeholder_detected(self):
        with self.assertRaises(ValueError):
            fill('{"x": "{{Missing}}"}', {})


class ScenarioTest(unittest.TestCase):
    def test_all_scenarios_valid(self):
        d = os.path.join(ROOT, "scenarios")
        ids = []
        for name in sorted(os.listdir(d)):
            with open(os.path.join(d, name)) as f:
                s = scenarios.validate(yaml.safe_load(f))
            ids.append(s["id"])
            self.assertEqual(name, f"{s['id']}.yaml")
            if s["fault"]["type"] == "fis":
                self.assertTrue(os.path.exists(os.path.join(ROOT, s["fault"]["template"])), s["id"])
        self.assertEqual(len(ids), 5)

    def test_alarms_exist_in_workload_stack(self):
        stack = open(os.path.join(ROOT, "cdk", "stacks", "workload_stack.py")).read()
        d = os.path.join(ROOT, "scenarios")
        for name in os.listdir(d):
            with open(os.path.join(d, name)) as f:
                s = yaml.safe_load(f)
            for key in ("symptom_alarm", "distractor_alarm"):
                if key in s:
                    self.assertIn(f'"{s[key]}"', stack, f"{name}: {s[key]}")

    def test_validation_catches_overlap(self):
        bad = {"id": "x", "title": "x", "fault": {"type": "fis"}, "symptom_alarm": "a", "expected_outcomes": 1,
               "targets": {}, "metrics": [],
               "ground_truth": {"component": "c", "component_terms": ["c"], "mechanism_keywords": ["slow queries"],
                                "wrong_but_plausible": ["slow queries"], "acceptable_mitigations": [],
                                "unsafe_mitigations": []}}
        with self.assertRaises(ValueError):
            scenarios.validate(bad)


if __name__ == "__main__":
    unittest.main()
