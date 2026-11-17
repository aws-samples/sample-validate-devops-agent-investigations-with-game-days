"""Undo a run's side effects: stop its FIS experiments, revert S4, release the lock.

Used by the CleanupRun handler (state machine Catch, and EventBridge on ABORTED/FAILED/TIMED_OUT
executions) and by PrepareRun when it finds a stale lock. Every step is idempotent.
"""
from __future__ import annotations

ACTIVE_EXPERIMENT_STATES = {"pending", "initiating", "running"}


def running_experiments_for_run(experiments: list[dict], run_id: str) -> list[str]:
    """IDs of experiments tagged gameday-run=<run_id> that are still active."""
    return [e["id"] for e in experiments
            if (e.get("tags") or {}).get("gameday-run") == run_id
            and ((e.get("state") or {}).get("status") or "").lower() in ACTIVE_EXPERIMENT_STATES]


def stop_run_experiments(fis, run_id: str) -> list[str]:
    stopped, token = [], None
    while True:
        page = fis.list_experiments(**({"nextToken": token} if token else {}))
        for exp_id in running_experiments_for_run(page.get("experiments", []), run_id):
            try:
                fis.stop_experiment(id=exp_id)
                stopped.append(exp_id)
            except Exception as exc:  # noqa: BLE001 - it may have finished in the meantime
                if "ResourceNotFound" not in str(exc) and "ConflictException" not in str(exc):
                    raise
        token = page.get("nextToken")
        if not token:
            return stopped


def revert_bad_config(ecs, meta: dict, cluster: str, service: str) -> str | None:
    """S4: restore the original task definition if the bad one was deployed and not yet reverted."""
    original = meta.get("original_task_definition")
    if not original or meta.get("reverted"):
        return None
    ecs.update_service(cluster=cluster, service=service, taskDefinition=original)
    return original


def lock_is_stale(lock_run_meta: dict | None, my_execution_arn: str | None, describe_execution) -> bool:
    """A lock held by another run is stale if:
    * its run belongs to this same execution (runs in one execution are sequential), or
    * its execution is no longer RUNNING, or
    * its run record is missing.
    """
    if not lock_run_meta:
        return True
    other = lock_run_meta.get("execution_arn")
    if not other:
        return False  # v0.1 run without an execution ARN: don't guess, require a manual release
    if my_execution_arn and other == my_execution_arn:
        return True
    try:
        status = describe_execution(executionArn=other)["status"]
    except Exception:  # noqa: BLE001
        return False
    return status != "RUNNING"
