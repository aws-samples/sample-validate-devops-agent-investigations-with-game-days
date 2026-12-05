#!/usr/bin/env python3
"""CDK app: sample workload + game-day runner for AWS Ops Agent (formerly AWS DevOps Agent).

Context values (cdk deploy -c key=value):
  agentSpaceId          required. The ID of your dedicated game-day Agent Space
  judgeModelId          required. Bedrock model or inference profile ID used as the judge
  webhookSecretName     required. Secrets Manager secret holding {"url": ..., "secret": ...} for the
                        Agent Space's generic (HMAC) webhook
  alarmSuffix           optional, default "r1". Part of the scenario alarm names. Changing it no longer breaks the
                        deploy (v0.2), but it does NOT reset the agent's memory: Monitors names memories after
                        the monitor (for example orders-api-latency), not the full alarm name
  guardrailAlarmName    optional, default "gameday-guardrail-error-rate". If you deployed v0.1, set it to
                        gameday-guardrail-error-rate-r1 so the existing guardrail alarm isn't replaced
  pricePerAgentSecond   optional, default "0.0083". Check the pricing page; used for reporting only
  agentSpaceRoleName    optional. If set, attaches policies/deny_fis_reads.json to that role
  nag                   optional. true runs the cdk-nag AWS Solutions checks at synth (see stacks/nag.py); needs
                        pip install -r cdk/requirements-nag.txt
"""
import os

import aws_cdk as cdk

from stacks import nag
from stacks.gameday_stack import GameDayStack
from stacks.workload_stack import WorkloadStack

app = cdk.App()
ctx = app.node.try_get_context


def required(key):
    value = ctx(key)
    if not value:
        raise SystemExit(f"Missing context value: -c {key}=<value>")
    return value


env = cdk.Environment(account=os.environ.get("CDK_DEFAULT_ACCOUNT"), region=os.environ.get("CDK_DEFAULT_REGION"))
workload = WorkloadStack(app, "GameDayWorkload", env=env, alarm_suffix=ctx("alarmSuffix") or "r1",
                         guardrail_alarm_name=ctx("guardrailAlarmName") or "gameday-guardrail-error-rate")
GameDayStack(
    app, "GameDayRunner", env=env, workload=workload,
    agent_space_id=required("agentSpaceId"),
    judge_model_id=required("judgeModelId"),
    webhook_secret_name=required("webhookSecretName"),
    price_per_agent_second=str(ctx("pricePerAgentSecond") or "0.0083"),
    agent_space_role_name=ctx("agentSpaceRoleName"),
)
cdk.Tags.of(app).add("project", "devops-agent-gameday")
if nag.requested(ctx("nag")):
    nag.enable(app)
app.synth()
