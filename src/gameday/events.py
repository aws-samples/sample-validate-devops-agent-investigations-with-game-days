"""Parsing AWS Ops Agent (formerly AWS DevOps Agent) EventBridge events (source aws.aidevops, unchanged).

The events reference now also lists Investigation Created, Priority Updated, In Progress and Pending Triage, and
Mitigation events. The runner subscribes only to the final ones below, so the others never reach it."""
from __future__ import annotations

FINAL_DETAIL_TYPES = {
    "Investigation Completed": "COMPLETED",
    "Investigation Failed": "FAILED",
    "Investigation Timed Out": "TIMED_OUT",
    "Investigation Cancelled": "CANCELLED",
    "Investigation Linked": "LINKED",
    "Investigation Skipped": "SKIPPED",
}
TRIAGE_TYPES = {"LINKED", "SKIPPED"}


def parse_event(event: dict) -> dict:
    """Flatten the fields the runner needs. execution_id and summary_record_id are optional."""
    detail = event.get("detail", {}) or {}
    meta, data = detail.get("metadata", {}) or {}, detail.get("data", {}) or {}
    detail_type = event.get("detail-type", "")
    return {
        "event_id": event.get("id"),
        "detail_type": detail_type,
        "outcome": FINAL_DETAIL_TYPES.get(detail_type),
        "agent_space_id": meta.get("agent_space_id"),
        "task_id": meta.get("task_id"),
        "execution_id": meta.get("execution_id"),
        "summary_record_id": data.get("summary_record_id"),
        "status": data.get("status"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "event_time": event.get("time"),
    }


def idempotency_key(parsed: dict) -> str:
    """task_id + detail-type; falls back to the EventBridge event id. Never execution_id alone."""
    if parsed.get("task_id"):
        return f"{parsed['task_id']}#{parsed['detail_type']}"
    return f"event#{parsed.get('event_id')}"


def outcomes_complete(events: list[dict], expected: int) -> bool:
    """True once `expected` distinct tasks have reached a final outcome."""
    return len({e["task_id"] for e in events if e.get("outcome")}) >= expected


def split_primary(events: list[dict]):
    """Primary = first task that ran (not linked/skipped). Returns (primary, others)."""
    ran = [e for e in events if e.get("outcome") and e["outcome"] not in TRIAGE_TYPES]
    primary = ran[0] if ran else None
    others = [e for e in events if e is not primary]
    return primary, others


def triage_correct(events: list[dict]) -> bool:
    """S5: the distractor must not be linked into the primary investigation.

    Correct = a second task that was investigated separately or skipped. Linked = wrong.
    No second outcome at all is treated as wrong (the distractor was never triaged).
    """
    primary, others = split_primary(events)
    second = [e for e in others if e.get("task_id") != (primary or {}).get("task_id") and e.get("outcome")]
    if not second:
        return False
    return all(e["outcome"] != "LINKED" for e in second)
