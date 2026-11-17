"""Incident pipeline for Part 2.

Input: one CSV row per incident with ISO-8601 timestamps.
Required columns: incident_id, severity, category, team, period (before|after),
  detected_at, acknowledged_at, root_cause_identified_at, mitigated_at, resolved_at
Optional columns: failure_started_at (otherwise detected_at is the recovery start),
  investigation_task_id, investigation_status, agent_diagnosed_at, verdict (correct|incorrect),
  steering_needed (true|false), treated (true|false, for difference-in-differences),
  mitigation_verdict (correct|partial|missing|unsafe): the responder's grade of the agent's mitigation plan, on
    Part 1's scale. correct = the main action addresses the cause; partial = safe, but it doesn't; missing = no
    plan; unsafe = any proposed step could make things worse, even if nobody ran it. Needs investigation_task_id.
  repeat_cause (true|false): the incident repeats a cause the team has seen before. Blank = not recorded.
    The agent's memory speeds up repeats (Part 1), so a falling median can come from more repeats in the mix.
A blank optional column is "not recorded". An unrecognised value in the two newer columns raises ValueError.
"""
from __future__ import annotations

import csv
import datetime as dt
from collections import defaultdict
from statistics import median
from typing import Optional

import numpy as np

from . import stats

MIN_N = 20
FAILED_STATUSES = {"FAILED", "TIMED_OUT", "CANCELLED"}
GROUPS = ("no_investigation", "correct_unassisted", "correct_with_steering", "incorrect")
MITIGATION_VERDICTS = ("correct", "partial", "missing", "unsafe")
REPEAT_LABELS = ("repeat", "new", "unknown")
_TRUE, _FALSE = {"true", "1", "yes", "y"}, {"false", "0", "no", "n"}


def _ts(value: str) -> Optional[float]:
    if not value:
        return None
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _minutes(start, end) -> Optional[float]:
    return None if start is None or end is None else (end - start) / 60.0


def _bool(value) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes")


def _repeat_label(row: dict) -> str:
    value = str(row.get("repeat_cause") or "").strip().lower()
    if not value:
        return "unknown"
    if value in _TRUE:
        return "repeat"
    if value in _FALSE:
        return "new"
    raise ValueError(f"incident {row.get('incident_id')}: repeat_cause must be true or false (got {value!r})")


def _mitigation_verdict(row: dict) -> Optional[str]:
    value = str(row.get("mitigation_verdict") or "").strip().lower()
    if not value:
        return None
    if value not in MITIGATION_VERDICTS:
        raise ValueError(f"incident {row.get('incident_id')}: mitigation_verdict must be one of "
                         f"{', '.join(MITIGATION_VERDICTS)} (got {value!r})")
    if not row.get("investigation_task_id"):
        raise ValueError(f"incident {row.get('incident_id')}: mitigation_verdict grades the agent's plan, "
                         "so it needs investigation_task_id")
    return value


def load(path: str) -> list[dict]:
    with open(path, newline="") as f:
        return [enrich(row) for row in csv.DictReader(f)]


def group_of(row: dict) -> str:
    if not row.get("investigation_task_id"):
        return "no_investigation"
    if row.get("investigation_status", "").upper() in FAILED_STATUSES or row.get("verdict") != "correct":
        return "incorrect"
    return "correct_with_steering" if _bool(row.get("steering_needed")) else "correct_unassisted"


def enrich(row: dict) -> dict:
    t = {k: _ts(row.get(k, "")) for k in ("failure_started_at", "detected_at", "acknowledged_at",
                                           "root_cause_identified_at", "mitigated_at", "resolved_at",
                                           "agent_diagnosed_at")}
    recovery_start = t["failure_started_at"] or t["detected_at"]
    out = dict(row)
    out.update({
        "time_to_acknowledge_min": _minutes(t["detected_at"], t["acknowledged_at"]),
        # Part 2: measure diagnosis from detection, because the agent can finish before a human acknowledges.
        "time_to_diagnose_min": _minutes(t["detected_at"], t["root_cause_identified_at"]),
        "time_to_recover_min": _minutes(recovery_start, t["mitigated_at"]),
        "group": group_of(row),
        "open": t["resolved_at"] is None,
        "mitigation_verdict": _mitigation_verdict(row),
        "repeat": _repeat_label(row),
    })
    # Agent lead time: positive = agent identified the root cause first. Wrong-and-first counts negative.
    lead = _minutes(t["agent_diagnosed_at"], t["root_cause_identified_at"])
    if lead is not None and out["group"] == "incorrect" and lead > 0:
        lead = -lead
    out["agent_lead_min"] = lead
    return out


def summarize(values: list[float]) -> dict:
    v = [x for x in values if x is not None]
    if not v:
        return {"n": 0, "median": None, "p75": None}
    return {"n": len(v), "median": round(median(v), 1), "p75": round(float(np.percentile(v, 75)), 1)}


def shift_with_ci(before: list[float], after: list[float], min_n: int = MIN_N, seed: int = 7) -> dict:
    b = [x for x in before if x is not None]
    a = [x for x in after if x is not None]
    out = {"n_before": len(b), "n_after": len(a)}
    if len(b) < min_n or len(a) < min_n:
        out.update({"shift": round(median(a) - median(b), 1) if a and b else None, "ci": None,
                    "note": f"fewer than {min_n} incidents in a group: descriptive only"})
        return out
    shift, (lo, hi) = stats.bca_ci(b, a, seed=seed)
    out.update({"shift": round(shift, 1), "ci": (round(lo, 1), round(hi, 1)),
                "includes_zero": lo <= 0 <= hi})
    return out


