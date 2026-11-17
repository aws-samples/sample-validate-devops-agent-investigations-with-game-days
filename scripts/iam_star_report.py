#!/usr/bin/env python3
"""List the IAM actions still allowed on Resource "*" in synthesized CloudFormation templates.

  python scripts/iam_star_report.py cdk/cdk.out/GameDayRunner.template.json cdk/cdk.out/GameDayWorkload.template.json

Checks them against the allow-list in tests/test_iam_scope.py, from the synthesized output rather than the
source. Permissions CDK adds itself (X-Ray tracing and sampling, ECR image pulls, and its bucket-deployment and auto-delete
helpers) are summarized on one line instead. Prints OK, or the actions to scope, and exits 1 if there are any.
"""
import ast
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Added by CDK itself, and without a resource type: X-Ray tracing for the Lambda functions and the state machine
# (Step Functions tracing also reads the sampling rules), and pulling images from ECR.
CDK_ADDED = {"xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets",
             "ecr:GetAuthorizationToken"}
CDK_HELPERS = ("CustomCDKBucketDeployment", "CustomS3AutoDelete", "AWS679f53fa", "LogRetention")


def allowed():
    with open(os.path.join(ROOT, "tests", "test_iam_scope.py")) as f:
        tree = ast.parse(f.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "ALLOWED_ON_STAR" for t in node.targets):
            return ast.literal_eval(node.value)
    raise SystemExit("ALLOWED_ON_STAR not found in tests/test_iam_scope.py")


def star_actions(path):
    with open(path) as f:
        resources = json.load(f).get("Resources", {})
    for rid, res in resources.items():
        if res.get("Type") not in ("AWS::IAM::Policy", "AWS::IAM::Role", "AWS::IAM::ManagedPolicy"):
            continue
        props = res.get("Properties", {})
        docs = [props.get("PolicyDocument")] + [p.get("PolicyDocument") for p in props.get("Policies", [])]
        for doc in filter(None, docs):
            for st in doc.get("Statement", []):
                if st.get("Effect") != "Allow":
                    continue
                res_ = st.get("Resource")
                if res_ == "*" or (isinstance(res_, list) and "*" in res_):
                    acts = st.get("Action")
                    for a in ([acts] if isinstance(acts, str) else acts or []):
                        yield rid, a


def main(paths):
    ok_set, problems, cdk_added = allowed(), [], {}
    for path in paths:
        for rid, action in star_actions(path):
            if action in ok_set:
                continue
            if action in CDK_ADDED or rid.startswith(CDK_HELPERS):
                cdk_added[action] = cdk_added.get(action, 0) + 1
                continue
            problems.append(f"{os.path.basename(path)} {rid}: {action}")
    if cdk_added:
        print("Added by CDK (no resource type, or a CDK helper):",
              ", ".join(f"{a} x{n}" for a, n in sorted(cdk_added.items())))
    if problems:
        print("Scope these:")
        print("\n".join("  " + p for p in problems))
        return 1
    print("OK: every other action on Resource * is on the allow-list")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
