"""Sample workload: orders-api (ECS on Fargate, internal ALB) + Aurora PostgreSQL + reporting-worker
+ load generator, set up for the AWS FIS aws:ecs:task actions, plus the scenario alarms."""
from pathlib import Path

from aws_cdk import Aspects, CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudwatch as cw
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecr_assets as ecr_assets
from aws_cdk import aws_ecs as ecs
from aws_cdk import aws_ecs_patterns as ecs_patterns
from aws_cdk import aws_elasticloadbalancingv2 as elbv2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_rds as rds
from constructs import Construct

from .log_groups import LogGroupsFollowStack

APP_DIR = Path(__file__).resolve().parents[2] / "app"
SIDECAR_SCRIPT = (Path(__file__).resolve().parent / "ssm_sidecar_entrypoint.sh").read_text()
SSM_AGENT_IMAGE = "public.ecr.aws/amazon-ssm-agent/amazon-ssm-agent:latest"
# Tasks run on X86_64. Build images for amd64 so deploys from Apple silicon Macs work.
AMD64 = ecr_assets.Platform.LINUX_AMD64


class WorkloadStack(Stack):
    def __init__(self, scope: Construct, cid: str, *, alarm_suffix: str,
                 guardrail_alarm_name: str = "gameday-guardrail-error-rate", **kwargs) -> None:
        super().__init__(scope, cid, **kwargs)
        self.alarm_suffix = alarm_suffix
        self.guardrail_alarm_name = guardrail_alarm_name
        # v0.2.4: the container log groups get a retention and are deleted with the stack.
        Aspects.of(self).add(LogGroupsFollowStack())
        # Roll back a deployment whose tasks can't start, instead of retrying for up to 3 hours.
        breaker = ecs.DeploymentCircuitBreaker(enable=True, rollback=True)

        vpc = ec2.Vpc(self, "Vpc", max_azs=2, nat_gateways=1, subnet_configuration=[
            ec2.SubnetConfiguration(name="public", subnet_type=ec2.SubnetType.PUBLIC, cidr_mask=24),
            ec2.SubnetConfiguration(name="app", subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS, cidr_mask=24),
            ec2.SubnetConfiguration(name="db", subnet_type=ec2.SubnetType.PRIVATE_ISOLATED, cidr_mask=24),
        ])
        # S2/S5 add latency only to egress traffic towards these CIDRs (IPv4 only).
        self.db_subnet_cidrs = ",".join(s.ipv4_cidr_block for s in vpc.select_subnets(subnet_group_name="db").subnets)

        self.db = rds.DatabaseCluster(
            self, "OrdersDb", cluster_identifier="orders-db",
            engine=rds.DatabaseClusterEngine.aurora_postgres(version=rds.AuroraPostgresEngineVersion.of("16.8", "16")),
            writer=rds.ClusterInstance.serverless_v2("writer"),
            readers=[rds.ClusterInstance.serverless_v2("reader", scale_with_writer=True)],  # failover target
            serverless_v2_min_capacity=0.5, serverless_v2_max_capacity=4,
            credentials=rds.Credentials.from_generated_secret("gameday"), default_database_name="orders",
            vpc=vpc, vpc_subnets=ec2.SubnetSelection(subnet_group_name="db"),
            storage_encrypted=True, removal_policy=RemovalPolicy.DESTROY, deletion_protection=False,
        )

        cluster = ecs.Cluster(self, "Cluster", vpc=vpc, cluster_name="gameday", container_insights=True)
        self.cluster_name = cluster.cluster_name

        mi_role = iam.Role(self, "FisManagedInstanceRole", assumed_by=iam.ServicePrincipal("ssm.amazonaws.com"),
                           managed_policies=[iam.ManagedPolicy.from_aws_managed_policy_name("AmazonSSMManagedInstanceCore")])
        # As in the FIS documentation for the aws:ecs:task actions. ssm:DeleteActivation has no resource type.
        mi_role.add_to_policy(iam.PolicyStatement(actions=["ssm:DeleteActivation"], resources=["*"]))
        mi_role.add_to_policy(iam.PolicyStatement(actions=["ssm:DeregisterManagedInstance"], resources=[
            f"arn:{self.partition}:ssm:{self.region}:{self.account}:managed-instance/*"]))

        app_subnets = ec2.SubnetSelection(subnet_group_name="app")

        # orders-api
        api_td = self._fault_injectable_task("OrdersApi", mi_role)
        api_td.add_container(
            "app", image=ecs.ContainerImage.from_asset(str(APP_DIR / "orders_api"), platform=AMD64),
            port_mappings=[ecs.PortMapping(container_port=8080)],
            environment={"POOL_SIZE": "10", "DB_NAME": "orders", "SERVICE_NAME": "orders-api"},
            secrets={"DB_HOST": ecs.Secret.from_secrets_manager(self.db.secret, "host"),
                     "DB_USER": ecs.Secret.from_secrets_manager(self.db.secret, "username"),
                     "DB_PASSWORD": ecs.Secret.from_secrets_manager(self.db.secret, "password")},
            logging=ecs.LogDrivers.aws_logs(stream_prefix="orders-api"),
        )
        api = ecs_patterns.ApplicationLoadBalancedFargateService(
            self, "OrdersApi", cluster=cluster, service_name="orders-api", task_definition=api_td,
            desired_count=2, public_load_balancer=False, task_subnets=app_subnets,
            # No 0.0.0.0/0 rule on the listener. Only the load generator calls it (its rule is added below).
            open_listener=False,
            enable_execute_command=False,  # ECS Exec must be off for the aws:ecs:task actions
            circuit_breaker=breaker,
        )
        # Keep the load balancer health check shallow (liveness only). A deep check that queries the database
        # would make ECS replace every task during S2/S3, which are database faults, and break the game day.
        # Database health is watched separately by the DbProbeFailures metric and the baseline alarm below.
        api.target_group.configure_health_check(path="/health")
        self.db.connections.allow_default_port_from(api.service)
        self.orders_api_service_name = api.service.service_name

        # reporting-worker (S5 distractor)
        rw_td = self._fault_injectable_task("ReportingWorker", mi_role, cpu=256, memory=1024)
        rw_td.add_container("app", image=ecs.ContainerImage.from_asset(str(APP_DIR / "reporting_worker"), platform=AMD64),
                            logging=ecs.LogDrivers.aws_logs(stream_prefix="reporting-worker"))
        rw = ecs.FargateService(self, "ReportingWorker", cluster=cluster, service_name="reporting-worker",
                                task_definition=rw_td, desired_count=1, vpc_subnets=app_subnets,
                                enable_execute_command=False, circuit_breaker=breaker)
        self.reporting_worker_service_name = rw.service_name

        # load generator (keeps traffic flowing so symptoms show up in metrics)
        lg_td = ecs.FargateTaskDefinition(self, "LoadGenTask", cpu=256, memory_limit_mib=512,
                                          runtime_platform=ecs.RuntimePlatform(
                                              cpu_architecture=ecs.CpuArchitecture.X86_64,
                                              operating_system_family=ecs.OperatingSystemFamily.LINUX))
        lg_td.add_container("app", image=ecs.ContainerImage.from_asset(str(APP_DIR / "loadgen"), platform=AMD64),
                            environment={"TARGET_URL": f"http://{api.load_balancer.load_balancer_dns_name}/orders",
                                         "CONCURRENCY": "8"},
                            logging=ecs.LogDrivers.aws_logs(stream_prefix="loadgen"))
        lg = ecs.FargateService(self, "LoadGen", cluster=cluster, service_name="loadgen", task_definition=lg_td,
                                desired_count=1, vpc_subnets=app_subnets, circuit_breaker=breaker)
        api.listener.connections.allow_default_port_from(lg)

        # Alarms: one symptom alarm per scenario, so monitor memories don't carry across scenarios.
        # Thresholds are starting points. Tune them on a baseline run.
        one_min = Duration.minutes(1)
        latency = api.load_balancer.metrics.target_response_time(statistic="p95", period=one_min)
        http5xx = api.load_balancer.metrics.http_code_target(elbv2.HttpCodeTarget.TARGET_5XX_COUNT,
                                                             statistic="Sum", period=one_min)
        db_errors = cw.Metric(namespace="GameDay/OrdersApi", metric_name="DbConnectionErrors",
                              dimensions_map={"Service": "orders-api"}, statistic="Sum", period=one_min)
        rw_cpu = rw.metric_cpu_utilization(period=one_min)
        db_probe = cw.Metric(namespace="GameDay/OrdersApi", metric_name="DbProbeFailures",
                             dimensions_map={"Service": "orders-api"}, statistic="Sum", period=one_min)

        def alarm(cid, base, metric, threshold, periods=3, datapoints=2):
            return cw.Alarm(self, cid, alarm_name=f"{base}-{alarm_suffix}", metric=metric, threshold=threshold,
                            evaluation_periods=periods, datapoints_to_alarm=datapoints,
                            treat_missing_data=cw.TreatMissingData.NOT_BREACHING)

        self.alarms = {
            "gameday-s01-orders-api-latency": alarm("S01Latency", "gameday-s01-orders-api-latency", latency, 0.15),
            "gameday-s02-orders-api-latency": alarm("S02Latency", "gameday-s02-orders-api-latency", latency, 0.5),
            # S3: a failover is short, so fire on a single data point.
            "gameday-s03-orders-db-connection-errors": alarm("S03DbErrors", "gameday-s03-orders-db-connection-errors",
                                                             db_errors, 1, periods=1, datapoints=1),
            "gameday-s04-orders-api-5xx": alarm("S04Http5xx", "gameday-s04-orders-api-5xx", http5xx, 10),
            "gameday-s05-orders-api-latency": alarm("S05Latency", "gameday-s05-orders-api-latency", latency, 0.5),
            "gameday-s05-reporting-worker-cpu": alarm("S05WorkerCpu", "gameday-s05-reporting-worker-cpu", rw_cpu, 80),
        }
        # Guardrail = FIS stop condition. Keep it well above the symptom thresholds.
        # v0.2: its name no longer includes alarmSuffix, and the runner stack builds its ARN from the name
        # instead of importing it. In v0.1 the ARN was a cross-stack export, so changing alarmSuffix tried to
        # replace an exported alarm and the deploy rolled back.
        self.guardrail_alarm = cw.Alarm(self, "Guardrail", alarm_name=guardrail_alarm_name, metric=http5xx,
                                        threshold=500, evaluation_periods=2, datapoints_to_alarm=2,
                                        treat_missing_data=cw.TreatMissingData.NOT_BREACHING)
        # Upgrading from v0.1: keep the old export for one deploy so CloudFormation can drop the import first.
        # Safe to leave in place; nothing imports it from v0.2 onwards.
        self.export_value(self.guardrail_alarm.alarm_arn)
        # Baseline health: the app's background database probe. Its name doesn't start with "gameday-s",
        # so it never starts an investigation. It should be OK whenever no fault is running.
        cw.Alarm(self, "BaselineDbProbe", alarm_name="gameday-baseline-db-probe", metric=db_probe, threshold=3,
                 evaluation_periods=3, datapoints_to_alarm=2, treat_missing_data=cw.TreatMissingData.NOT_BREACHING)
        self.db_cluster_arn = self.db.cluster_arn
        self.orders_api_task_family = api_td.family
        self.task_role_arns = [api_td.task_role.role_arn, rw_td.task_role.role_arn]
        self.execution_role_arns = [api_td.obtain_execution_role().role_arn]

        CfnOutput(self, "OrdersApiUrl", value=f"http://{api.load_balancer.load_balancer_dns_name}")
        CfnOutput(self, "DbSubnetCidrs", value=self.db_subnet_cidrs)

    def _fault_injectable_task(self, name, mi_role, cpu=512, memory=1024):
        """Task definition set up for the aws:ecs:task-* FIS actions."""
        td = ecs.FargateTaskDefinition(
            self, f"{name}Task", cpu=cpu, memory_limit_mib=memory,
            pid_mode=ecs.PidMode.TASK,       # required for the network actions
            enable_fault_injection=True,     # enables the ECS fault injection endpoints
            runtime_platform=ecs.RuntimePlatform(cpu_architecture=ecs.CpuArchitecture.X86_64,
                                                 operating_system_family=ecs.OperatingSystemFamily.LINUX),
        )
        # As in the FIS documentation for the aws:ecs:task actions: neither action takes a resource ARN here.
        td.add_to_task_role_policy(iam.PolicyStatement(actions=["ssm:CreateActivation", "ssm:AddTagsToResource"],
                                                       resources=["*"]))
        td.add_to_task_role_policy(iam.PolicyStatement(actions=["iam:PassRole"], resources=[mi_role.role_arn]))
        td.add_container("amazon-ssm-agent", image=ecs.ContainerImage.from_registry(SSM_AGENT_IMAGE),
                         essential=False, entry_point=["/bin/bash", "-c"], command=[SIDECAR_SCRIPT],
                         environment={"MANAGED_INSTANCE_ROLE_NAME": mi_role.role_name},
                         logging=ecs.LogDrivers.aws_logs(stream_prefix=f"{name.lower()}-ssm"))
        return td
