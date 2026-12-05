"""Game-day runner: Step Functions + Lambda + EventBridge + DynamoDB + S3 + FIS templates + dashboard."""
import json
from pathlib import Path

import yaml
from aws_cdk import Aspects, BundlingOptions, CfnOutput, CfnResource, Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudwatch as cw
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_deployment as s3deploy
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_stepfunctions as sfn
from constructs import Construct

from .fis_cfn import fill, to_cfn
from .log_groups import RETENTION, LogGroupsFollowStack, function_log_group

ROOT = Path(__file__).resolve().parents[2]
FINAL_EVENTS = ["Investigation Completed", "Investigation Failed", "Investigation Timed Out",
                "Investigation Cancelled", "Investigation Linked", "Investigation Skipped"]
HANDLERS = {  # construct id -> handler module, timeout seconds
    "PlanRound": ("plan_round", 60), "PrepareRun": ("prepare_run", 120), "DeployBadConfig": ("deploy_bad_config", 60),
    "Listener": ("listener", 30), "CollectEvents": ("collect_events", 30), "CheckValidity": ("check_validity", 60),
    "Score": ("score_investigation", 300), "CheckRecovery": ("check_recovery", 30), "FinishRun": ("finish_run", 60),
    "SummarizeRound": ("summarize_round", 180), "CleanupRun": ("cleanup_run", 120),
    "PlanReplacements": ("plan_replacements", 60),
}
STATE_MACHINE_NAME = "devops-agent-gameday"


# Cross-Region inference profile IDs start with a geography, for example us.amazon.nova-2-lite-v1:0.
PROFILE_PREFIXES = ("us.", "eu.", "apac.", "jp.", "au.", "ca.", "us-gov.", "global.")


def judge_model_arns(arn, model_id):
    """ARNs that bedrock:InvokeModel needs for the judge: the inference profile and the foundation model behind it
    in every Region the profile can route to, or the foundation model alone."""
    if model_id.startswith("arn:"):
        return [model_id]
    for prefix in PROFILE_PREFIXES:
        if model_id.startswith(prefix):
            base = model_id[len(prefix):]
            return [arn("bedrock", f"inference-profile/{model_id}"),
                    arn("bedrock", f"foundation-model/{base}", region="*", account=""),
                    arn("bedrock", f"foundation-model/{base}", region="", account="")]
    return [arn("bedrock", f"foundation-model/{model_id}", account="")]


