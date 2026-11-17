"""Replacement runs (v0.2.1): top up scenarios that ended a pass with too few valid runs.

A run that ends INVALID (the alarm didn't fire, DevOps Agent linked it into another investigation, or no
investigation started) or FAILED (the runner hit an error) says nothing about the agent, but it still
costs the scenario one of its runs_per_scenario. pass^k then can't be computed, and the round can't be
accepted: in November the cold round scored 95.64 (98.98 after the v0.2.1 checks) and was still not
accepted because s03 and s05 had only 2 valid runs each.

After the planned runs, PlanReplacements adds one run for each INVALID or FAILED run of a scenario that has
fewer than runs_per_scenario scored runs, up to a budget for the round. A replacement can itself be
replaced in the next pass, up to max_replacement_passes. Runs with a low score are never replaced.
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from typing import Callable, Iterable, Optional

REPLACEABLE = {"INVALID", "FAILED", None}  # None: the run left no RESULT (abandoned)
DEFAULT_MAX_REPLACEMENT_RUNS = 3
DEFAULT_MAX_REPLACEMENT_PASSES = 2


def plan(all_runs: list[dict], status_of: Callable[[str], Optional[str]], runs_per_scenario: int,
         budget: int, already_replaced: Iterable[str] = (), new_id: Callable[[], str] = lambda: uuid.uuid4().hex[:12]):
    """Return (replacement runs, run ids they replace).

    all_runs: every run planned so far in the round (originals and earlier replacements), in run order.
    status_of(run_id): the run's RESULT status (SCORED, INVALID, FAILED) or None if it has no RESULT.
    """
    replaced = set(already_replaced)
    by_scenario = defaultdict(list)
    for r in all_runs:
        by_scenario[r["scenario_id"]].append(r)
    out, newly = [], []
    for scenario_id, runs in by_scenario.items():  # dicts keep insertion order: the round's scenario order
        if budget <= 0:
            break
        statuses = {r["run_id"]: status_of(r["run_id"]) for r in runs}
        scored = sum(1 for s in statuses.values() if s == "SCORED")
        need = runs_per_scenario - scored
        candidates = [r for r in runs if statuses[r["run_id"]] in REPLACEABLE and r["run_id"] not in replaced]
        next_index = max(int(r["run_index"]) for r in runs) + 1
        for r in candidates[:max(0, min(need, budget))]:
            out.append({"round": r["round"], "scenario_id": scenario_id, "run_index": next_index,
                        "execution_arn": r.get("execution_arn"), "run_id": new_id(),
                        "replaces": r["run_id"], "replaces_status": statuses[r["run_id"]] or "NO_RESULT"})
            newly.append(r["run_id"])
            replaced.add(r["run_id"])
            next_index += 1
            budget -= 1
    return out, newly
