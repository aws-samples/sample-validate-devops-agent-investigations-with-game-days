"""Reading the AWS Ops Agent (formerly AWS DevOps Agent) journal (ListJournalRecords)."""
from __future__ import annotations

import datetime as dt
import json
from typing import Optional

SUMMARY_TYPE = "investigation_summary_md"
MITIGATION_SUMMARY_TYPE = "mitigation_summary_md"


def created_epoch(value) -> float:
    """Normalize createdAt to epoch seconds.

    boto3 returns a timezone-aware datetime. The raw API types it as a number with an
    undocumented unit, so numbers above 1e12 are treated as milliseconds. ISO strings are
    accepted too (GetBacklogTask uses strings).
    """
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=dt.timezone.utc)
        return value.timestamp()
    if isinstance(value, (int, float)):
        return value / 1000.0 if value > 1e12 else float(value)
    if isinstance(value, str):
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    raise TypeError(f"unsupported createdAt type: {type(value).__name__}")


def investigation_start_epoch(records: list[dict]) -> Optional[float]:
    """When the investigation started: its earliest journal record (v0.2.2).

    Timing from here measures the agent. Timing from the fault's start also counts CloudWatch's
    detection and the alarm trigger, about 4½ minutes in the November 2026 runs, which memory and
    Skills can't change.
    """
    stamps = [created_epoch(r["createdAt"]) for r in records if r.get("createdAt") is not None]
    return min(stamps) if stamps else None


def read_journal(client, agent_space_id: str, execution_id: str,
                 record_type: Optional[str] = None) -> list[dict]:
    """All journal records for an execution, oldest first. Uses the paginator if available."""
    kwargs = {"agentSpaceId": agent_space_id, "executionId": execution_id, "order": "ASC"}
    if record_type:
        kwargs["recordType"] = record_type
    try:
        pages = client.get_paginator("list_journal_records").paginate(**kwargs)
        return [r for page in pages for r in page.get("records", [])]
    except Exception as exc:  # paginator missing in older SDKs
        if "paginat" not in str(exc).lower() and not isinstance(exc, (KeyError, AttributeError)):
            raise
    records, token = [], None
    while True:
        page = client.list_journal_records(limit=100, **({"nextToken": token} if token else {}), **kwargs)
        records.extend(page.get("records", []))
        token = page.get("nextToken")
        if not token:
            return records


def pick_summary(records: list[dict], summary_record_id: Optional[str] = None,
                 record_type: str = SUMMARY_TYPE) -> Optional[dict]:
    summaries = [r for r in records if r.get("recordType") == record_type]
    if summary_record_id:
        for r in summaries:
            if r.get("recordId") == summary_record_id:
                return r
    return summaries[-1] if summaries else None


def by_type(records: list[dict], *types: str) -> list[dict]:
    return [r for r in records if r.get("recordType") in types]


def _content_text(record) -> str:
    if not record:
        return ""
    c = record.get("content", "")
    return c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)


def investigation_texts(records: list[dict], summary_record_id: Optional[str] = None) -> dict:
    """What the judge reads: the summary, the findings, and the agent's mitigation plan.

    The mitigation plan is the latest mitigation_summary_md record in the same journal (alarm-triggered
    investigations propose mitigations inline). Used by the scorer and by scripts/rejudge.py, so a
    re-judge from archived journals sees exactly what a live run sees.
    """
    summary = pick_summary(records, summary_record_id)
    mitigation = pick_summary(records, None, MITIGATION_SUMMARY_TYPE)
    return {
        "summary": _content_text(summary),
        "summary_record": summary,
        "findings": [_content_text(r) for r in by_type(records, "finding")],
        "mitigation_plan": _content_text(mitigation),
    }