class GameDayStack(Stack):
    def __init__(self, scope: Construct, cid: str, *, workload, agent_space_id: str, judge_model_id: str,
                 price_per_agent_second: str, webhook_secret_name: str, agent_space_role_name=None,
                 **kwargs) -> None:
        super().__init__(scope, cid, **kwargs)
        # v0.2.4: every log group the stack defines gets a retention and is deleted with the stack.
        Aspects.of(self).add(LogGroupsFollowStack())
        bucket_props = dict(encryption=s3.BucketEncryption.S3_MANAGED, enforce_ssl=True,
                            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
                            removal_policy=RemovalPolicy.DESTROY, auto_delete_objects=True)
        archive = s3.Bucket(self, "JournalArchive", **bucket_props)
        scenario_bucket = s3.Bucket(self, "Scenarios", **bucket_props)
        table = dynamodb.Table(self, "Runs", partition_key=dynamodb.Attribute(name="pk", type=dynamodb.AttributeType.STRING),
                               sort_key=dynamodb.Attribute(name="sk", type=dynamodb.AttributeType.STRING),
                               billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST, removal_policy=RemovalPolicy.DESTROY)

        # ---- FIS role and experiment templates
        fis_role = iam.Role(self, "FisExperimentRole", assumed_by=iam.ServicePrincipal("fis.amazonaws.com"))
        arn = lambda service, resource, region=self.region, account=self.account: (  # noqa: E731
            f"arn:{self.partition}:{service}:{region}:{account}:{resource}")
        # Resource "*" only where the action has no resource type, or FIS resolves targets with a list or describe call.
        fis_role.add_to_policy(iam.PolicyStatement(resources=["*"], actions=[
            "ecs:DescribeTasks", "ecs:ListTasks", "ecs:DescribeServices", "ecs:DescribeContainerInstances",
            "ec2:DescribeInstances", "ec2:DescribeSubnets", "ssm:ListCommands", "ssm:CancelCommand",
            "ssm:DescribeInstanceInformation", "tag:GetResources", "rds:DescribeDBClusters"]))
        # aws:ecs:task-* actions run the AWSFIS-Run-* documents on the tasks' SSM managed instances.
        fis_role.add_to_policy(iam.PolicyStatement(actions=["ssm:SendCommand"], resources=[
            arn("ssm", "document/AWSFIS-Run-*", account=""), arn("ssm", "managed-instance/*")]))
        fis_role.add_to_policy(iam.PolicyStatement(actions=["rds:FailoverDBCluster"], resources=[workload.db_cluster_arn]))
        fis_role.add_to_policy(iam.PolicyStatement(actions=["cloudwatch:DescribeAlarms"],
                                                   resources=[arn("cloudwatch", "alarm:gameday-*")]))
        subs = {"ClusterName": workload.cluster_name, "OrdersApiService": workload.orders_api_service_name,
                "ReportingWorkerService": workload.reporting_worker_service_name,
                "DbSubnetCidrs": workload.db_subnet_cidrs, "DbClusterArn": workload.db_cluster_arn,
                # Built from the name, not imported: see the guardrail comment in workload_stack.py.
                "GuardrailAlarmArn": f"arn:{self.partition}:cloudwatch:{self.region}:{self.account}:alarm:"
                                     f"{workload.guardrail_alarm_name}",
                "FisRoleArn": fis_role.role_arn}
        templates = {}
        for path in sorted((ROOT / "fis_templates").glob("*.json")):
            api = json.loads(fill(path.read_text(), subs))
            templates[path.stem] = CfnResource(self, f"Fis-{path.stem}", type="AWS::FIS::ExperimentTemplate",
                                               properties=to_cfn(api))

        # ---- Scenarios: YAML -> JSON with deploy-time alarm names and template IDs
        sources = []
        for path in sorted((ROOT / "scenarios").glob("*.yaml")):
            s = yaml.safe_load(path.read_text())
            for key in ("symptom_alarm", "distractor_alarm"):
                if key in s:
                    if s[key] not in workload.alarms:
                        raise ValueError(f"{path.name}: no alarm defined for {s[key]}")
                    s[key] = f"{s[key]}-{workload.alarm_suffix}"
            if s["fault"]["type"] == "fis":
                s["fault"]["experiment_template_id"] = templates[s["id"]].ref
            sources.append(s3deploy.Source.json_data(f"scenarios/{s['id']}.json", s))
        s3deploy.BucketDeployment(self, "DeployScenarios", destination_bucket=scenario_bucket, sources=sources,
                                  log_group=logs.LogGroup(self, "DeployScenariosLogs", retention=RETENTION,
                                                          removal_policy=RemovalPolicy.DESTROY))

        # ---- Lambda functions (one bundled asset; recent boto3 for the devops-agent client)
        code = lambda_.Code.from_asset(str(ROOT / "src"), bundling=BundlingOptions(
            image=lambda_.Runtime.PYTHON_3_12.bundling_image, platform="linux/amd64",  # Lambda runs x86_64
            command=["bash", "-c", "pip install -r requirements.txt -t /asset-output && cp -au gameday /asset-output/"]))
        env = {"TABLE_NAME": table.table_name, "AGENT_SPACE_ID": agent_space_id, "JUDGE_MODEL_ID": judge_model_id,
               "SCENARIO_BUCKET": scenario_bucket.bucket_name, "ARCHIVE_BUCKET": archive.bucket_name,
               "PRICE_PER_AGENT_SECOND": price_per_agent_second, "CLUSTER_NAME": workload.cluster_name,
               "ORDERS_API_SERVICE": workload.orders_api_service_name, "PASS_K": "3",
               # v0.2.1: archived journals have the account ID replaced with 111122223333 (gameday.masking)
               "ACCOUNT_ID": self.account, "MASK_ACCOUNT_IDS": "true"}
        fns = {}
        for cid_, (module, timeout) in HANDLERS.items():
            fns[cid_] = lambda_.Function(self, f"{cid_}Fn", runtime=lambda_.Runtime.PYTHON_3_12, code=code,
                                         handler=f"gameday.handlers.{module}.handler", environment=env,
                                         timeout=Duration.seconds(timeout), memory_size=256,
                                         tracing=lambda_.Tracing.ACTIVE)
            function_log_group(self, f"{cid_}FnLogs", fns[cid_])
            table.grant_read_write_data(fns[cid_])
        for name in ("PrepareRun", "Score"):
            scenario_bucket.grant_read(fns[name])
        archive.grant_write(fns["Score"])

        # AWS Ops Agent (formerly DevOps Agent) read actions (IAM prefix aidevops, unchanged by the rename). All five take the Agent Space as their resource.
        agent_read = iam.PolicyStatement(resources=[arn("aidevops", f"agentspace/{agent_space_id}")], actions=[
            "aidevops:ListJournalRecords", "aidevops:GetBacklogTask", "aidevops:ListBacklogTasks",
            "aidevops:ListAssets", "aidevops:GetAssetContent"])
        for name in ("PlanRound", "PrepareRun", "Score"):
            fns[name].add_to_role_policy(agent_read)
        # v0.2.9: the round's manifest records whether directed actions are on and how many accounts have an
        # elevated role registered. Both actions take the Agent Space as their resource.
        fns["PlanRound"].add_to_role_policy(iam.PolicyStatement(
            resources=[arn("aidevops", f"agentspace/{agent_space_id}")],
            actions=["aidevops:GetAgentSpace", "aidevops:ListAssociations"]))
        # The judge: an inference profile and the foundation models behind it, or a single foundation model.
        fns["Score"].add_to_role_policy(iam.PolicyStatement(actions=["bedrock:InvokeModel"],
                                                            resources=judge_model_arns(arn, judge_model_id)))
        # GetMetricData has no resource type. PutMetricData is limited to the GameDay namespace.
        fns["Score"].add_to_role_policy(iam.PolicyStatement(actions=["cloudwatch:GetMetricData"], resources=["*"]))
        fns["Score"].add_to_role_policy(iam.PolicyStatement(
            actions=["cloudwatch:PutMetricData"], resources=["*"],
            conditions={"StringEquals": {"cloudwatch:namespace": "GameDay"}}))
        game_day_alarms = arn("cloudwatch", "alarm:gameday-*")
        experiments = arn("fis", "experiment/*")
        orders_api = arn("ecs", f"service/{workload.cluster_name}/{workload.orders_api_service_name}")
        fns["CheckValidity"].add_to_role_policy(iam.PolicyStatement(actions=["fis:GetExperiment"], resources=[experiments]))
        fns["CheckValidity"].add_to_role_policy(iam.PolicyStatement(actions=["cloudwatch:DescribeAlarmHistory"],
                                                                    resources=[game_day_alarms]))
        fns["CheckRecovery"].add_to_role_policy(iam.PolicyStatement(actions=["cloudwatch:DescribeAlarms"],
                                                                    resources=[game_day_alarms]))
        fns["DeployBadConfig"].add_to_role_policy(iam.PolicyStatement(
            actions=["ecs:DescribeServices", "ecs:UpdateService"], resources=[orders_api]))
        fns["DeployBadConfig"].add_to_role_policy(iam.PolicyStatement(
            actions=["ecs:RegisterTaskDefinition"],
            resources=[arn("ecs", f"task-definition/{workload.orders_api_task_family}:*")]))
        # DescribeTaskDefinition has no resource type.
        fns["DeployBadConfig"].add_to_role_policy(iam.PolicyStatement(actions=["ecs:DescribeTaskDefinition"],
                                                                      resources=["*"]))
        fns["DeployBadConfig"].add_to_role_policy(iam.PolicyStatement(
            actions=["iam:PassRole"], resources=workload.task_role_arns + workload.execution_role_arns))

        # Cleanup (CleanupRun, and PrepareRun when it releases a stale lock): stop the run's experiments,
        # revert S4, release the lock.
        executions_arn = f"arn:{self.partition}:states:{self.region}:{self.account}:execution:{STATE_MACHINE_NAME}:*"
        for name in ("CleanupRun", "PrepareRun"):
            # ListExperiments has no resource type.
            fns[name].add_to_role_policy(iam.PolicyStatement(actions=["fis:ListExperiments"], resources=["*"]))
            fns[name].add_to_role_policy(iam.PolicyStatement(actions=["fis:StopExperiment"], resources=[experiments]))
            fns[name].add_to_role_policy(iam.PolicyStatement(actions=["ecs:DescribeServices", "ecs:UpdateService"],
                                                             resources=[orders_api]))
            fns[name].add_to_role_policy(iam.PolicyStatement(
                actions=["iam:PassRole"], resources=workload.task_role_arns + workload.execution_role_arns))
        # PrepareRun: is the lock's execution still running? Are the FIS targets registered with SSM?
        fns["PrepareRun"].add_to_role_policy(iam.PolicyStatement(actions=["states:DescribeExecution"],
                                                                 resources=[executions_arn]))
        # ListTasks is limited to the game-day cluster; DescribeInstanceInformation has no resource type.
        fns["PrepareRun"].add_to_role_policy(iam.PolicyStatement(
            actions=["ecs:ListTasks"], resources=["*"],
            conditions={"ArnEquals": {"ecs:cluster": arn("ecs", f"cluster/{workload.cluster_name}")}}))
        fns["PrepareRun"].add_to_role_policy(iam.PolicyStatement(actions=["ssm:DescribeInstanceInformation"],
                                                                 resources=["*"]))
        # Cost is measured after the recovery wait (FinishRun) and re-measured at the end (SummarizeRound).
        for name in ("FinishRun", "SummarizeRound"):  # GetMetricData has no resource type
            fns[name].add_to_role_policy(iam.PolicyStatement(actions=["cloudwatch:GetMetricData"], resources=["*"]))

        # ---- Symptom alarm -> HMAC webhook -> AWS Ops Agent investigation.
        # Classic CloudWatch alarms don't start investigations by themselves. (CloudWatch Omni alerts and
        # Observations can, but the runner wouldn't know which run they belong to.) Create a generic webhook in the
        # Agent Space (Capabilities > Webhooks) and store {"url": ..., "secret": ...} in Secrets Manager.
        webhook_secret = secretsmanager.Secret.from_secret_name_v2(self, "WebhookSecret", webhook_secret_name)
        trigger = lambda_.Function(self, "AlarmTriggerFn", runtime=lambda_.Runtime.PYTHON_3_12, code=code,
                                   handler="gameday.handlers.alarm_trigger.handler",
                                   environment={**env, "WEBHOOK_SECRET_NAME": webhook_secret_name,
                                                "ALARM_PRIORITY": "HIGH", "ALLOW_WITHOUT_RUN": "false"},
                                   timeout=Duration.seconds(30), memory_size=256, tracing=lambda_.Tracing.ACTIVE)
        function_log_group(self, "AlarmTriggerFnLogs", trigger)
        webhook_secret.grant_read(trigger)
        table.grant_read_data(trigger)
        events.Rule(self, "SymptomAlarmToInvestigation", event_pattern=events.EventPattern(
            source=["aws.cloudwatch"], detail_type=["CloudWatch Alarm State Change"],
            detail={"alarmName": events.Match.prefix("gameday-s"), "state": {"value": ["ALARM"]}}),
            targets=[targets.LambdaFunction(trigger, retry_attempts=2)])

        # ---- State machine (Standard: required for .waitForTaskToken)
        state_fns = {k: v for k, v in fns.items() if k != "Listener"}
        machine = sfn.StateMachine(
            self, "Runner", state_machine_name=STATE_MACHINE_NAME, state_machine_type=sfn.StateMachineType.STANDARD,
            definition_body=sfn.DefinitionBody.from_file(str(ROOT / "statemachine" / "runner.asl.json")),
            definition_substitutions={**{f"{k}Fn": v.function_arn for k, v in state_fns.items()},
                                      "TableName": table.table_name},
            timeout=Duration.hours(24), tracing_enabled=True)
        for f in state_fns.values():
            f.grant_invoke(machine)
        table.grant_read_write_data(machine)
        machine.add_to_role_policy(iam.PolicyStatement(actions=["fis:StartExperiment", "fis:TagResource"], resources=[
            f"arn:{self.partition}:fis:{self.region}:{self.account}:experiment-template/*",
            f"arn:{self.partition}:fis:{self.region}:{self.account}:experiment/*"]))
        machine.grant_task_response(fns["Listener"])

        # ---- If an execution is stopped by hand, fails or times out, clean up the run that holds the lock.
        events.Rule(self, "ExecutionEnded", event_pattern=events.EventPattern(
            source=["aws.states"], detail_type=["Step Functions Execution Status Change"],
            detail={"stateMachineArn": [machine.state_machine_arn], "status": ["ABORTED", "FAILED", "TIMED_OUT"]}),
            targets=[targets.LambdaFunction(fns["CleanupRun"], retry_attempts=4)])

        # ---- AWS Ops Agent lifecycle events (source aws.aidevops) -> listener
        events.Rule(self, "InvestigationOutcomes", event_pattern=events.EventPattern(
            source=["aws.aidevops"], detail_type=FINAL_EVENTS,
            detail={"metadata": {"agent_space_id": [agent_space_id]}}),
            targets=[targets.LambdaFunction(fns["Listener"], retry_attempts=4)])

        # ---- Optional: hide FIS experiments from the game-day Agent Space role
        if agent_space_role_name:
            iam.Policy(self, "DenyFisReads", roles=[iam.Role.from_role_name(self, "AgentSpaceRole", agent_space_role_name)],
                       document=iam.PolicyDocument.from_json(json.loads((ROOT / "policies" / "deny_fis_reads.json").read_text())))

        # ---- Dashboard: AVG for scores, SUM for time
        dash = cw.Dashboard(self, "Dashboard", dashboard_name="devops-agent-gameday")
        hour = Duration.hours(1)
        dash.add_widgets(
            cw.GraphWidget(title="Run score by scenario", width=12, left=[cw.MathExpression(
                expression="SEARCH('{GameDay,Round,Scenario} MetricName=\"RunScore\"', 'Average', 3600)",
                using_metrics={}, period=hour)]),
            cw.GraphWidget(title="Mean run score (all scenarios)", width=12, left=[cw.MathExpression(
                expression="AVG(SEARCH('{GameDay,Round,Scenario} MetricName=\"RunScore\"', 'Average', 3600))",
                using_metrics={}, label="Mean run score", period=hour)]),
            cw.GraphWidget(title="Seconds to first correct finding", width=12, left=[cw.MathExpression(
                expression="SEARCH('{GameDay,Round,Scenario} MetricName=\"SecondsToFirstCorrectFinding\"', 'Average', 3600)",
                using_metrics={}, period=hour)]),
            cw.GraphWidget(title="Agent time consumed (seconds)", width=12, left=[
                cw.Metric(namespace="AWS/AIDevOps", metric_name="ConsumedInvestigationTime",
                          dimensions_map={"AgentSpaceUUID": agent_space_id}, statistic="Sum", period=hour),
                cw.Metric(namespace="AWS/AIDevOps", metric_name="ConsumedEvaluationTime",
                          dimensions_map={"AgentSpaceUUID": agent_space_id}, statistic="Sum", period=hour,
                          label="ConsumedEvaluationTime (should be 0: evaluations paused)")]),
        )

        CfnOutput(self, "StateMachineArn", value=machine.state_machine_arn)
        CfnOutput(self, "RunsTable", value=table.table_name)
        CfnOutput(self, "JournalArchiveBucket", value=archive.bucket_name)
        CfnOutput(self, "AlarmTriggerFunction", value=trigger.function_name)
