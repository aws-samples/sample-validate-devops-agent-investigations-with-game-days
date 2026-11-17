"""Timeout path: use whatever outcomes were recorded (for example, S5 got only one)."""
from gameday import events as ev
from gameday import store


def handler(event, _context):
    run = store.get(f"RUN#{event['run_id']}", "META")
    events = run.get("events", [])
    return {"events": events, "complete": ev.outcomes_complete(events, int(run.get("expected_outcomes", 1)))}
