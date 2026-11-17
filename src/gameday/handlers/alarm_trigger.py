"""EventBridge target for 'CloudWatch Alarm State Change' (game-day symptom alarms entering ALARM).

Sends the HMAC-signed webhook that starts a DevOps Agent investigation. To avoid paying for
investigations of noise, it only fires while a game-day run is in progress, unless
ALLOW_WITHOUT_RUN=true (useful for a one-off trigger test).
"""
import datetime as dt
import json
import os
import urllib.request

import boto3

from gameday import store, webhook

_SECRET = None


def _secret():
    global _SECRET
    if _SECRET is None:
        raw = boto3.client("secretsmanager").get_secret_value(SecretId=os.environ["WEBHOOK_SECRET_NAME"])["SecretString"]
        _SECRET = json.loads(raw)  # {"url": "...", "secret": "..."}
    return _SECRET


def handler(event, _context):
    detail = event.get("detail", {})
    alarm = detail.get("alarmName", "unknown")
    state = detail.get("state", {})
    if state.get("value") != "ALARM":
        return {"skipped": "not in ALARM"}
    current = store.get(f"SPACE#{os.environ['AGENT_SPACE_ID']}", "CURRENT") or {}
    run_id = current.get("run_id")
    if not run_id and os.environ.get("ALLOW_WITHOUT_RUN", "false").lower() != "true":
        return {"skipped": "no game-day run in progress"}
    if run_id:
        run = store.get(f"RUN#{run_id}", "META") or {}
        wanted = [a for a in (run.get("symptom_alarm"), run.get("distractor_alarm")) if a]
        if wanted and not any(alarm == a or alarm.startswith(a + "-") for a in wanted):
            print(json.dumps({"alarm": alarm, "skipped": "not this run's alarm", "run_id": run_id}))
            return {"skipped": "not this run's alarm"}
    payload = webhook.build_payload(
        alarm_name=alarm, reason=state.get("reason", ""),
        state_timestamp=state.get("timestamp") or dt.datetime.now(dt.timezone.utc).isoformat(),
        region=event.get("region", ""), account=event.get("account", ""),
        description=(detail.get("configuration") or {}).get("description") or "",
        priority=os.environ.get("ALARM_PRIORITY", "HIGH"), run_id=run_id,
        epoch=dt.datetime.now(dt.timezone.utc).timestamp())
    body = webhook.serialize(payload)
    cfg = _secret()
    req = urllib.request.Request(cfg["url"], data=body.encode("utf-8"), method="POST",
                                 headers=webhook.sign(body, cfg["secret"]))
    with urllib.request.urlopen(req, timeout=15) as resp:  # raises on 4xx/5xx, so EventBridge retries
        status = resp.status
    print(json.dumps({"alarm": alarm, "incidentId": payload["incidentId"], "status": status}))
    return {"sent": payload["incidentId"], "status": status}
