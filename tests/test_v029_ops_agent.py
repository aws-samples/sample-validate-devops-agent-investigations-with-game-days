"""Tests for v0.2.9: AWS Ops Agent (formerly AWS DevOps Agent) settings that change what a game day measures.

Directed actions (off by default) let the agent carry out approved mitigation steps, so pre-flight warns when they're
on and each round's manifest records them. The cold-round check covers every memory store, not only monitors.
The response shapes are from the documentation; these tests don't call AWS.
"""
import os
import re
import unittest

from gameday import agentspace, events, manifest
from tests import _paths


def memory(aid, store, status="ACTIVE", name=None):
    return {"assetId": aid, "assetType": "memory", "version": 1,
            "metadata": {"name": name or aid, "memory_store_id": store, "status": status}}


def store(aid, name, status=None):
    md = {"name": name}
    if status:
        md["status"] = status
    return {"assetId": aid, "assetType": "memory_store", "version": 1, "metadata": md}


class FakeAgent:
    def __init__(self, space=None, pages=None, fail=(), assets=None):
        self.space, self.pages, self.fail, self.assets = space, pages or [{"associations": []}], set(fail), assets
        self.calls = []

    def get_agent_space(self, **kw):
        self.calls.append(("get_agent_space", kw))
        if "get" in self.fail:
            raise RuntimeError("AccessDenied")
        return self.space

    def list_associations(self, **kw):
        self.calls.append(("list_associations", kw))
        if "assoc" in self.fail:
            raise RuntimeError("AccessDenied")
        return self.pages[1] if kw.get("nextToken") else self.pages[0]

    def list_assets(self, **kw):
        if self.assets is None:
            raise RuntimeError("Throttling")
        return {"assets": self.assets}


class DirectedActionsTest(unittest.TestCase):
    def test_reads_the_preference_wherever_it_is(self):
        self.assertTrue(agentspace.directed_actions({"agentSpace": {"preferences": {"elevatedActionsEnabled": True}}}))
        self.assertTrue(agentspace.directed_actions({"preferences": {"elevatedActionsEnabled": "true"}}))
        self.assertFalse(agentspace.directed_actions({"agentSpace": {"preferences": {"elevatedActionsEnabled": "false"}}}))

    def test_default_is_off_when_preferences_are_readable(self):
        self.assertFalse(agentspace.directed_actions({"agentSpace": {"name": "gameday", "preferences": {}}}))

    def test_unreadable_is_none_not_off(self):
        self.assertIsNone(agentspace.directed_actions({"agentSpace": {"name": "gameday"}}))
        self.assertIsNone(agentspace.directed_actions(None))

    def test_preflight_verdict(self):
        self.assertEqual(agentspace.preflight_verdict({"preferences": {}})[0], "PASS")
        status, detail = agentspace.preflight_verdict({"preferences": {"elevatedActionsEnabled": True}})
        self.assertEqual(status, "WARN")
        self.assertIn("Agent Actions", detail)
        self.assertIn("replaces the whole preference set", detail)
        self.assertEqual(agentspace.preflight_verdict({})[0], "WARN")

    def test_elevated_roles_are_counted_not_recorded(self):
        assoc = [{"configuration": {"aws": {"agentElevatedRoleArn": "arn:aws:iam::111122223333:role/x"}}},
                 {"configuration": {"aws": {"assumableRoleArn": "arn:aws:iam::111122223333:role/y"}}}]
        agent = FakeAgent(space={"agentSpace": {"preferences": {"elevatedActionsEnabled": False}}},
                          pages=[{"associations": assoc[:1], "nextToken": "t"}, {"associations": assoc[1:]}])
        s = agentspace.settings(agent, "as-1")
        self.assertEqual(s, {"directed_actions_enabled": False, "preferences": {"elevatedActionsEnabled": False},
                             "elevated_role_registrations": 1})
        self.assertNotIn("111122223333", repr(s))
        self.assertEqual([c[1].get("nextToken") for c in agent.calls if c[0] == "list_associations"], [None, "t"])

    def test_settings_are_best_effort(self):
        s = agentspace.settings(FakeAgent(fail={"get", "assoc"}), "as-1")
        self.assertIsNone(s["directed_actions_enabled"])
        self.assertIsNone(s["elevated_role_registrations"])
        self.assertEqual(len(s["errors"]), 2)


