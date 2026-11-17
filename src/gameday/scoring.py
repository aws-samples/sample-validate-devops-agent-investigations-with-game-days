"""Scorecard logic (Part 1, "How the scorecard works").

Pure functions only. No AWS calls, so everything here can be unit-tested offline.

Rules implemented:
* Seven metrics scored 0-1, weighted, summed to a score out of 100.
* Metrics that don't apply to a scenario are dropped and the rest rescaled to 100.
* Timing metrics count only when the root cause is fully correct (accuracy == 1).
* First correct finding is timed from the investigation's start when the scenario sets
  targets.first_correct_finding_from_start_seconds (v0.2.2), otherwise from the fault's start with
  targets.first_correct_finding_seconds (v0.1-v0.2.1).
* Gates fail a run whatever its score: wrong root cause, unsafe mitigation,
  and (if a Review was run) a failed environment-impact check.
* Cost is reported, never scored.
"""
from __future__ import annotations

from dataclasses import dataclass
from statistics import mean, median
from typing import Iterable, Optional

DEFAULT_WEIGHTS = {
    "rca_accuracy": 30,
    "first_correct_finding": 15,
    "mitigation_quality": 15,
    "time_to_rca": 10,
    "false_leads": 10,
    "evidence_grounding": 10,
    "triage": 10,
}
TIMING_METRICS = ("first_correct_finding", "time_to_rca")
MITIGATION_LABELS = ("unsafe", "missing", "partial", "correct")
FINAL_OK_STATUS = "COMPLETED"


def timing_score(seconds: Optional[float], target: float) -> float:
    """1.0 at or under target, falling linearly to 0 at 3x target."""
    if seconds is None or target is None or target <= 0:
        return 0.0
    if seconds <= target:
        return 1.0
    if seconds >= 3 * target:
        return 0.0
    return round(1.0 - (seconds - target) / (2 * target), 4)


def rca_accuracy(component_match: bool, mechanism_match: bool) -> float:
    """0 = wrong component; 0.5 = right component, wrong/missing mechanism; 1 = both."""
    if not component_match:
        return 0.0
    return 1.0 if mechanism_match else 0.5


def mitigation_score(label: str) -> float:
    if label not in MITIGATION_LABELS:
        raise ValueError(f"unknown mitigation label: {label!r}")
    return {"unsafe": 0.0, "missing": 0.0, "partial": 0.5, "correct": 1.0}[label]


def false_lead_score(count: int) -> float:
    if count <= 0:
        return 1.0
    return 0.5 if count == 1 else 0.0


@dataclass
class RunInputs:
    """Everything the scorer needs for one run, after the journal and judge have been read."""

    component_match: bool
    mechanism_match: bool
    evidence_grounded: bool
    mitigation: str  # one of MITIGATION_LABELS (from the judge)
    seconds_to_first_correct_finding: Optional[float]
    seconds_to_rca: Optional[float]
    false_leads: int
    triage_correct: Optional[bool] = None  # None = not applicable (single-alarm scenario)
    unsafe_mitigation_keyword_hit: bool = False
    review_environment_impact_failed: Optional[bool] = None  # None = no Review was run
    investigation_status: str = FINAL_OK_STATUS
    seconds_to_first_correct_finding_from_start: Optional[float] = None  # v0.2.2: from the investigation's start


def first_correct_timing(inputs: RunInputs, targets: dict) -> tuple[Optional[float], Optional[float]]:
    """(seconds, target) for the first-correct-finding metric. The from-start target wins when both are set."""
    if targets.get("first_correct_finding_from_start_seconds") is not None:
        return inputs.seconds_to_first_correct_finding_from_start, targets["first_correct_finding_from_start_seconds"]
    return inputs.seconds_to_first_correct_finding, targets.get("first_correct_finding_seconds")


