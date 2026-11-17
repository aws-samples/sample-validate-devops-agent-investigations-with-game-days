"""The optional cdk-nag check: off by default, pinned, and its acknowledgements cover the reviewed findings.

No CDK needed. tests/nag_report_v026.json lists every finding of the first cdk-nag run (18 November 2026, before any
acknowledgements), as rule ID -> construct paths, with the account ID replaced by the documentation placeholder.
"""
import ast
import json
import os
import re
import unittest

from tests import _paths
from stacks import nag

ACCOUNT = "111122223333"


def report():
    with open(os.path.join(_paths.ROOT, "tests", "nag_report_v026.json")) as f:
        return json.load(f)


class Node:
    def __init__(self, cid, children=()):
        self.id, self.children = cid, list(children)


class C:
    """A stand-in construct: node.id and node.children, like constructs.Construct."""

    def __init__(self, cid, *children):
        self.node = Node(cid, children)


def tree(paths):
    """A stand-in app with a construct at every path."""
    root = C("")
    for path in paths:
        node = root
        for part in path.split("/"):
            child = next((c for c in node.node.children if c.node.id == part), None)
            if child is None:
                child = C(part)
                node.node.children.append(child)
            node = child
    return root


class NagOptInTest(unittest.TestCase):
    def test_requested(self):
        for v in ("true", "True", "1", "yes", "on", True):
            self.assertTrue(nag.requested(v), v)
        for v in (None, "", "false", "0", "no", False):
            self.assertFalse(nag.requested(v), v)

    def test_module_doesnt_import_cdk_at_load_time(self):
        with open(os.path.join(_paths.ROOT, "cdk", "stacks", "nag.py")) as f:
            tree_ = ast.parse(f.read())
        top = sorted(a.name for n in tree_.body if isinstance(n, ast.Import) for a in n.names)
        top += sorted(n.module for n in tree_.body if isinstance(n, ast.ImportFrom))
        self.assertEqual(top, ["re"], "cdk_nag and aws_cdk must be imported inside functions")

    def test_app_runs_it_only_when_requested(self):
        with open(os.path.join(_paths.ROOT, "cdk", "app.py")) as f:
            src = f.read()
        self.assertIn('if nag.requested(ctx("nag")):\n    nag.enable(app)\napp.synth()', src)

    def test_requirement_is_pinned_and_separate(self):
        with open(os.path.join(_paths.ROOT, "cdk", "requirements-nag.txt")) as f:
            reqs = [line.strip() for line in f if line.strip() and not line.startswith("#")]
        self.assertEqual(reqs, ["cdk-nag==3.0.2"])
        with open(os.path.join(_paths.ROOT, "cdk", "requirements.txt")) as f:
            self.assertNotIn("cdk-nag", f.read())


