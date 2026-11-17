"""Undo a run that didn't finish normally, and release its lock.

Invoked by:
  * the state machine's Catch on any failed run state ({"source": "catch" | "final", "run": <state>}), and
  * EventBridge when an execution ends ABORTED, FAILED or TIMED_OUT (manual stop-execution included).

It stops the run's FIS experiments (found by the gameday-run tag), reverts S4's bad configuration,
records RESULT status FAILED with the error (unless the run already has a result), and releases the
CURRENT lock if this run holds it. Safe to call more than once.
"""
import json
import os

import boto3

from gameday import cleanup, store

fis = boto3.client("fis")
ecs = boto3.client("ecs")


def _cleanup(run_id: str, round_id=None, scenario_id=None, run_index=None, error=None) -> dict:
    space = os.environ["AGENT_SPACE_ID"]
    meta = store.get(f"RUN#{run_id}", "META") or {}
    stopped = cleanup.stop_run_experiments(fis, run_id)
    reverted = cleanup.revert_bad_config(ecs, meta, os.environ["CLUSTER_NAME"], os.environ["ORDERS_API_SERVICE"])
    if reverted:
        store.update(f"RUN#{run_id}", "META", reverted=True)
    if meta:
        store.update(f"RUN#{run_id}", "META", status="FAILED")
    existing = store.get(f"RUN#{run_id}", "RESULT")
    if not existing or existing.get("status") not in ("SCORED", "INVALID"):
        store.put(f"RUN#{run_id}", "RESULT", status="FAILED",
                  round=round_id or meta.get("round"), scenario_id=scenario_id or meta.get("scenario_id"),
                  run_index=run_index or meta.get("run_index"), reason="run did not finish", error=error,
                  stopped_experiments=stopped, reverted_to=reverted)
    released = store.release_lock(space, run_id)
    out = {"status": "FAILED", "run_id": run_id, "stopped_experiments": stopped,
           "reverted_to": reverted, "lock_released": released}
    print(json.dumps(out, default=str))
    return out


def handler(event, _context):
    if event.get("source") in ("catch", "final"):
        run = event.get("run") or {}
        err = run.get("error") or {}
        error = {"error": err.get("Error"), "cause": (err.get("Cause") or "")[:2000]}
        return _cleanup(run["run_id"], run.get("round"), run.get("scenario_id"), run.get("run_index"), error)

    # EventBridge: Step Functions Execution Status Change
    detail = event.get("detail") or {}
    execution_arn = detail.get("executionArn")
    current = store.get(f"SPACE#{os.environ['AGENT_SPACE_ID']}", "CURRENT") or {}
    run_id = current.get("run_id")
    if not run_id:
        return {"skipped": "no run holds the lock"}
    meta = store.get(f"RUN#{run_id}", "META") or {}
    if meta.get("execution_arn") and meta["execution_arn"] != execution_arn:
        return {"skipped": "lock belongs to another execution"}
    error = {"error": f"execution {detail.get('status')}", "cause": (detail.get("cause") or "")[:2000]}
    return _cleanup(run_id, error=error)
