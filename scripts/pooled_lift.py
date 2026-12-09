#!/usr/bin/env python3
"""Pool the learning lift across several cold/warm pairs of rounds (v0.2.10), from a per-run timings file.

learning_lift.py compares two rounds. With more than one pair, this script makes each pair and scenario its own group,
so a scenario is only ever compared with itself in the same pair, and it reports the same statistic as learning_lift.py
(gameday.lift.compare): the geometric mean, over groups, of the warm median divided by the cold median. The 95%
interval is a percentile bootstrap that resamples runs with replacement within each group, cold and warm separately,
and recomputes that statistic. Offline: reads one CSV and needs no AWS credentials.

  python scripts/pooled_lift.py --timings results-2026-11/timing-split-58-runs.csv

--timings    CSV with round, scenario_id, memory (off or on) and the measure columns in MEASURES. A round's pair is
             its name without a trailing -cold or -warm, so 2026Q4-r1-cold and 2026Q4-r1-warm are one pair.
--resamples  bootstrap resamples (default 20000). --seed: random seed (default 1). The posts use the defaults.
--out        optional JSON file for the result.
"""
import argparse
import csv
import json
import math
import os
import random
import re
import sys
from statistics import median

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from gameday import lift  # noqa: E402

# CSV column -> (gameday.lift metric name, label)
MEASURES = {
    "agent_seconds": ("investigation_seconds", "Agent-seconds per investigation"),
    "first_correct_from_investigation_start_s": ("seconds_to_first_correct_finding_from_start",
                                                 "Time to first correct finding, from the investigation's start"),
    "detect_seconds": ("detection_seconds", "Detection, from the fault to the investigation's start"),
}
MEMORY = {"off": "cold", "on": "warm"}


def pair_of(round_name: str) -> str:
    """2026Q4-r1-cold -> 2026Q4-r1."""
    return re.sub(r"-(cold|warm)$", "", round_name)


def load(path):
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    bad = sorted({r.get("memory") for r in rows} - set(MEMORY))
    if bad:
        raise ValueError(f"memory must be one of {sorted(MEMORY)}; found {bad}")
    return rows


def groups(rows, column):
    """{(pair, scenario): {"cold": [...], "warm": [...]}} in first-seen order, keeping positive values only (as
    gameday.lift does), and only groups that have both cold and warm runs."""
    out = {}
    for r in rows:
        value = r.get(column)
        if value in (None, "") or float(value) <= 0:
            continue
        g = out.setdefault((pair_of(r["round"]), r["scenario_id"]), {"cold": [], "warm": []})
        g[MEMORY[r["memory"]]].append(float(value))
    return {k: g for k, g in out.items() if g["cold"] and g["warm"]}


def statistic(grps) -> float:
    """Geometric mean over groups of median(warm) / median(cold), minus 1 (a fraction: -0.12 is 12% lower)."""
    logs = [math.log(median(g["warm"]) / median(g["cold"])) for g in grps.values()]
    return math.exp(sum(logs) / len(logs)) - 1


def bootstrap(grps, resamples=20000, seed=1, level=0.95):
    """Percentile interval for statistic(), resampling runs within each group. Returns (low, high) as fractions."""
    rng = random.Random(seed)
    stats = []
    for _ in range(resamples):
        stats.append(statistic({k: {"cold": [rng.choice(g["cold"]) for _ in g["cold"]],
                                    "warm": [rng.choice(g["warm"]) for _ in g["warm"]]} for k, g in grps.items()}))
    stats.sort()
    tail = (1 - level) / 2
    return stats[int(tail * resamples)], stats[int((1 - tail) * resamples) - 1]


def _runs(rows, column, metric, memory, pair=None):
    """Rows as gameday.lift run records; scenario_id carries the pair so lift.compare groups by pair and scenario."""
    out = []
    for r in rows:
        if r["memory"] != memory or (pair and pair_of(r["round"]) != pair) or r.get(column) in (None, ""):
            continue
        out.append({"status": "SCORED", "scenario_id": f"{pair_of(r['round'])}:{r['scenario_id']}",
                    metric: float(r[column])})
    return out


def pooled(rows, resamples=20000, seed=1):
    pairs = sorted({pair_of(r["round"]) for r in rows})
    result = {"pairs": pairs, "resamples": resamples, "seed": seed, "measures": {}}
    for column, (metric, label) in MEASURES.items():
        both = lift.compare(_runs(rows, column, metric, "off"), _runs(rows, column, metric, "on"), (metric,))
        m = both["metrics"][metric]
        low, high = bootstrap(groups(rows, column), resamples, seed)
        per_pair = {}
        for p in pairs:
            one = lift.compare(_runs(rows, column, metric, "off", p), _runs(rows, column, metric, "on", p), (metric,))
            per_pair[p] = one["metrics"][metric].get("overall_change_pct")
        result["measures"][column] = {
            "label": label, "overall_change_pct": m["overall_change_pct"], "groups_lower": m["scenarios_lower"],
            "groups": m["scenarios_compared"], "ci95_pct": [round(low * 100, 1), round(high * 100, 1)],
            "per_pair_change_pct": per_pair}
    return result


def report(result):
    lines = [f"Pooled learning lift, warm vs cold, over pairs {', '.join(result['pairs'])} "
             f"(geometric mean of per-group median ratios; bootstrap {result['resamples']} resamples, "
             f"seed {result['seed']})", ""]
    for m in result["measures"].values():
        lo, hi = m["ci95_pct"]
        pairs = ", ".join(f"{p} {v:+.1f}%" for p, v in m["per_pair_change_pct"].items())
        lines.append(f"{m['label']}: {m['overall_change_pct']:+.1f}% (95% interval {lo:+.1f}% to {hi:+.1f}%), "
                     f"lower in {m['groups_lower']} of {m['groups']} groups; per pair: {pairs}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Pool the learning lift across cold/warm pairs of rounds.")
    ap.add_argument("--timings", required=True)
    ap.add_argument("--resamples", type=int, default=20000)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    result = pooled(load(a.timings), a.resamples, a.seed)
    print(report(result))
    if a.out:
        with open(a.out, "w") as f:
            json.dump(result, f, indent=2)
    return result


if __name__ == "__main__":
    main()
