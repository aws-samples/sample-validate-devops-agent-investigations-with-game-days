"""DynamoDB single-table helpers.

Items:
  RUN#<run_id> / META      run record (status, scenario, t0, task_token, events)
  RUN#<run_id> / RESULT    scored result
  SPACE#<agent_space_id> / CURRENT   lock: the run in progress (one run at a time), its execution and
                                     when it was taken. Taken with acquire_lock, a conditional write.
  EVENT#<key> / EVENT      idempotency marker for EventBridge deliveries
  ROUND#<round> / MANIFEST knowledge manifest recorded at the start of a round
  ROUND#<round> / DECISION round summary and acceptance decision
"""
from __future__ import annotations

import json
import os
from decimal import Decimal

_TABLE = None


def table():
    global _TABLE
    if _TABLE is None:
        import boto3
        _TABLE = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
    return _TABLE


def to_ddb(value):
    """Floats are not allowed in DynamoDB; round-trip through JSON with Decimal."""
    return json.loads(json.dumps(value, default=str), parse_float=Decimal)


def from_ddb(value):
    return json.loads(json.dumps(value, default=lambda d: float(d) if isinstance(d, Decimal) else str(d)))


def get(pk: str, sk: str):
    item = table().get_item(Key={"pk": pk, "sk": sk}).get("Item")
    return from_ddb(item) if item else None


def put(pk: str, sk: str, **attrs):
    table().put_item(Item=to_ddb({"pk": pk, "sk": sk, **attrs}))


def update(pk: str, sk: str, **attrs):
    names = {f"#{i}": k for i, k in enumerate(attrs)}
    values = {f":{i}": v for i, v in enumerate(to_ddb(list(attrs.values())))}
    expr = "SET " + ", ".join(f"#{i} = :{i}" for i in range(len(attrs)))
    table().update_item(Key={"pk": pk, "sk": sk}, UpdateExpression=expr,
                        ExpressionAttributeNames=names, ExpressionAttributeValues=values)


def append_event(run_id: str, event: dict):
    table().update_item(
        Key={"pk": f"RUN#{run_id}", "sk": "META"},
        UpdateExpression="SET #e = list_append(if_not_exists(#e, :empty), :ev)",
        ExpressionAttributeNames={"#e": "events"},
        ExpressionAttributeValues={":ev": to_ddb([event]), ":empty": []},
    )


def release_lock(agent_space_id: str, run_id: str) -> bool:
    """Clear CURRENT only if this run holds it. Returns True if released (or already free)."""
    from botocore.exceptions import ClientError
    try:
        table().update_item(
            Key={"pk": f"SPACE#{agent_space_id}", "sk": "CURRENT"},
            UpdateExpression="SET run_id = :none",
            ConditionExpression="attribute_not_exists(run_id) OR run_id = :me OR attribute_type(run_id, :null)",
            ExpressionAttributeValues={":none": None, ":me": run_id, ":null": "NULL"},
        )
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def acquire_lock(agent_space_id: str, run_id: str, **attrs) -> bool:
    """Take CURRENT for run_id in one conditional write (v0.2.1). Returns False if another run holds it.

    v0.2 read CURRENT and then wrote it, so two executions starting together could both pass the check.
    The write succeeds only if CURRENT is missing, free (run_id NULL) or already held by this run, so
    PrepareRun's retries are idempotent.
    """
    from botocore.exceptions import ClientError
    try:
        table().put_item(
            Item=to_ddb({"pk": f"SPACE#{agent_space_id}", "sk": "CURRENT", "run_id": run_id, **attrs}),
            ConditionExpression="attribute_not_exists(run_id) OR attribute_type(run_id, :null) OR run_id = :me",
            ExpressionAttributeValues={":null": "NULL", ":me": run_id},
        )
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def claim_once(key: str) -> bool:
    """Conditional put. Returns False if this key was already processed (duplicate delivery)."""
    from botocore.exceptions import ClientError
    try:
        table().put_item(Item={"pk": f"EVENT#{key}", "sk": "EVENT"},
                         ConditionExpression="attribute_not_exists(pk)")
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise
