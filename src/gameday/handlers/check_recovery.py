"""Recovered = symptom alarm in OK for STABLE_MINUTES. Forces progress after MAX_WAIT_MINUTES."""
import datetime as dt
import os

import boto3

from gameday import store

cw = boto3.client("cloudwatch")
STABLE = int(os.environ.get("STABLE_MINUTES", "5"))
MAX_WAIT = int(os.environ.get("MAX_WAIT_MINUTES", "30"))


def handler(event, _context):
    run_id = event["run_id"]
    run = store.get(f"RUN#{run_id}", "META")
    first = run.get("recovery_started") or dt.datetime.now(dt.timezone.utc).timestamp()
    if not run.get("recovery_started"):
        store.update(f"RUN#{run_id}", "META", recovery_started=first)
    alarm = cw.describe_alarms(AlarmNames=[event["symptom_alarm"]])["MetricAlarms"][0]
    now = dt.datetime.now(dt.timezone.utc)
    stable = alarm["StateValue"] == "OK" and \
        (now - alarm["StateUpdatedTimestamp"]).total_seconds() >= STABLE * 60
    forced = (now.timestamp() - first) >= MAX_WAIT * 60
    return {"recovered": stable or forced, "forced": forced and not stable}
