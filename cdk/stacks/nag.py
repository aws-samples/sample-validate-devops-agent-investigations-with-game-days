"""Optional cdk-nag check (AWS Solutions rule pack), off by default.

  pip install -r cdk/requirements-nag.txt
  (cd cdk && cdk synth "${CTX[@]}" -c nag=true -c @aws-cdk/core:validationReportJson=true)

With -c nag=true the app registers cdk-nag's AwsSolutionsChecks as a CDK validation plugin, so every template is
checked right after synthesis. Synthesis fails if there are unacknowledged errors, and the report is written to
cdk/cdk.out/policy-validation-report.json. Without -c nag=true nothing here runs and cdk-nag needn't be installed.

Findings we've reviewed and accepted for a non-production sample are acknowledged below, each with its reason. The
same reasons are in the threat model written for the security review.

- RULES: plain rule IDs, acknowledged on a construct (and everything under it) by path.
- IAM5 (wildcards) has one finding per wildcard, and its ID contains the wildcard resource as it appears in the
  template, including the account ID and Region. Those IDs aren't written here: enable() reads each IAM policy the
  app defines, builds the finding IDs the same way cdk-nag does, and acknowledges only the ones that match a reviewed
  pattern in IAM5_REVIEWED. A new wildcard that matches no pattern is still reported.
"""
import re

TRUE = {"1", "true", "yes", "on"}

R_SAMPLE = "Non-production sample, deployed for a game day and then destroyed (README, first notice)."

# (construct path, rule ID, reason). A path segment ending in "*" matches a child whose ID starts with the rest.
RULES = [
    ("GameDayWorkload/Vpc", "AwsSolutions-VPC7",
     f"{R_SAMPLE} The VPC carries only synthetic traffic between the sample's own services; flow logs would add cost "
     "without protecting any data. Add them if your organization requires them."),
    ("GameDayWorkload/OrdersApi", "AwsSolutions-ELB2",
     f"{R_SAMPLE} The load balancer is internal and reachable only from the load generator; access logs would record "
     "synthetic requests only."),
    ("GameDayRunner/JournalArchive", "AwsSolutions-S1",
     f"{R_SAMPLE} The bucket blocks public access, enforces TLS and is encrypted; it holds archived journals with the "
     "account ID masked. Server access logs would need another bucket for a short-lived sample."),
    ("GameDayRunner/Scenarios", "AwsSolutions-S1",
     f"{R_SAMPLE} The bucket holds the scenario files deployed from the repository; it blocks public access, enforces "
     "TLS and is encrypted, and only the stack writes to it."),
    ("GameDayRunner/Runs", "AwsSolutions-DDB3",
     f"{R_SAMPLE} The table holds run state and scores that are exported before teardown (DEPLOY.md, Step 13)."),
    ("GameDayWorkload/OrdersDb", "AwsSolutions-RDS10",
     f"{R_SAMPLE} Deletion protection is off so that cdk destroy removes the cluster and stops its cost; the database "
     "holds synthetic orders only."),
    ("GameDayWorkload/OrdersDb", "AwsSolutions-RDS6",
     f"{R_SAMPLE} orders-api authenticates with credentials Aurora generates into Secrets Manager, injected as ECS "
     "secrets; the cluster is in isolated subnets and accepts only orders-api, over verified TLS."),
    ("GameDayWorkload/OrdersDb", "AwsSolutions-SMG4",
     f"{R_SAMPLE} The generated database secret lives only as long as the sample (threat model T7)."),
    ("GameDayRunner/Runner", "AwsSolutions-SF1",
     f"{R_SAMPLE} The state machine has X-Ray tracing on, and each run's outcome, timings and errors are recorded in "
     "DynamoDB; execution history is kept by Step Functions. Logging every event would add cost and could log task "
     "tokens."),
    ("GameDayWorkload/LoadGenTask", "AwsSolutions-ECS2",
     "The environment variables hold only non-secret settings (the internal target URL and request rate). The "
     "database credentials are injected as ECS secrets from Secrets Manager."),
    ("GameDayWorkload/OrdersApiTask", "AwsSolutions-ECS2",
     "The environment variables hold only non-secret settings (pool size, database name, service name, and the "
     "managed-instance role name the FIS sidecar needs). The database credentials are injected as ECS secrets."),
    ("GameDayWorkload/ReportingWorkerTask", "AwsSolutions-ECS2",
     "The environment variables hold only the managed-instance role name the FIS sidecar needs; no secrets."),
    ("GameDayRunner", "AwsSolutions-L1",
     "The sample's functions use Python 3.12, the runtime it was tested on live (17 November 2026), which Lambda "
     "supports; CDK's own bucket-deployment helper sets its runtime itself. Move to a newer runtime after re-testing."),
    ("GameDayRunner",
     "AwsSolutions-IAM4[Policy::arn:<AWS::Partition>:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole]",
     "CDK attaches AWSLambdaBasicExecutionRole to every function so it can write its logs; it grants only "
     "CloudWatch Logs actions."),
    ("GameDayWorkload/FisManagedInstanceRole",
     "AwsSolutions-IAM4[Policy::arn:<AWS::Partition>:iam::aws:policy/AmazonSSMManagedInstanceCore]",
     "The AWS FIS documentation for the aws:ecs:task actions requires AmazonSSMManagedInstanceCore on the role the "
     "SSM agent sidecar registers with."),
    ("GameDayWorkload/OrdersApiTask", "CloudFormation-Validate::E1029",
     "False positive: ${ECS_CONTAINER_METADATA_URI_V4} is a shell variable the SSM sidecar reads at run time, not a "
     "CloudFormation parameter."),
    ("GameDayWorkload/ReportingWorkerTask", "CloudFormation-Validate::E1029",
     "False positive: ${ECS_CONTAINER_METADATA_URI_V4} is a shell variable the SSM sidecar reads at run time, not a "
     "CloudFormation parameter."),
]

