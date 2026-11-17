"""IAM scope checks on the CDK stacks, read from source (no CDK synth, no AWS calls).

Every statement with Resource "*" must contain only actions that have no resource type, or that FIS needs for its
own target lookups. Everything else must name the resources it acts on.
"""
import ast
import os
import unittest

from tests import _paths

STACKS = [os.path.join(_paths.ROOT, "cdk", "stacks", f) for f in ("gameday_stack.py", "workload_stack.py")]
ALLOWED_ON_STAR = {
    # no resource type, or list and describe calls that FIS and the runner make without an ARN
    "ecs:DescribeTasks", "ecs:ListTasks", "ecs:DescribeServices", "ecs:DescribeContainerInstances",
    "ecs:DescribeTaskDefinition", "ec2:DescribeInstances", "ec2:DescribeSubnets", "tag:GetResources",
    "rds:DescribeDBClusters", "ssm:ListCommands", "ssm:CancelCommand", "ssm:DescribeInstanceInformation",
    "ssm:CreateActivation", "ssm:AddTagsToResource", "ssm:DeleteActivation", "fis:ListExperiments",
    "cloudwatch:GetMetricData", "cloudwatch:PutMetricData",
}
NEED_CONDITION = {"cloudwatch:PutMetricData"}


def statements(path):
    with open(path) as f:
        tree = ast.parse(f.read())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "PolicyStatement":
            kw = {k.arg: k.value for k in node.keywords}
            actions = [e.value for e in getattr(kw.get("actions"), "elts", []) if isinstance(e, ast.Constant)]
            res = kw.get("resources")
            star = isinstance(res, ast.List) and any(isinstance(e, ast.Constant) and e.value == "*" for e in res.elts)
            yield node.lineno, actions, star, "conditions" in kw


def load_judge_model_arns():
    path = STACKS[0]
    with open(path) as f:
        src = f.read()
    tree = ast.parse(src)
    ns = {}
    for node in tree.body:
        if (isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "PROFILE_PREFIXES" for t in node.targets)) or \
                (isinstance(node, ast.FunctionDef) and node.name == "judge_model_arns"):
            exec(compile(ast.get_source_segment(src, node), path, "exec"), ns)
    return ns["judge_model_arns"]


def arn(service, resource, region="us-east-1", account="111122223333"):
    return f"arn:aws:{service}:{region}:{account}:{resource}"


class IamScopeTest(unittest.TestCase):
    def test_wildcard_resources_only_for_allowed_actions(self):
        found = 0
        for path in STACKS:
            for line, actions, star, has_condition in statements(path):
                if not star:
                    continue
                found += 1
                where = f"{os.path.basename(path)}:{line}"
                self.assertTrue(actions, f"{where}: Resource * with no literal actions")
                self.assertLessEqual(set(actions), ALLOWED_ON_STAR, f"{where}: scope these actions")
                if NEED_CONDITION & set(actions):
                    self.assertTrue(has_condition, f"{where}: needs a condition")
        self.assertGreater(found, 0)

    def test_judge_model_arns(self):
        f = load_judge_model_arns()
        self.assertEqual(f(arn, "us.amazon.nova-2-lite-v1:0"), [
            "arn:aws:bedrock:us-east-1:111122223333:inference-profile/us.amazon.nova-2-lite-v1:0",
            "arn:aws:bedrock:*::foundation-model/amazon.nova-2-lite-v1:0",
            "arn:aws:bedrock:::foundation-model/amazon.nova-2-lite-v1:0"])
        self.assertEqual(f(arn, "global.anthropic.claude-sonnet-4-6")[1],
                         "arn:aws:bedrock:*::foundation-model/anthropic.claude-sonnet-4-6")
        self.assertEqual(f(arn, "amazon.nova-pro-v1:0"),
                         ["arn:aws:bedrock:us-east-1::foundation-model/amazon.nova-pro-v1:0"])
        own = "arn:aws:bedrock:us-east-1:111122223333:application-inference-profile/abc"
        self.assertEqual(f(arn, own), [own])


if __name__ == "__main__":
    unittest.main()
