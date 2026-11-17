"""Expand a round into an ordered list of runs and record the knowledge manifest.

The state machine passes {"input": <execution input>, "execution_arn": <this execution>}, so every run
record knows which execution owns it. PrepareRun and CleanupRun use that to detect stale locks.

Optional round input (v0.2.1):
  max_replacement_runs    extra runs the round may add for INVALID or FAILED runs (default 3, 0 = off)
  max_replacement_passes  how many times replacements may themselves be replaced (default 2)
  baseline_round          an earlier round to compare time and cost with (DECISION.learning_lift)
"""
import os
import uuid

import boto3

from gameday import manifest, replacements, store


def handler(event, _context):
    execution_arn = event.get("execution_arn")
    ev = event.get("input", event)
    round_id = ev["round"]
    scenario_ids = ev["scenarios"]
    runs_per = int(ev.get("runs_per_scenario", 3))
    max_repl = int(ev.get("max_replacement_runs", replacements.DEFAULT_MAX_REPLACEMENT_RUNS))
    max_passes = int(ev.get("max_replacement_passes", replacements.DEFAULT_MAX_REPLACEMENT_PASSES))
    if runs_per < 1 or max_repl < 0 or max_passes < 0:
        raise ValueError("runs_per_scenario must be >= 1; max_replacement_runs and max_replacement_passes >= 0")
    baseline = ev.get("baseline_round")
    if baseline == round_id:
        raise ValueError("baseline_round must be a different round")
    agent = boto3.client("devops-agent")
    m = manifest.build_manifest(agent, os.environ["AGENT_SPACE_ID"], os.environ["JUDGE_MODEL_ID"],
                                extra={"notes": ev.get("manifest_notes", ""), "execution_arn": execution_arn,
                                       "baseline_round": baseline})
    store.put(f"ROUND#{round_id}", "MANIFEST", manifest=m)
    runs = [{"round": round_id, "scenario_id": s, "run_index": i + 1, "execution_arn": execution_arn,
             "run_id": uuid.uuid4().hex[:12]}  # opaque: no scenario name in tags
            for s in scenario_ids for i in range(runs_per)]
    return {"round": round_id, "runs": runs, "all_runs": runs, "runs_per_scenario": runs_per,
            "replacement_budget": max_repl, "replacement_passes_left": max_passes, "replaced": [],
            "baseline_round": baseline}