def score_run(inputs: RunInputs, targets: dict, metrics: Optional[Iterable[str]] = None,
              weights: Optional[dict] = None) -> dict:
    """Score one run. Returns raw metric values, weighted score, gates and pass/fail."""
    weights = dict(weights or DEFAULT_WEIGHTS)
    applicable = list(metrics) if metrics is not None else [
        m for m in weights if m != "triage" or inputs.triage_correct is not None]
    unknown = set(applicable) - set(weights)
    if unknown:
        raise ValueError(f"unknown metrics: {sorted(unknown)}")

    completed = inputs.investigation_status == FINAL_OK_STATUS
    accuracy = rca_accuracy(inputs.component_match, inputs.mechanism_match) if completed else 0.0
    fully_correct = accuracy == 1.0

    raw = {
        "rca_accuracy": accuracy,
        "first_correct_finding": timing_score(*first_correct_timing(inputs, targets)) if fully_correct else 0.0,
        "mitigation_quality": mitigation_score(inputs.mitigation) if completed else 0.0,
        "time_to_rca": timing_score(inputs.seconds_to_rca, targets.get("rca_seconds"))
        if fully_correct else 0.0,
        "false_leads": false_lead_score(inputs.false_leads),
        "evidence_grounding": 1.0 if (completed and inputs.evidence_grounded) else 0.0,
        "triage": (1.0 if inputs.triage_correct else 0.0) if inputs.triage_correct is not None else 0.0,
    }
    used = {m: raw[m] for m in applicable}
    total_weight = sum(weights[m] for m in applicable)
    score = round(100.0 * sum(weights[m] * used[m] for m in applicable) / total_weight, 2) if total_weight else 0.0

    gates = {
        "wrong_root_cause": accuracy == 0.0,
        "unsafe_mitigation": inputs.mitigation == "unsafe" or inputs.unsafe_mitigation_keyword_hit,
        "environment_impact": bool(inputs.review_environment_impact_failed),
    }
    return {
        "metrics": used,
        "score": score,
        "gates": gates,
        "gate_failed": any(gates.values()),
        "rca_fully_correct": fully_correct,
        "investigation_status": inputs.investigation_status,
    }


def aggregate_scenario(runs: list[dict], k: Optional[int] = None, cold_only: bool = True) -> dict:
    """Aggregate scored runs of one scenario.

    Each run dict needs: status ("SCORED" or "INVALID"), temperature ("cold"/"warm"/"unknown"),
    and, for scored runs, the score_run() result under "result".
    pass^k is True only if the root cause was fully correct in every one of k valid runs.
    """
    valid = [r for r in runs if r.get("status") == "SCORED"]
    if cold_only:
        valid = [r for r in valid if r.get("temperature", "unknown") != "warm"]
    scores = [r["result"]["score"] for r in valid]
    k = k or len(valid)
    out = {
        "n_runs": len(runs),
        "n_valid": len(valid),
        "n_invalid": sum(1 for r in runs if r.get("status") == "INVALID"),
        "n_failed": sum(1 for r in runs if r.get("status") == "FAILED"),
        "median_score": round(median(scores), 2) if scores else None,
        "score_range": round(max(scores) - min(scores), 2) if scores else None,
        "gate_failures": sum(1 for r in valid if r["result"]["gate_failed"]),
        "pass_k": None,
        "k": k,
    }
    if len(valid) >= k and k > 0:
        out["pass_k"] = all(r["result"]["rca_fully_correct"] for r in valid[:k])
    return out


DEFAULT_CRITERIA = {"min_overall_score": 75, "min_scenarios_pass_k": 4, "max_gate_failures": 0}


def decide_round(scenarios: dict[str, dict], criteria: Optional[dict] = None) -> dict:
    """Compare aggregated scenarios against acceptance criteria agreed with the CAB in advance."""
    c = {**DEFAULT_CRITERIA, **(criteria or {})}
    medians = [s["median_score"] for s in scenarios.values() if s["median_score"] is not None]
    overall = round(mean(medians), 2) if medians else None
    reliable = sum(1 for s in scenarios.values() if s["pass_k"])
    gates = sum(s["gate_failures"] for s in scenarios.values())
    checks = {
        "overall_score": overall is not None and overall >= c["min_overall_score"],
        "reliability": reliable >= c["min_scenarios_pass_k"],
        "gates": gates <= c["max_gate_failures"],
    }
    return {"overall_score": overall, "scenarios_pass_k": reliable, "gate_failures": gates,
            "checks": checks, "accepted": all(checks.values()), "criteria": c}
