"""Log groups that expire and go away with the stack.

Without this, Lambda and ECS log groups have no retention and are kept after `cdk destroy`: 39 of them were left in
our account after the November 2026 game days. Both stacks apply LogGroupsFollowStack, so every log group they define
keeps its events for RETENTION_DAYS and is deleted with the stack. scripts/log_group_report.py checks the synthesized
templates.
"""
import jsii
from aws_cdk import IAspect, RemovalPolicy
from aws_cdk import aws_logs as logs

RETENTION = logs.RetentionDays.ONE_MONTH
RETENTION_DAYS = 30


@jsii.implements(IAspect)
class LogGroupsFollowStack:
    """Give every log group in the scope a retention (if it has none) and delete it with the stack."""

    def visit(self, node) -> None:
        if isinstance(node, logs.CfnLogGroup):
            if node.retention_in_days is None:
                node.retention_in_days = RETENTION_DAYS
            node.apply_removal_policy(RemovalPolicy.DESTROY)


def function_log_group(scope, cid: str, function) -> logs.LogGroup:
    """The log group Lambda would create for `function`, defined in the stack so it has a retention and is deleted
    with it. It uses Lambda's default name, /aws/lambda/<function name>, so commands that tail a function's logs by
    that name keep working."""
    return logs.LogGroup(scope, cid, log_group_name=f"/aws/lambda/{function.function_name}",
                         retention=RETENTION, removal_policy=RemovalPolicy.DESTROY)
