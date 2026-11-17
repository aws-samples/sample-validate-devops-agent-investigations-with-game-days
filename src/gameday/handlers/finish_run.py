"""Close the run: record its final status, measure its cost, and release the CURRENT lock.

Runs after the recovery wait (at least STABLE_MINUTES after the investigation finished). For a fault that
recovers within minutes (s03) the investigation's agent time may not be published in full yet, so a reading
far below the investigation's wall-clock length is saved as "provisional" (v0.2.2, cost.assess), and
SummarizeRound re-measures it.
"""
import os
import time

import boto3

from gameday import cost, store

cw = boto3.client("cloudwatch")


def _measure(run_id: str) -> None:
    res = store.get(f"RUN#{run_id}", "RESULT") or {}
    if res.get("status") != "SCORED" or res.get("cost_status") == "measured":
        return
    try:
        measured = cost.measure_run(cw, os.environ["AGENT_SPACE_ID"], float(res["t0_epoch"]), time.time(),
                                    float(os.environ["PRICE_PER_AGENT_SECOND"]))
        status = cost.assess(measured["investigation_seconds"], cost.investigation_wall_seconds(res))
        store.update(f"RUN#{run_id}", "RESULT", cost_status=status, cost_measured_at=time.time(), **measured)
    except Exception as exc:  # noqa: BLE001 - cost must never fail the run
        store.update(f"RUN#{run_id}", "RESULT", cost_status="error", cost_error=f"{type(exc).__name__}: {exc}")


def handler(event, _context):
    status = (event.get("result") or {}).get("status", "SCORED")
    scorer_invalid = status == "INVALID_NO_INVESTIGATION"  # the scorer already wrote RESULT with its reason
    if scorer_invalid:
        status = "INVALID"
    store.update(f"RUN#{event['run_id']}", "META", status=status)
    if status == "INVALID" and not scorer_invalid:
        store.put(f"RUN#{event['run_id']}", "RESULT", status="INVALID", round=event["round"],
                  scenario_id=event["scenario_id"], run_index=event["run_index"],
                  reason=(event.get("validity") or {}).get("reason"))
    if status == "SCORED":
        _measure(event["run_id"])
    store.release_lock(os.environ["AGENT_SPACE_ID"], event["run_id"])
    return {"run_id": event["run_id"], "scenario_id": event["scenario_id"], "status": status}
