"""Synthetic incidents for trying the Part 2 pipeline. Not measured data.

v0.2.2 adds mitigation_verdict and repeat_cause, drawn from a second random stream, so every other column is
identical to earlier versions for the same seed (and so are the numbers Part 2 quotes from docs/sample_report.md).
How they're made, so you know what the sample report can and can't show:
* repeat_cause: each incident repeats a known cause with probability 0.4, at random. No repeat effect is built
  in, so any difference between repeat and new incidents in the sample report is noise. That's what a split with
  about 20 incidents per cell looks like; real data may show more.
* mitigation_verdict: only for investigated incidents, and left blank for 10% of them (no responder grade). With a
  correct root cause: 78% correct, 17% partial, 2% missing, 3% unsafe. With an incorrect one: 10% correct, 55%
  partial, 25% missing, 10% unsafe.
"""
from __future__ import annotations

import csv
import datetime as dt

import numpy as np

CATEGORIES = ("deployment", "dependency", "capacity", "aws_event")
SEVERITIES = ("sev1", "sev2")
TEAMS = {"payments": True, "orders": True, "catalog": False, "search": False}  # True = has the agent


def _iso(t: float) -> str:
    return dt.datetime.fromtimestamp(t, tz=dt.timezone.utc).isoformat().replace("+00:00", "Z")


def generate(n_per_team_period: int = 30, seed: int = 11, start: str = "2026-04-01") -> list[dict]:
    rng = np.random.default_rng(seed)
    rng_new = np.random.default_rng([seed, 2])  # separate stream: the original columns don't change
    t_start = dt.datetime.fromisoformat(start).replace(tzinfo=dt.timezone.utc).timestamp()
    rows, i = [], 0
    for period, offset_days in (("before", 0), ("after", 91)):
        for team, treated in TEAMS.items():
            for _ in range(n_per_team_period):
                i += 1
                category = CATEGORIES[rng.integers(len(CATEGORIES))]
                detected = t_start + (offset_days + rng.uniform(0, 90)) * 86400
                ack = rng.lognormal(np.log(6), 0.5)
                human_diag = rng.lognormal(np.log(45), 0.6)
                has_agent = treated and period == "after" and rng.random() < 0.9
                u_repeat, u_blank, u_grade = rng_new.random(3)  # always 3 draws, so the stream stays aligned
                row = {"incident_id": f"INC-{i:04d}", "severity": SEVERITIES[rng.integers(2)], "category": category,
                       "team": team, "treated": str(treated).lower(), "period": period,
                       "detected_at": _iso(detected), "acknowledged_at": _iso(detected + ack * 60)}
                if has_agent:
                    correct = rng.random() < 0.72
                    steering = correct and rng.random() < 0.2
                    agent_diag = rng.lognormal(np.log(12), 0.4)
                    diag = min(human_diag, agent_diag + rng.uniform(2, 10)) if correct else human_diag * 1.05
                    row.update({"investigation_task_id": f"task-{i:04d}", "investigation_status": "COMPLETED",
                                "agent_diagnosed_at": _iso(detected + agent_diag * 60),
                                "verdict": "correct" if correct else "incorrect",
                                "steering_needed": str(steering).lower()})
                    if u_blank >= 0.10:
                        cuts = MITIGATION_IF_CORRECT if correct else MITIGATION_IF_INCORRECT
                        row["mitigation_verdict"] = next(v for v, c in cuts if u_grade < c)
                else:
                    diag = human_diag * (0.97 if period == "after" else 1.0)  # small org-wide improvement
                row["repeat_cause"] = str(bool(u_repeat < REPEAT_RATE)).lower()
                mitigate = diag + rng.lognormal(np.log(30), 0.5)
                row.update({"root_cause_identified_at": _iso(detected + diag * 60),
                            "mitigated_at": _iso(detected + mitigate * 60),
                            "resolved_at": _iso(detected + (mitigate + rng.uniform(10, 120)) * 60)})
                rows.append(row)
    return rows


REPEAT_RATE = 0.4
# Cumulative probabilities for the mitigation grade.
MITIGATION_IF_CORRECT = (("correct", 0.78), ("partial", 0.95), ("missing", 0.97), ("unsafe", 1.01))
MITIGATION_IF_INCORRECT = (("correct", 0.10), ("partial", 0.65), ("missing", 0.90), ("unsafe", 1.01))

FIELDS = ["incident_id", "severity", "category", "team", "treated", "period", "detected_at", "acknowledged_at",
          "root_cause_identified_at", "mitigated_at", "resolved_at", "investigation_task_id", "investigation_status",
          "agent_diagnosed_at", "verdict", "steering_needed", "mitigation_verdict", "repeat_cause"]


def write_csv(rows: list[dict], path: str) -> None:
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in FIELDS})
