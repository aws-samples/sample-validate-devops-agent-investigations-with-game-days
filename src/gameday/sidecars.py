"""FIS can only target an ECS task after its SSM sidecar has registered it as a managed instance.

After S4 redeploys orders-api, new tasks take 2-3 minutes to register. A FIS scenario that starts
in that gap fails with "At least one ECS Task is not registered as a SSM managed instance".
PrepareRun now waits (SidecarsPending, retried by the state machine) instead of failing.
"""
from __future__ import annotations


def unregistered_tasks(task_arns: list[str], online_by_task: dict[str, bool]) -> list[str]:
    """Task ARNs that have no Online managed instance."""
    return [t for t in task_arns if not online_by_task.get(t)]


def check(ecs, ssm, cluster: str, services: list[str]) -> list[str]:
    """Returns task ARNs that aren't ready yet (empty list = ready). A service with no tasks counts as not ready."""
    pending = []
    for service in services:
        arns = ecs.list_tasks(cluster=cluster, serviceName=service, desiredStatus="RUNNING").get("taskArns", [])
        if not arns:
            pending.append(f"{service}: no running tasks")
            continue
        online = {}
        for arn in arns:
            info = ssm.describe_instance_information(
                Filters=[{"Key": "tag:ECS_TASK_ARN", "Values": [arn]}]).get("InstanceInformationList", [])
            online[arn] = any(i.get("PingStatus") == "Online" for i in info)
        pending += unregistered_tasks(arns, online)
    return pending
