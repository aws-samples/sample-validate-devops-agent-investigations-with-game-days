"""Aggregate every run in the round, re-measure any cost not yet complete, and record the decision.

v0.2.2: a cost reading that is zero or "provisional" (too low for the investigation's length, see
cost.assess) is re-measured. If one is still incomplete and its investigation ended less than
cost.COST_SETTLE_SECONDS ago, the DECISION is written anyway and CostPending is raised; the state machine
retries every 2 minutes. After that the reading is left provisional and listed in
decision.cost_provisional_runs, for scripts/backfill_cost.py.

v0.2.1: the round includes replacement runs (all_runs). DECISION also keeps a per-run summary, so a later
round can use this one as its baseline, and, when the round names a baseline_round, a learning_lift
section comparing time and cost with it (gameday.lift).
"""
import os
import time
from collections import defaultdict

import boto3

from gameday import cost, lift, scoring, store

cw = boto3.client("cloudwatch")


class CostPending(Exception):
    """A run's cost reading is still incomplete and may yet arrive. Retried by the state machine."""


def _remeasure(run_id: str, res: dict, next_t0: float | None) -> dict:
    if res.get("status") != "SCORED" or res.get("cost_status") == "measured" or "t0_epoch" not in res:
        return res
    end = cost.window_end(float(res["t0_epoch"]), next_t0)
    try:
        measured = cost.measure_run(cw, os.environ["AGENT_SPACE_ID"], float(res["t0_epoch"]), end,
                                    float(os.environ["PRICE_PER_AGENT_SECOND"]))
        measured["cost_status"] = cost.assess(measured["investigation_seconds"], cost.investigation_wall_seconds(res))
        measured["cost_measured_at"] = time.time()
        store.update(f"RUN#{run_id}", "RESULT", **measured)
        return {**res, **measured}
    except Exception as exc:  # noqa: BLE001
        return {**res, "cost_status": "error", "cost_error": str(exc)}


def _learning_lift(baseline_round, runs):
    if not baseline_round:
        return None
    base = store.get(f"ROUND#{baseline_round}", "DECISION")
    if not base:
        return {"baseline_round": baseline_round, "status": "baseline round has no DECISION record"}
    if not base.get("runs"):
        return {"baseline_round": baseline_round,
                "status": "baseline DECISION has no per-run data (summarized before v0.2.1); "
                          "use scripts/learning_lift.py with the exported runs"}
    return {"baseline_round": baseline_round, "status": "compared", **lift.compare(base["runs"], runs)}


def handler(event, _context):
    round_id = event["round"]
    planned = event.get("all_runs") or event["runs"]
    results = []
    for r in planned:
        res = store.get(f"RUN#{r['run_id']}", "RESULT")
        if res:
            results.append((r, res))
    # Window for a run ends where the next run's fault starts (runs are sequential).
    t0s = sorted(float(res["t0_epoch"]) for _, res in results if res.get("t0_epoch"))
    by_scenario = defaultdict(list)
    summaries, incomplete = [], []
    total_seconds, total_usd = 0.0, 0.0
    for r, res in results:
        t0 = float(res.get("t0_epoch") or 0)
        nxt = next((t for t in t0s if t > t0), None)
        res = _remeasure(r["run_id"], res, nxt)
        if res.get("status") == "SCORED" and res.get("cost_status") in ("provisional", "zero"):
            incomplete.append((r["run_id"], float(res.get("investigation_end_epoch") or t0)))
        total_seconds += float(res.get("investigation_seconds") or 0)
        total_usd += float(res.get("investigation_cost_usd") or 0)
        by_scenario[r["scenario_id"]].append(res)
        summaries.append(lift.run_summary({**res, "run_id": r["run_id"], "scenario_id": r["scenario_id"],
                                           "run_index": r["run_index"], "replaces": r.get("replaces")}))
    k = int(os.environ.get("PASS_K", "3"))
    aggregates = {s: scoring.aggregate_scenario(runs, k=k) for s, runs in by_scenario.items()}
    for s, agg in aggregates.items():
        agg["n_replacements"] = sum(1 for r in planned if r["scenario_id"] == s and r.get("replaces"))
    decision = scoring.decide_round(aggregates)
    decision["investigation_seconds"] = round(total_seconds, 1)
    decision["investigation_cost_usd"] = round(total_usd, 2)
    decision["replacement_runs"] = sum(1 for r in planned if r.get("replaces"))
    decision["runs_without_result"] = sorted(r["run_id"] for r in planned
                                             if r["run_id"] not in {x["run_id"] for x, _ in results})
    decision["cost_provisional_runs"] = sorted(run_id for run_id, _ in incomplete)
    learning = _learning_lift(event.get("baseline_round"), summaries)
    store.put(f"ROUND#{round_id}", "DECISION", scenarios=aggregates, decision=decision, runs=summaries,
              learning_lift=learning)
    waiting = [run_id for run_id, ended in incomplete if time.time() - ended < cost.COST_SETTLE_SECONDS]
    if waiting:  # DECISION is already written, so it exists even if the retries run out
        raise CostPending(f"cost still incomplete for {waiting}; retrying until "
                          f"{cost.COST_SETTLE_SECONDS // 60} minutes after each investigation ended")
    return {"round": round_id, "scenarios": aggregates, "decision": decision,
            "learning_lift": _headline(learning)}


def _headline(learning):
    """Keep the execution output small: the overall numbers only."""
    if not learning or learning.get("status") != "compared":
        return learning
    return {"baseline_round": learning["baseline_round"],
            **{m: {k: v.get(k) for k in ("overall_change_pct", "scenarios_lower", "scenarios_compared")}
               | {"p_one_sided_lower": (v.get("test") or {}).get("p_one_sided_lower")}
               for m, v in learning["metrics"].items()}}