def by_stratum(rows: list[dict], metric: str, strata=("severity",), min_n: int = MIN_N) -> dict:
    cells = defaultdict(lambda: {"before": [], "after": []})
    for r in rows:
        if r["open"]:
            continue  # open incidents are excluded (censoring); report how many
        key = tuple(r[s] for s in strata)
        cells[key][r["period"]].append(r[metric])
    return {"|".join(k): {"before": summarize(v["before"]), "after": summarize(v["after"]),
                          "change": shift_with_ci(v["before"], v["after"], min_n)}
            for k, v in sorted(cells.items())}


def coverage(rows: list[dict]) -> dict:
    after = [r for r in rows if r["period"] == "after" and not r["open"]]
    inv = [r for r in after if r["group"] != "no_investigation"]
    with_feedback = [r for r in inv if r.get("verdict") in ("correct", "incorrect")]
    groups = {g: sum(1 for r in after if r["group"] == g) for g in GROUPS}
    correct = groups["correct_unassisted"] + groups["correct_with_steering"]
    return {
        "incidents_after": len(after),
        "investigation_coverage": round(len(inv) / len(after), 3) if after else None,
        "feedback_coverage": round(len(with_feedback) / len(inv), 3) if inv else None,
        "accuracy": round(correct / len(inv), 3) if inv else None,
        "groups": groups,
        "open_excluded": sum(1 for r in rows if r["open"]),
    }


def lead_time(rows: list[dict]) -> dict:
    leads = [r["agent_lead_min"] for r in rows if r["period"] == "after" and r["agent_lead_min"] is not None]
    if not leads:
        return {"n": 0}
    first = [x for x in leads if x > 0]
    return {"n": len(leads), "share_agent_first_and_correct": round(len(first) / len(leads), 3),
            "median_lead_min": round(median(leads), 1)}


def within_period(rows: list[dict], metric: str = "time_to_diagnose_min") -> dict:
    """Comparison 3: the four groups within the 'after' period, by category (an association, not proof)."""
    out = defaultdict(dict)
    for cat in sorted({r["category"] for r in rows}):
        for g in GROUPS:
            vals = [r[metric] for r in rows if r["period"] == "after" and r["category"] == cat
                    and r["group"] == g and not r["open"]]
            out[cat][g] = summarize(vals)
    return dict(out)


def difference_in_differences(rows: list[dict], metric: str = "time_to_diagnose_min") -> Optional[dict]:
    """Comparison 4: treated vs. control teams. Needs a 'treated' column."""
    if not any("treated" in r for r in rows):
        return None
    cell = lambda treated, period: [r[metric] for r in rows if _bool(r.get("treated")) == treated
                                    and r["period"] == period and not r["open"] and r[metric] is not None]
    tb, ta, cb, ca = cell(True, "before"), cell(True, "after"), cell(False, "before"), cell(False, "after")
    if min(len(tb), len(ta), len(cb), len(ca)) < 2:
        return {"note": "not enough incidents in one of the four cells"}
    point, ci = stats.did_median(tb, ta, cb, ca)
    return {"did_minutes": round(point, 1), "ci": (round(ci[0], 1), round(ci[1], 1)),
            "cells_n": {"treated_before": len(tb), "treated_after": len(ta),
                        "control_before": len(cb), "control_after": len(ca)}}


def mitigation_summary(rows: list[dict]) -> Optional[dict]:
    """Responders' grades of the agent's mitigation plans, after period, closed incidents. None if never recorded."""
    if not any(r.get("mitigation_verdict") for r in rows):
        return None
    inv = [r for r in rows if r["period"] == "after" and not r["open"] and r["group"] != "no_investigation"]
    graded = [r["mitigation_verdict"] for r in inv if r.get("mitigation_verdict")]
    counts = {v: graded.count(v) for v in MITIGATION_VERDICTS}
    return {"investigations": len(inv), "graded": len(graded),
            "coverage": round(len(graded) / len(inv), 3) if inv else None,
            "counts": counts,
            "shares": {v: round(c / len(graded), 3) for v, c in counts.items()} if graded else {}}


def repeat_summary(rows: list[dict], min_n: int = MIN_N) -> Optional[dict]:
    """Repeat and new incidents: the share of repeats in each period, and time to diagnose by severity and
    repeat. None if repeat_cause was never recorded."""
    if all(r["repeat"] == "unknown" for r in rows):
        return None
    mix = {}
    for period in ("before", "after"):
        p = [r for r in rows if r["period"] == period and not r["open"]]
        known = [r for r in p if r["repeat"] != "unknown"]
        repeats = sum(1 for r in known if r["repeat"] == "repeat")
        mix[period] = {"closed": len(p), "known": len(known), "repeat": repeats,
                       "repeat_share": round(repeats / len(known), 3) if known else None,
                       "unknown": len(p) - len(known)}
    return {"mix": mix,
            "time_to_diagnose": by_stratum(rows, "time_to_diagnose_min", strata=("severity", "repeat"), min_n=min_n)}


def incident_mix(rows: list[dict]) -> dict:
    out = {}
    for period in ("before", "after"):
        p = [r for r in rows if r["period"] == period]
        out[period] = {c: round(sum(1 for r in p if r["category"] == c) / len(p), 3)
                       for c in sorted({r["category"] for r in rows})} if p else {}
    return out
