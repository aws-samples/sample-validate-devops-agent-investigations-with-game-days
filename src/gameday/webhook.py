"""Start an AWS Ops Agent (formerly DevOps Agent) investigation from a CloudWatch alarm through the generic (HMAC) webhook.

CloudWatch alarms don't start investigations on their own. The documented pattern is a Lambda
function that posts an HMAC-signed incident payload to the Agent Space's webhook URL (see the
re:Post article "How do I automatically trigger AWS DevOps Agent investigations from CloudWatch
Alarms..."). The signature is base64(HMAC-SHA256(secret, "<timestamp>:<payload json>")).
"""
import base64
import datetime as dt
import hashlib
import hmac
import json
import re

_UNSAFE = re.compile(r"[^a-zA-Z0-9_.-]")


def incident_id(alarm_name, run_id=None, epoch=None):
    """Stable per alarm per run, and limited to the characters a reference ID allows."""
    suffix = run_id if run_id else str(int(epoch or 0))
    return _UNSAFE.sub("-", f"{alarm_name}-{suffix}")[:128]


def build_payload(alarm_name, reason, state_timestamp, region, account, description="",
                  priority="HIGH", run_id=None, epoch=None):
    text = (f"CloudWatch Alarm: {alarm_name}\nAWS Account: {account}\nRegion: {region}\n"
            f"State: ALARM\nReason: {reason}")
    if description:
        text += f"\nDescription: {description}"
    return {
        "eventType": "incident",
        "incidentId": incident_id(alarm_name, run_id, epoch),
        "action": "created",
        "priority": priority,
        "title": f"CloudWatch Alarm: {alarm_name}",
        "description": text,
        "timestamp": state_timestamp,
        "service": alarm_name,
        "data": {"metadata": {"alarmName": alarm_name, "region": region, "accountId": account,
                              "newState": "ALARM", "reason": reason}},
    }


def sign(payload_json: str, secret: str, now=None) -> dict:
    ts = (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    digest = hmac.new(secret.encode("utf-8"), f"{ts}:{payload_json}".encode("utf-8"), hashlib.sha256).digest()
    return {"Content-Type": "application/json", "x-amzn-event-timestamp": ts,
            "x-amzn-event-signature": base64.b64encode(digest).decode("utf-8")}


def serialize(payload: dict) -> str:
    return json.dumps(payload, separators=(",", ":"))
