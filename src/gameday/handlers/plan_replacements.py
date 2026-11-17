"""After each pass of runs, plan replacements for INVALID or FAILED runs (see gameday.replacements).

Input: the round state (PlanRound's output, plus the Map's results). Output: the same state with `runs`
set to the replacement runs (empty when none are needed or the budget is spent) and `all_runs` extended.
The state machine runs the Map again while `runs` isn't empty.
"""
from gameday import replacements, store


def _status(run_id):
    res = store.get(f"RUN#{run_id}", "RESULT")
    return (res or {}).get("status")


def handler(event, _context):
    state = {k: v for k, v in event.items() if k != "results"}
    passes_left = int(state.get("replacement_passes_left", 0))
    budget = int(state.get("replacement_budget", 0))
    new = []
    if passes_left > 0 and budget > 0:
        new, newly = replacements.plan(state["all_runs"], _status, int(state["runs_per_scenario"]), budget,
                                       state.get("replaced") or [])
        state["replaced"] = (state.get("replaced") or []) + newly
        state["replacement_budget"] = budget - len(new)
        state["replacement_passes_left"] = passes_left - 1
    for r in new:
        print(f"replacing {r['replaces_status']} run {r['replaces']} ({r['scenario_id']}) with run {r['run_id']}")
    state["runs"] = new
    state["all_runs"] = state["all_runs"] + new
    return state
