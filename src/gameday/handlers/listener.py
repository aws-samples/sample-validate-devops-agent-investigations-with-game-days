"""EventBridge target: record DevOps Agent outcomes and resume the runner when complete.

Idempotent on task_id + detail-type (execution_id can be missing on Linked/Skipped events).
If an event arrives before the runner has stored its task token, the event is still recorded;
the runner's timeout path (collect_events) then picks it up.
"""
import json
import os

import boto3

from gameday import events as ev
from gameday import store

sfn = boto3.client("stepfunctions")


def handler(event, _context):
    parsed = ev.parse_event(event)
    if not parsed["outcome"] or parsed["agent_space_id"] != os.environ["AGENT_SPACE_ID"]:
        return {"ignored": True}
    if not store.claim_once(ev.idempotency_key(parsed)):
        return {"duplicate": True}
    current = store.get(f"SPACE#{parsed['agent_space_id']}", "CURRENT")
    if not current or not current.get("run_id"):  # released locks keep the item with run_id = null
        return {"ignored": True, "reason": "no run in progress"}
    run_id = current["run_id"]
    store.append_event(run_id, parsed)
    run = store.get(f"RUN#{run_id}", "META")
    if run.get("task_token") and run.get("status") == "WAITING" and \
            ev.outcomes_complete(run.get("events", []), int(run.get("expected_outcomes", 1))):
        store.update(f"RUN#{run_id}", "META", status="INVESTIGATED")
        sfn.send_task_success(taskToken=run["task_token"],
                              output=json.dumps({"events": run["events"], "complete": True}))
        return {"resumed": run_id}
    return {"recorded": run_id}
