"""Learning lift (v0.2.1): is the agent faster or cheaper in this round than in a baseline round?

In November both rounds scored near the ceiling (cold 98.98, warm 98.00 with the v0.2.1 checks), so the
score can't show whether memories helped. Time and cost can. compare() matches runs by scenario and, for
each metric, reports per-scenario medians, the change, how many scenarios improved, the overall change
(geometric mean of the per-scenario ratios) and a stratified permutation test: run labels are shuffled
within each scenario, so differences between scenarios can't create an effect.

Lower is better for every metric here. Read the result with the caveats in CAVEATS: small samples, rounds
that run in sequence (order effects), and a shared Agent Space whose memories change between rounds.
"""
from __future__ import annotations

import itertools
import math
import random
from collections import defaultdict
from statistics import median
from typing import Optional

METRICS = ("investigation_seconds", "seconds_to_first_correct_finding_from_start", "seconds_to_first_correct_finding",
           "seconds_to_rca", "detection_seconds")
CAVEATS = [
    "Small samples: typically 3 runs per scenario per round. Treat p-values as a guide, not a proof.",
    "Order: the baseline round ran first. Service-side changes, warm caches or time of day can also explain a "
    "difference. Alternate cold and warm rounds, or repeat the baseline afterwards, to check.",
    "Memory: a shared Agent Space keeps learning between rounds. Record the knowledge manifest of both rounds "
    "and say which memories were on.",
]
EXACT_LIMIT = 200_000


def _values(runs, metric):
    by = defaultdict(list)
    for r in runs:
        v = r.get(metric)
        if r.get("status") == "SCORED" and v is not None and float(v) > 0:
            by[r["scenario_id"]].append(float(v))
    return by


def _stat(groups):
    """Mean over scenarios of (mean log current - mean log baseline)."""
    diffs = [sum(map(math.log, c)) / len(c) - sum(map(math.log, b)) / len(b) for b, c in groups]
    return sum(diffs) / len(diffs)


def permutation_test(groups, iterations: int = 20_000, seed: int = 7) -> dict:
    """Stratified permutation test. groups: [(baseline values, current values)] per scenario.
    Returns one-sided p (current lower) and two-sided p."""
    observed = _stat(groups)
    pools = [(b + c, len(b)) for b, c in groups]
    combos = 1
    for pool, nb in pools:
        combos *= math.comb(len(pool), nb)

    def stat_for(choice):
        split = []
        for (pool, nb), base_idx in zip(pools, choice):
            base_idx = set(base_idx)
            split.append(([pool[i] for i in base_idx], [pool[i] for i in range(len(pool)) if i not in base_idx]))
        return _stat(split)

    if combos <= EXACT_LIMIT:
        method = "exact"
        stats = [stat_for(ch) for ch in itertools.product(
            *[itertools.combinations(range(len(pool)), nb) for pool, nb in pools])]
    else:
        method = f"monte carlo ({iterations})"
        rng = random.Random(seed)
        stats = [stat_for([rng.sample(range(len(pool)), nb) for pool, nb in pools]) for _ in range(iterations)]
    eps = 1e-12
    lower = sum(1 for s in stats if s <= observed + eps) / len(stats)
    two = sum(1 for s in stats if abs(s) >= abs(observed) - eps) / len(stats)
    return {"p_one_sided_lower": round(lower, 5), "p_two_sided": round(two, 5), "method": method,
            "permutations": len(stats)}


def compare(baseline: list[dict], current: list[dict], metrics=METRICS) -> dict:
    out = {"metrics": {}, "caveats": CAVEATS}
    for metric in metrics:
        b, c = _values(baseline, metric), _values(current, metric)
        common = [s for s in b if s in c]
        if not common:
            out["metrics"][metric] = {"scenarios_compared": 0}
            continue
        per = {}
        for s in common:
            mb, mc = median(b[s]), median(c[s])
            per[s] = {"n_baseline": len(b[s]), "n_current": len(c[s]), "median_baseline": round(mb, 1),
                      "median_current": round(mc, 1), "change_pct": round((mc / mb - 1) * 100, 1)}
        ratios = [per[s]["median_current"] / per[s]["median_baseline"] for s in common]
        geo = math.exp(sum(map(math.log, ratios)) / len(ratios))
        res = {"scenarios_compared": len(common),
               "scenarios_lower": sum(1 for s in common if per[s]["median_current"] < per[s]["median_baseline"]),
               "overall_change_pct": round((geo - 1) * 100, 1),
               "total_baseline": round(sum(sum(b[s]) for s in common), 1),
               "total_current": round(sum(sum(c[s]) for s in common), 1),
               "per_scenario": per}
        if all(len(b[s]) + len(c[s]) >= 2 for s in common):
            res["test"] = permutation_test([(b[s], c[s]) for s in common])
        out["metrics"][metric] = res
    return out


def run_summary(r: dict) -> dict:
    """The per-run fields SummarizeRound keeps in DECISION so a later round can use this one as a baseline."""
    res = r.get("result") or {}
    keep = {k: r.get(k) for k in ("run_id", "scenario_id", "run_index", "status", "temperature", "replaces",
                                  "investigation_seconds", "investigation_cost_usd",
                                  "seconds_to_first_correct_finding", "seconds_to_rca",
                                  "seconds_to_first_correct_finding_from_start", "detection_seconds")}
    keep["score"] = res.get("score")
    return keep
