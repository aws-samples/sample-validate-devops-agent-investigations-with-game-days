#!/usr/bin/env python3
"""Compare time and cost between two rounds (gameday.lift), from exported results.

SummarizeRound does this itself from v0.2.1 on, when the round input names a baseline_round. Use this
script for rounds summarized before v0.2.1, or to compare re-scored results.

  python scripts/learning_lift.py --runs results/rescore-v0.2.1.json --cost results/cost-backfill.csv \
      --baseline 2026Q4-r1-cold --current 2026Q4-r1-warm --out results/learning-lift-r1.json

--runs   a rejudge.py --out file (its "runs" list), a Runs table export (aws dynamodb scan --output json),
         or a JSON list of RESULT records. Repeatable: when a run appears in more than one file, the first
         file listed wins. To compare a new round with the November ones, list the re-scored file first:
           --runs results/rescore-v0.2.1.json --runs results/runs-table.json
--cost   optional CSV with round, scenario_id, run_index, investigation_seconds[, investigation_cost_usd]
         (scripts/backfill_cost.py writes one). Repeatable: the first file wins for a run listed twice.
         Values in --runs win when both have them, unless you add --cost-wins.
--cost-wins
         use the --cost values even where --runs has cost too. Use it to compare rounds whose recorded
         cost came from different methods: backfill every round and let the backfill decide. Round
         2026Q4-r2-cold needs it: FinishRun recorded its s03 runs at 1-2 agent-seconds, because a failover
         recovers so fast that FinishRun measured before the investigation's agent time was published.
"""
import argparse
import csv
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from gameday import lift  # noqa: E402


def _ddb(v):
    """Plain value from DynamoDB JSON ({"S": ...}, {"N": ...}, {"M": ...}, ...)."""
    if not isinstance(v, dict) or len(v) != 1:
        return v
    (t, x), = v.items()
    return {"S": lambda: x, "N": lambda: float(x), "BOOL": lambda: x, "NULL": lambda: None,
            "M": lambda: {k: _ddb(y) for k, y in x.items()}, "L": lambda: [_ddb(y) for y in x]}.get(t, lambda: x)()


def _read(path):
    """RESULT records from one file, each with run_id set."""
    data = json.load(open(path))
    if isinstance(data, dict) and "Items" in data:  # Runs table export
        runs = [r for r in (_ddb({"M": i}) for i in data["Items"]) if r.get("sk") == "RESULT"]
    elif isinstance(data, dict):
        runs = data["runs"]
    else:
        runs = data
    for r in runs:
        if not r.get("run_id") and str(r.get("pk", "")).startswith("RUN#"):
            r["run_id"] = r["pk"].split("#", 1)[1]
    return runs


def load_costs(paths) -> dict:
    """Cost rows keyed by (round, scenario_id, run_index). The first file wins for a run listed twice."""
    if not paths:
        return {}
    if isinstance(paths, str):
        paths = [paths]
    cost = {}
    for path in paths:
        for row in csv.DictReader(open(path)):
            cost.setdefault((row["round"], row["scenario_id"], int(float(row["run_index"]))), row)
    return cost


def load_runs(paths, cost_path=None, cost_wins=False):
    if isinstance(paths, str):
        paths = [paths]
    runs, seen = [], set()
    for path in paths:  # first file wins for a run that appears twice
        for r in _read(path):
            key = r.get("run_id") or id(r)
            if key not in seen:
                seen.add(key)
                runs.append(r)
    cost = load_costs(cost_path)
    out = []
    for r in runs:
        key = (r.get("round"), r.get("scenario_id"), int(float(r.get("run_index") or 0)))
        c = cost.get(key, {})
        row = {**lift.run_summary(r), "round": r.get("round"), "cost_source": None}
        for k in ("investigation_seconds", "investigation_cost_usd"):
            if c.get(k) not in (None, "") and (cost_wins or row.get(k) is None):
                row[k] = float(c[k])
                row["cost_source"] = "cost file"
        if row["cost_source"] is None and row.get("investigation_seconds") is not None:
            row["cost_source"] = "runs"
        if row.get("seconds_to_rca") is None and r.get("investigation_end_epoch") and r.get("t0_epoch"):
            row["seconds_to_rca"] = float(r["investigation_end_epoch"]) - float(r["t0_epoch"])
        out.append(row)
    return out


LABELS = {"investigation_seconds": "Agent-seconds per investigation",
          "seconds_to_first_correct_finding_from_start": "Seconds to first correct finding, from the investigation's start",
          "seconds_to_first_correct_finding": "Seconds to first correct finding, from the fault's start",
          "seconds_to_rca": "Seconds to root cause (investigation end)",
          "detection_seconds": "Detection: fault start to investigation start (memory can't change this)"}


def report(result, baseline, current):
    lines = [f"Learning lift: {current} compared with {baseline} (lower is better)", ""]
    for metric, m in result["metrics"].items():
        if not m.get("scenarios_compared"):
            lines.append(f"{LABELS.get(metric, metric)}: no scenarios to compare")
            continue
        t = m.get("test") or {}
        lines.append(f"{LABELS.get(metric, metric)}: {m['overall_change_pct']:+.1f}% overall, lower in "
                     f"{m['scenarios_lower']} of {m['scenarios_compared']} scenarios, one-sided p = "
                     f"{t.get('p_one_sided_lower')}, two-sided p = {t.get('p_two_sided')} ({t.get('method')})")
        for s, p in m["per_scenario"].items():
            lines.append(f"  {s:28s} {p['median_baseline']:8.1f} -> {p['median_current']:8.1f}  "
                         f"{p['change_pct']:+6.1f}%  (n {p['n_baseline']}/{p['n_current']})")
        lines.append("")
    lines += ["Caveats:"] + [f"  - {c}" for c in result["caveats"]]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--runs", required=True, action="append", help="repeatable; first file wins")
    ap.add_argument("--cost", action="append", help="repeatable; first file wins")
    ap.add_argument("--cost-wins", action="store_true", help="--cost values override cost in --runs")
    ap.add_argument("--baseline", required=True, help="baseline round id")
    ap.add_argument("--current", required=True, help="round to compare with the baseline")
    ap.add_argument("--out", help="write the full comparison as JSON")
    a = ap.parse_args(argv)
    runs = load_runs(a.runs, a.cost, cost_wins=a.cost_wins)
    base = [r for r in runs if r["round"] == a.baseline]
    cur = [r for r in runs if r["round"] == a.current]
    if not base or not cur:
        ap.error(f"no runs for {a.baseline if not base else a.current}")
    for name, rs in ((a.baseline, base), (a.current, cur)):
        src = {s: sum(1 for r in rs if r.get("cost_source") == s) for s in ("cost file", "runs", None)}
        print(f"{name}: agent-seconds from the cost file for {src['cost file']} runs, from --runs for {src['runs']}, "
              f"missing for {src[None]}", file=sys.stderr)
    result = {"baseline_round": a.baseline, "current_round": a.current, **lift.compare(base, cur)}
    if a.out:
        with open(a.out, "w") as f:
            json.dump(result, f, indent=1)
    print(report(result, a.baseline, a.current))
    return result


if __name__ == "__main__":
    main()
