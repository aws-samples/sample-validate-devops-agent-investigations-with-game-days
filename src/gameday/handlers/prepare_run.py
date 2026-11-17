"""Arm a run: cooldown, sidecar readiness, cold/warm label, lock, then write the run record.

The lock is taken with one conditional write (store.acquire_lock, v0.2.1). If another run holds it,
PrepareRun releases it only if it's stale (cleanup.lock_is_stale) and tries once more; otherwise it fails
with "another run is in progress". Nothing is written for this run until it holds the lock.

Retryable errors (the state machine retries them every 60 seconds):
  CooldownPending  - fewer than RUN_COOLDOWN_SECONDS since the previous run was armed, so DevOps Agent
                     would link this run's alarm into the previous investigation (observed: < ~19 min).
  SidecarsPending  - a target ECS task isn't registered with SSM yet (for example, right after S4).
"""
import os
import time

import boto3

from gameday import cleanup, manifest, scenarios, sidecars, store

COOLDOWN_SECONDS = int(os.environ.get("RUN_COOLDOWN_SECONDS", "1500"))


class CooldownPending(Exception):
    """Raised until COOLDOWN_SECONDS have passed since the previous run was armed."""


class SidecarsPending(Exception):
    """Raised until every target ECS task has an Online SSM managed instance."""


class LockHeld(Exception):
    """Another run holds the lock and it isn't stale."""


def _release_stale_lock(space, current, event):
    """Release a lock left by a failed, stopped or earlier run. Returns True if the lock is now free."""
    other_id = current.get("run_id")
    other = store.get(f"RUN#{other_id}", "META")
    if not other and current.get("execution_arn"):
        other = {"execution_arn": current["execution_arn"]}  # holder armed nothing yet: judge by its execution
    sfn = boto3.client("stepfunctions")
    if not cleanup.lock_is_stale(other, event.get("execution_arn"), sfn.describe_execution):
        return False
    cleanup.stop_run_experiments(boto3.client("fis"), other_id)
    if other and other.get("original_task_definition") and not other.get("reverted"):
        cleanup.revert_bad_config(boto3.client("ecs"), other, os.environ["CLUSTER_NAME"], os.environ["ORDERS_API_SERVICE"])
        store.update(f"RUN#{other_id}", "META", reverted=True)
    if other and other.get("status") not in ("SCORED", "INVALID", "FAILED"):
        store.update(f"RUN#{other_id}", "META", status="FAILED")
    released = store.release_lock(space, other_id)  # conditional: only if other_id still holds it
    print(f"released stale lock held by run {other_id}" if released else f"lock moved on from {other_id}")
    return True


def _acquire(space, event):
    attrs = {"execution_arn": event.get("execution_arn"), "acquired_at": time.time()}
    if store.acquire_lock(space, event["run_id"], **attrs):
        return
    current = store.get(f"SPACE#{space}", "CURRENT") or {}
    if current.get("run_id") and _release_stale_lock(space, current, event) \
            and store.acquire_lock(space, event["run_id"], **attrs):
        return
    holder = (store.get(f"SPACE#{space}", "CURRENT") or {}).get("run_id")
    raise LockHeld(f"another run is in progress: {holder}")  # one run at a time


def handler(event, _context):
    s = scenarios.load(event["scenario_id"])
    space = os.environ["AGENT_SPACE_ID"]
    current = store.get(f"SPACE#{space}", "CURRENT")  # early, read-only check; the lock is taken below
    if current and current.get("run_id") not in (None, event["run_id"]):
        if not _release_stale_lock(space, current, event):
            raise LockHeld(f"another run is in progress: {current['run_id']}")

    last = store.get(f"SPACE#{space}", "LAST_ARMED") or {}
    if last.get("run_id") != event["run_id"]:
        remaining = float(last.get("armed_at") or 0) + COOLDOWN_SECONDS - time.time()
        if remaining > 0:
            raise CooldownPending(f"{int(remaining)}s until the next fault may start")

    services = s["fault"].get("ecs_services") or []
    if s["fault"]["type"] == "fis" and services:
        pending = sidecars.check(boto3.client("ecs"), boto3.client("ssm"), os.environ["CLUSTER_NAME"], services)
        if pending:
            raise SidecarsPending(f"waiting for SSM registration: {pending}")

    # One listing gives the label and a record of every active memory, whatever its name (v0.2.1).
    temperature, evidence, memories = manifest.memory_state(
        boto3.client("devops-agent"), space, s["symptom_alarm"], s.get("monitor_memory"))
    run = {
        **event,
        "fault_type": s["fault"]["type"],
        "experiment_template_id": s["fault"].get("experiment_template_id"),
        "symptom_alarm": s["symptom_alarm"],
        "distractor_alarm": s.get("distractor_alarm"),
        "expected_outcomes": s["expected_outcomes"],
        "temperature": temperature,
        "armed_at": time.time(),
    }
    _acquire(space, event)
    store.put(f"RUN#{event['run_id']}", "META", status="ARMED", events=[], temperature_evidence=evidence,
              **memories, **run)
    store.put(f"SPACE#{space}", "LAST_ARMED", run_id=event["run_id"], armed_at=run["armed_at"])
    return run