class ColdRoundCheckTest(unittest.TestCase):
    def test_store_kinds(self):
        kinds = {n: manifest.store_kind(n) for n in ("monitors", "Reflections", "tool-use-best-practices",
                 "chat_tool_use_best_practices", "directives", "understanding-agent-space",
                 "understanding-pipeline-topology", "understanding-dependencies", "runbooks")}
        self.assertEqual(kinds, {"monitors": "monitors", "Reflections": "reflections",
                                 "tool-use-best-practices": "tool-use", "chat_tool_use_best_practices": "tool-use",
                                 "directives": "directives", "understanding-agent-space": "understanding",
                                 "understanding-pipeline-topology": "understanding",
                                 "understanding-dependencies": "understanding", "runbooks": "custom"})

    def test_monitors_store_with_an_active_memory_is_not_ready(self):
        assets = [store("s1", "monitors"), memory("m1", "s1"), memory("m2", "s1", "INACTIVE"),
                  store("s2", "reflections"), memory("r1", "s2", "INACTIVE"),
                  store("s3", "understanding-agent-space"), memory("t1", "s3"),
                  store("s4", "runbooks"), memory("c1", "s4")]
        rows = {r["name"]: r for r in manifest.cold_round_check(assets)}
        self.assertFalse(rows["monitors"]["ok"])
        self.assertEqual((rows["monitors"]["active_memories"], rows["monitors"]["memories"]), (1, 2))
        self.assertTrue(rows["reflections"]["ok"])
        self.assertFalse(rows["reflections"]["on"])
        self.assertEqual(rows["understanding-agent-space"]["action"], "keep on")
        ready, off, review = manifest.cold_round_ready(list(rows.values()))
        self.assertEqual((ready, off, review), (False, ["monitors"], ["runbooks"]))

    def test_all_off_is_ready(self):
        assets = [store("s1", "monitors"), memory("m1", "s1", "INACTIVE"), store("s2", "reflections", "INACTIVE"),
                  store("s3", "understanding-agent-space"), memory("t1", "s3")]
        self.assertEqual(manifest.cold_round_ready(manifest.cold_round_check(assets)), (True, [], []))

    def test_empty_learning_store_that_is_on_still_fails(self):
        # its learning task can write to it during the round
        rows = manifest.cold_round_check([store("s1", "monitors")])
        self.assertEqual((rows[0]["on"], rows[0]["ok"]), (True, False))


class ManifestTest(unittest.TestCase):
    def test_manifest_records_settings_counts_and_cold_round_check(self):
        assets = [store("s1", "monitors"), memory("m1", "s1", "INACTIVE"), {"assetId": "k1", "assetType": "skill"}]
        agent = FakeAgent(space={"agentSpace": {"preferences": {}}}, assets=assets)
        m = manifest.build_manifest(agent, "as-1", "judge-1")
        self.assertEqual(m["asset_counts"], {"memory_store": 1, "memory": 1, "skill": 1})
        self.assertFalse(m["agent_space_settings"]["directed_actions_enabled"])
        self.assertEqual([r["name"] for r in m["cold_round_check"]], ["monitors"])

    def test_settings_recorded_even_when_assets_fail(self):
        m = manifest.build_manifest(FakeAgent(space={"preferences": {"elevatedActionsEnabled": True}}), "as-1", "j")
        self.assertTrue(str(m["assets"]).startswith("unavailable"))
        self.assertNotIn("cold_round_check", m)
        self.assertTrue(m["agent_space_settings"]["directed_actions_enabled"])


class StackAndDocsTest(unittest.TestCase):
    def read(self, *parts):
        with open(os.path.join(_paths.ROOT, *parts), encoding="utf-8") as f:
            return f.read()

    def test_plan_round_can_read_agent_space_settings_on_the_space_only(self):
        src = self.read("cdk", "stacks", "gameday_stack.py")
        block = src[src.index('fns["PlanRound"].add_to_role_policy(iam.PolicyStatement('):][:400]
        self.assertIn('arn("aidevops", f"agentspace/{agent_space_id}")', block)
        self.assertIn('"aidevops:GetAgentSpace", "aidevops:ListAssociations"', block)

    def test_listener_still_takes_only_final_events(self):
        self.assertEqual(set(events.FINAL_DETAIL_TYPES), {
            "Investigation Completed", "Investigation Failed", "Investigation Timed Out", "Investigation Cancelled",
            "Investigation Linked", "Investigation Skipped"})

    def test_docs_use_the_new_name(self):
        readme, deploy = self.read("README.md"), self.read("DEPLOY.md")
        self.assertTrue(readme.startswith("# Validate AWS Ops Agent investigations with game days"))
        self.assertIn("formerly AWS DevOps Agent", readme)
        self.assertTrue(deploy.startswith("# Deploy and run the AWS Ops Agent game day"))
        self.assertNotIn("aws.amazon.com/devops-agent/", readme + deploy)

    def test_deploy_step_9_items_are_numbered_in_order(self):
        deploy = self.read("DEPLOY.md")
        step9 = deploy[deploy.index("## Step 9"):deploy.index("## Step 10")]
        self.assertEqual([int(n) for n in re.findall(r"^(\d+)\. \*\*", step9, re.M)], [1, 2, 3, 4, 5, 6, 7])


if __name__ == "__main__":
    unittest.main()
