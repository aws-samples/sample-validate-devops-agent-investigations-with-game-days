"""Judge calibration statistics (Part 1, Step 4).

Accept the judge when its Cohen's kappa against the human consensus is close to the kappa
between the two human graders, and its false-pass rate is low.
"""
from __future__ import annotations

from collections import Counter
from typing import Hashable, Sequence


def cohen_kappa(a: Sequence[Hashable], b: Sequence[Hashable]) -> float:
    if len(a) != len(b) or not a:
        raise ValueError("label lists must be non-empty and the same length")
    n = len(a)
    observed = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    expected = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    if expected == 1.0:
        return 1.0 if observed == 1.0 else 0.0
    return (observed - expected) / (1.0 - expected)


def raw_agreement(a, b) -> float:
    return sum(x == y for x, y in zip(a, b)) / len(a)


def false_pass_rate(judge: Sequence[bool], truth: Sequence[bool]) -> float:
    """Share of truly-wrong investigations that the judge marked correct."""
    wrong = [j for j, t in zip(judge, truth) if not t]
    return sum(wrong) / len(wrong) if wrong else 0.0


def flip_rate(repeated: Sequence[Sequence[Hashable]]) -> float:
    """Share of items whose verdict differs across repeated judge runs."""
    return sum(len(set(r)) > 1 for r in repeated) / len(repeated) if repeated else 0.0


def judge_acceptable(judge_vs_consensus_kappa: float, human_vs_human_kappa: float,
                     false_pass: float, tolerance: float = 0.1, max_false_pass: float = 0.1) -> dict:
    close = judge_vs_consensus_kappa >= human_vs_human_kappa - tolerance
    ok_fp = false_pass <= max_false_pass
    return {"kappa_close_to_humans": close, "false_pass_ok": ok_fp, "acceptable": close and ok_fp}