# IAM5 findings we've reviewed: (regular expression over the finding inside AwsSolutions-IAM5[...], reason).
# Account and Region are matched as "[^:]*" so the patterns hold in any account. See the threat model, section 6.
_ACCT = r"[^:]*"
IAM5_REVIEWED = [
    (r"Resource::\*",
     "Only actions without a resource type, list and describe calls FIS and the runner make, and the SSM actions the "
     "FIS documentation requires for aws:ecs:task actions are allowed on *: tests/test_iam_scope.py fails on any other "
     "action, and CDK adds X-Ray tracing and ECR image-pull actions, which have no resource type (threat model, "
     "section 6)."),
    (r"Resource::<[A-Za-z0-9]+\.Arn>:\*",
     "Added by CDK's grant_invoke for the runner: versions and aliases of the sample's own functions."),
    (r"Resource::<[A-Za-z0-9]+\.Arn>/\*",
     "Added by CDK's S3 grant helpers: objects in the sample's own buckets."),
    (r"Action::s3:(GetObject|GetBucket|List|DeleteObject|Abort)\*",
     "Added by CDK's S3 grant helpers, on the sample's own buckets and CDK's asset bucket only."),
    (rf"Resource::arn:<AWS::Partition>:s3:::cdk-[a-z0-9]+-assets-{_ACCT}-[^/]*/\*",
     "CDK's bucket-deployment helper reads the stack's assets from the CDK bootstrap bucket."),
    (rf"Resource::arn:<AWS::Partition>:fis:{_ACCT}:{_ACCT}:experiment/\*",
     "FIS experiment IDs are generated at start time. The runner starts only the stack's own templates, and the "
     "functions get, list and stop experiments to manage the current run."),
    (rf"Resource::arn:<AWS::Partition>:fis:{_ACCT}:{_ACCT}:experiment-template/\*",
     "The runner starts the stack's experiment templates; their IDs are generated at deploy time."),
    (rf"Resource::arn:<AWS::Partition>:cloudwatch:{_ACCT}:{_ACCT}:alarm:gameday-\*",
     "Limited to the sample's own alarms, which are all named gameday-*."),
    (rf"Resource::arn:<AWS::Partition>:states:{_ACCT}:{_ACCT}:execution:devops-agent-gameday:\*",
     "Limited to executions of the sample's own state machine, to check whether a held lock's run is still running."),
    (rf"Resource::arn:<AWS::Partition>:ecs:{_ACCT}:{_ACCT}:task-definition/[A-Za-z0-9-]+:\*",
     "S4 registers a new revision of the orders-api task family; revision numbers aren't known in advance."),
    (rf"Resource::arn:<AWS::Partition>:ssm:{_ACCT}:{_ACCT}:managed-instance/\*",
     "The SSM agent sidecars register as managed instances whose IDs are generated at run time; the FIS "
     "documentation for aws:ecs:task actions requires this."),
    (rf"Resource::arn:<AWS::Partition>:ssm:{_ACCT}::document/AWSFIS-Run-\*",
     "Limited to the AWS-owned AWSFIS-Run-* documents that FIS runs for aws:ecs:task actions."),
    (r"Resource::arn:<AWS::Partition>:bedrock:\*::foundation-model/[^*]+",
     "A cross-Region inference profile can route to its foundation model in any Region it covers, so the judge's "
     "foundation model is allowed in every Region; the model itself is fixed."),
]