class AcknowledgementTest(unittest.TestCase):
    def test_uses_the_acknowledgment_object(self):
        # aws-cdk-lib 2.277 takes Acknowledgment objects; acknowledge(id=..., reason=...) raises TypeError.
        with open(os.path.join(_paths.ROOT, "cdk", "stacks", "nag.py")) as f:
            src = f.read()
        self.assertIn(".acknowledge(Acknowledgment(id=rule, reason=reason))", src)
        self.assertNotIn(".acknowledge(id=", src)

    def test_no_account_id_or_model_id_in_the_source(self):
        with open(os.path.join(_paths.ROOT, "cdk", "stacks", "nag.py")) as f:
            src = f.read()
        self.assertEqual(re.findall(r"(?<!\d)\d{12}(?!\d)", src), [])
        self.assertNotIn("nova", src)
        self.assertNotIn("us-east-1", src)

    def test_find_walks_nested_paths_and_prefixes(self):
        app = tree(["GameDayRunner/ScoreFn/ServiceRole/DefaultPolicy/Resource",
                    "GameDayRunner/Custom::CDKBucketDeployment8693BB64968944B69AAFB0CC9EB8756C/ServiceRole"])
        self.assertEqual(nag.find(app, "GameDayRunner/ScoreFn/ServiceRole/DefaultPolicy").node.id, "DefaultPolicy")
        self.assertEqual(nag.find(app, "GameDayRunner/Custom::CDKBucketDeployment*/ServiceRole").node.id, "ServiceRole")
        with self.assertRaises(KeyError):
            nag.find(app, "GameDayRunner/ScoreFn/Missing")

    def test_every_rule_path_exists_and_has_a_reason(self):
        found = report()
        paths = sorted({p for ps in found.values() for p in ps})
        app = tree(paths)
        for path, rule, reason in nag.RULES:
            nag.find(app, path)
            self.assertGreater(len(reason), 40, rule)

    def test_rules_cover_every_non_iam5_finding(self):
        for rule, paths in report().items():
            if rule.startswith("AwsSolutions-IAM5"):
                continue
            scopes = [p for p, r, _ in nag.RULES if r == rule or r.endswith("::" + rule)]
            self.assertTrue(scopes, f"no acknowledgement for {rule}")
            for path in paths:
                self.assertTrue(any(path == s or path.startswith(s + "/") for s in scopes), f"{rule} at {path}")

    def test_every_iam5_finding_in_the_report_is_reviewed(self):
        iam5 = [r[len("AwsSolutions-IAM5["):-1] for r in report() if r.startswith("AwsSolutions-IAM5[")]
        self.assertEqual(len(iam5), 28)  # distinct finding IDs (64 findings)
        for finding in iam5:
            self.assertIsNotNone(nag.reviewed(finding), finding)

    def test_unreviewed_wildcards_stay_reported(self):
        for finding in ("Action::s3:*", "Action::iam:*",
                        "Resource::arn:<AWS::Partition>:s3:::someone-elses-bucket/*",
                        f"Resource::arn:<AWS::Partition>:cloudwatch:us-east-1:{ACCOUNT}:alarm:*",
                        f"Resource::arn:<AWS::Partition>:fis:us-east-1:{ACCOUNT}:*",
                        "Resource::arn:<AWS::Partition>:bedrock:*::foundation-model/*"):
            self.assertIsNone(nag.reviewed(finding), finding)

    def test_iam5_finding_ids_are_built_like_cdk_nags(self):
        doc = {"Statement": [
            {"Effect": "Allow", "Action": ["fis:GetExperiment", "fis:StopExperiment"],
             "Resource": {"Fn::Join": ["", ["arn:", {"Ref": "AWS::Partition"}, f":fis:us-east-1:{ACCOUNT}:experiment/*"]]}},
            {"Effect": "Allow", "Action": "lambda:InvokeFunction",
             "Resource": [{"Fn::GetAtt": ["ScoreFn93DD6C82", "Arn"]},
                          {"Fn::Join": ["", [{"Fn::GetAtt": ["ScoreFn93DD6C82", "Arn"]}, ":*"]]}]},
            {"Effect": "Allow", "Action": ["s3:GetObject*", "s3:List*"], "Resource": "*"},
            {"Effect": "Deny", "Action": "s3:*", "Resource": "*"},
        ]}
        self.assertEqual(nag.iam5_findings(doc), [
            "Action::s3:GetObject*", "Action::s3:List*", "Resource::*", "Resource::<ScoreFn93DD6C82.Arn>:*",
            f"Resource::arn:<AWS::Partition>:fis:us-east-1:{ACCOUNT}:experiment/*"])

    def test_plan_acknowledges_reviewed_wildcards_only(self):
        app = tree([p for p, _, _ in nag.RULES])
        policy = C("DefaultPolicy")
        doc = {"Statement": [{"Effect": "Allow", "Action": "s3:*",
                              "Resource": ["*", "arn:aws:s3:::someone-elses-bucket/*"]}]}
        acks = nag.plan(app, [(policy, doc)])
        self.assertEqual(len(acks), len(nag.RULES) + 1)
        construct, rule, reason = acks[-1]
        self.assertIs(construct, policy)
        self.assertEqual(rule, "AwsSolutions-IAM5[Resource::*]")


if __name__ == "__main__":
    unittest.main()
