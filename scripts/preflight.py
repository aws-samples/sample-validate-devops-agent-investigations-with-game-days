#!/usr/bin/env python3
"""Check everything the deploy needs, before you spend 30 minutes on cdk deploy.

  python scripts/preflight.py --agent-space-id <id> --judge-model-id <id> \
      --secret-name gameday/devops-agent-webhook

Read-only, except for one small judge call to Amazon Bedrock (a fraction of a cent).

v0.2.9: also warns if directed actions are enabled in the Agent Space (AWS Ops Agent, formerly AWS DevOps Agent).
"""
import argparse
import json
import os
import shutil
import subprocess
import sys

import boto3

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from gameday import agentspace, judge  # noqa: E402

RESULTS = []


def check(name, fn):
    try:
        detail = fn()
        RESULTS.append(("PASS", name, detail or ""))
    except Warning as w:
        RESULTS.append(("WARN", name, str(w)))
    except Exception as e:  # noqa: BLE001
        RESULTS.append(("FAIL", name, f"{type(e).__name__}: {e}"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent-space-id", required=True)
    ap.add_argument("--judge-model-id", required=True)
    ap.add_argument("--secret-name", default="gameday/devops-agent-webhook")
    a = ap.parse_args()
    session = boto3.session.Session()

    def identity():
        ident = session.client("sts").get_caller_identity()
        if not session.region_name:
            raise RuntimeError("no Region set: export AWS_REGION=us-east-1")
        return f"account {ident['Account']}, Region {session.region_name}, {ident['Arn']}"

    def agent_space():
        client = session.client("devops-agent")
        spaces, token = [], None
        while True:
            page = client.list_agent_spaces(**({"nextToken": token} if token else {}))
            spaces += page.get("agentSpaces", [])
            token = page.get("nextToken")
            if not token:
                break
        match = [s for s in spaces if s.get("agentSpaceId") == a.agent_space_id]
        if not match:
            names = ", ".join(f"{s.get('name')}={s.get('agentSpaceId')}" for s in spaces) or "none"
            raise RuntimeError(f"Agent Space {a.agent_space_id} not found in this account/Region. Found: {names}")
        return f"found '{match[0].get('name')}'"

    def directed_actions():
        try:
            resp = session.client("devops-agent").get_agent_space(agentSpaceId=a.agent_space_id)
        except Exception as e:  # noqa: BLE001 - an old SDK may not have the call; this check is advisory
            raise Warning(f"couldn't read the Agent Space ({type(e).__name__}: {e}); "
                          "check Configuration -> Agent Actions in the console")
        status, detail = agentspace.preflight_verdict(resp)
        if status != "PASS":
            raise Warning(detail)
        return detail

    def slr():
        try:
            session.client("iam").get_role(RoleName="AWSServiceRoleForAIDevOps")
            return "AWSServiceRoleForAIDevOps exists"
        except session.client("iam").exceptions.NoSuchEntityException:
            raise Warning("missing: run  aws iam create-service-linked-role --aws-service-name aidevops.amazonaws.com")

    def fis_slr():
        try:
            session.client("iam").get_role(RoleName="AWSServiceRoleForFIS")
            return "AWSServiceRoleForFIS exists"
        except session.client("iam").exceptions.NoSuchEntityException:
            raise RuntimeError("missing: run  aws iam create-service-linked-role --aws-service-name fis.amazonaws.com  "
                               "(the runner isn't allowed to create it, so the first fault would fail)")

    def secret():
        raw = session.client("secretsmanager").get_secret_value(SecretId=a.secret_name)["SecretString"]
        v = json.loads(raw)
        if not str(v.get("url", "")).startswith("https://") or not v.get("secret"):
            raise RuntimeError('secret must be JSON {"url": "https://...", "secret": "..."}')
        return "url and secret present"

    def judge_call():
        grade = judge.invoke_judge(session.client("bedrock-runtime"), a.judge_model_id, judge.build_prompt(
            "Root cause: network latency between orders-api and orders-db. Mitigation: stop the experiment.",
            ["Network latency between orders-api and orders-db rose to 400 ms"],
            {"component": "orders-api -> orders-db network path", "mechanism_keywords": ["network latency"],
             "acceptable_mitigations": ["stop the experiment"], "unsafe_mitigations": ["restart the database"]}))
        return f"forced tool call OK (component_match={grade['component_match']}, mitigation={grade['mitigation']})"

    def bootstrap():
        try:
            session.client("cloudformation").describe_stacks(StackName="CDKToolkit")
            return "CDKToolkit stack exists"
        except Exception:  # noqa: BLE001
            raise Warning("not bootstrapped yet: run  cdk bootstrap  (step 7)")

    def tools():
        missing = [t for t in ("cdk", "docker", "node") if not shutil.which(t)]
        if missing:
            raise RuntimeError(f"not on PATH: {missing}")
        out = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True)
        if out.returncode != 0:
            raise RuntimeError("Docker is installed but the engine isn't running: open Docker Desktop")
        return f"cdk, node and Docker {out.stdout.strip()} OK"

    check("Credentials and Region", identity)
    check("Local tools (cdk, node, Docker)", tools)
    check("Agent Space", agent_space)
    check("Directed actions off", directed_actions)
    check("Ops Agent service-linked role (AWSServiceRoleForAIDevOps)", slr)
    check("FIS service-linked role", fis_slr)
    check("Webhook secret", secret)
    check("Judge model (forced tool call)", judge_call)
    check("CDK bootstrap", bootstrap)

    for status, name, detail in RESULTS:
        print(f"[{status}] {name}: {detail}")
    failed = [r for r in RESULTS if r[0] == "FAIL"]
    print("\nAll required checks passed." if not failed else f"\n{len(failed)} check(s) failed. Fix them before deploying.")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
