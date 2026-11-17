"""Resolve T0 and check the symptom alarm actually fired after it. Otherwise the run is INVALID."""
import datetime as dt
import json

import boto3

from gameday import store

fis = boto3.client("fis")
cw = boto3.client("cloudwatch")


def _t0_from_experiment(experiment_id):
    exp = fis.get_experiment(id=experiment_id)["experiment"]
    starts = [a["startTime"] for a in exp.get("actions", {}).values()
              if a.get("startTime") and a.get("actionId") != "aws:fis:wait"]
    if not starts:
        raise RuntimeError(f"no action start time for experiment {experiment_id}")
    return min(starts).timestamp()


def _alarm_fired_after(alarm_name, t0):
    paginator = cw.get_paginator("describe_alarm_history")
    for page in paginator.paginate(AlarmName=alarm_name, HistoryItemType="StateUpdate",
                                   StartDate=dt.datetime.fromtimestamp(t0, tz=dt.timezone.utc)):
        for item in page["AlarmHistoryItems"]:
            data = json.loads(item.get("HistoryData", "{}"))
            if data.get("newState", {}).get("stateValue") == "ALARM":
                return True
    return False


def handler(event, _context):
    run = store.get(f"RUN#{event['run_id']}", "META")
    if event["fault_type"] == "fis":
        t0 = _t0_from_experiment(event["fault"]["experiment_id"])
    else:
        t0 = float(run["t0_epoch"])
    store.update(f"RUN#{event['run_id']}", "META", t0_epoch=t0)
    events = (event.get("investigation") or {}).get("events", [])
    if not _alarm_fired_after(event["symptom_alarm"], t0):
        return {"valid": False, "t0_epoch": t0, "reason": "symptom alarm did not enter ALARM after T0"}
    if not events:
        return {"valid": True, "t0_epoch": t0, "reason": "alarm fired but no investigation outcome (scored as failed)"}
    return {"valid": True, "t0_epoch": t0, "reason": "ok"}