def requested(value) -> bool:
    """True when the nag context value asks for the check: -c nag=true (or 1, yes, on)."""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in TRUE


def find(app, path: str):
    """The construct at a path such as "GameDayRunner/ScoreFn/ServiceRole", one child ID at a time. A segment
    ending in "*" matches the first child whose ID starts with the rest. Raises KeyError if nothing matches."""
    node = app
    for part in path.split("/"):
        children = list(node.node.children)
        if part.endswith("*"):
            match = next((c for c in children if c.node.id.startswith(part[:-1])), None)
        else:
            match = next((c for c in children if c.node.id == part), None)
        if match is None:
            raise KeyError(f"no construct at {path!r} (stopped at {part!r})")
        node = match
    return node


def flatten(value) -> str:
    """A resolved CloudFormation value as cdk-nag writes it in finding IDs: Ref -> <Name>, Fn::GetAtt -> <Name.Attr>,
    Fn::Join -> the parts joined."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and len(value) == 1:
        (fn, arg), = value.items()
        if fn == "Ref":
            return f"<{arg}>"
        if fn == "Fn::GetAtt":
            return f"<{'.'.join(arg) if isinstance(arg, list) else arg}>"
        if fn == "Fn::Join":
            sep, parts = arg
            return sep.join(flatten(p) for p in parts)
    return str(value)


def _as_list(value):
    return value if isinstance(value, list) else [value]


def iam5_findings(document: dict) -> list:
    """The wildcard findings cdk-nag's IAM5 reports for one resolved policy document: "Action::<action>" and
    "Resource::<resource>" for each Allow statement's actions and resources that contain "*". Sorted, no repeats."""
    found = set()
    for st in (document or {}).get("Statement", []):
        if st.get("Effect") != "Allow":
            continue
        for action in _as_list(st.get("Action", [])):
            if isinstance(action, str) and "*" in action:
                found.add(f"Action::{action}")
        for resource in _as_list(st.get("Resource", [])):
            text = flatten(resource)
            if "*" in text:
                found.add(f"Resource::{text}")
    return sorted(found)


def reviewed(finding: str):
    """The reason for a reviewed IAM5 finding, or None if no pattern in IAM5_REVIEWED matches all of it."""
    for pattern, reason in IAM5_REVIEWED:
        if re.fullmatch(pattern, finding):
            return reason
    return None


def plan(app, policies) -> list:
    """Every acknowledgement to make: (construct, ID, reason). `policies` yields (construct, resolved policy document)
    for each IAM policy in the app."""
    out = [(find(app, path), rule, reason) for path, rule, reason in RULES]
    for construct, document in policies:
        for finding in iam5_findings(document):
            reason = reviewed(finding)
            if reason:
                out.append((construct, f"AwsSolutions-IAM5[{finding}]", reason))
    return out


def _policies(app):
    """(construct, resolved policy document) for each IAM policy and inline role policy in the app."""
    from aws_cdk import Stack, aws_iam as iam

    for c in app.node.find_all():
        if isinstance(c, iam.CfnPolicy):
            yield c, Stack.of(c).resolve(c.policy_document)
        elif isinstance(c, iam.CfnRole) and c.policies:
            for p in Stack.of(c).resolve(c.policies) or []:
                yield c, (p or {}).get("PolicyDocument") or (p or {}).get("policyDocument")


def enable(app) -> int:
    """Register the AWS Solutions checks for the whole app, and apply the reviewed acknowledgements. Returns how
    many acknowledgements were made."""
    try:
        from cdk_nag import AwsSolutionsChecks
    except ImportError as exc:  # pragma: no cover - depends on the operator's environment
        raise SystemExit("cdk-nag isn't installed: pip install -r cdk/requirements-nag.txt") from exc
    from aws_cdk import Acknowledgment, Validations

    Validations.of(app).add_plugins(AwsSolutionsChecks(app, verbose=True))
    acks = plan(app, _policies(app))
    for construct, rule, reason in acks:
        Validations.of(construct).acknowledge(Acknowledgment(id=rule, reason=reason))
    return len(acks)
