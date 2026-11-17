"""Deterministic checks against the ground-truth file.

These are heuristics. Calibrate them in round 1 against human graders, as Part 1 describes.

Text matching (v0.2.1):
* Case, hyphens and underscores are folded, so "network-latency", "network_latency" and "Network latency"
  all match the keyword "network latency".
* A term preceded or followed by a negation cue ("ruled out", "is normal", "do not") is not counted as an
  assertion, so "database CPU is normal" isn't a false lead and "do not restart the database" isn't an
  unsafe mitigation.

Structured findings (v0.2.1): DevOps Agent writes each finding as JSON with a finding_type (hypothesis, cause
or root_cause) and, for resolved hypotheses, a resolution (ruled_out or ruled_in_as_cause). The checks use
these fields when they're present and fall back to text matching when they aren't:
* A false lead is a wrong-but-plausible cause the agent *concluded*: a root_cause finding, or one resolved
  ruled_in_as_cause, whose title names a wrong_but_plausible term. Checking a wrong cause and ruling it out is
  thoroughness, not a false lead. v0.2 counted it as one, which cost every s05 run points for ruling out
  reporting-worker. Ruled-out alternatives are reported separately and not scored.
* A finding the agent ruled out can't be its first correct finding.

Explained side effects (v0.2.2): a scenario can list effects of the injected fault on other components
(ground_truth.explained_side_effects). A concluded finding whose title names a wrong-but-plausible term is
not a false lead when the title also names one of these effects, component and mechanism, because the
agent attributed the effect to its real cause. In s05 the experiment really does stress reporting-worker's
CPU to set off the distracting alarm, and both "false leads" in the 16-17 November rounds said exactly
that. "reporting-worker CPU saturation slows orders-api" still counts, because it names no injected fault.
"""
from __future__ import annotations

import json
import re
from typing import Iterable, Optional

NEGATION_BEFORE = ("not ", "no ", "ruled out", "rule out", "rules out", "isn't", "is not", "wasn't",
                   "was not", "unlikely", "do not", "don't", "avoid", "never", "without", "rather than",
                   "instead of", "excluded")
NEGATION_AFTER = ("is normal", "was normal", "are normal", "is healthy", "was healthy", "are healthy",
                  "is not", "was not", "within normal", "ruled out", "not the cause", "not involved",
                  "unaffected", "remained stable", "is stable", "was stable")
WINDOW_BEFORE, WINDOW_AFTER = 50, 40

CONCLUDED_TYPES = {"root_cause"}
CONCLUDED_RESOLUTIONS = {"ruled_in_as_cause"}
RULED_OUT = "ruled_out"


def normalize(text) -> str:
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False)
    return re.sub(r"\s+", " ", text).lower()


def fold(text) -> str:
    """normalize(), then treat hyphens and underscores as spaces."""
    return re.sub(r"\s+", " ", re.sub(r"[-_]+", " ", normalize(text))).strip()


def mentions_any(text: str, terms: Iterable[str]) -> bool:
    t = fold(text)
    return any(fold(term) in t for term in terms)


def _negated(t: str, start: int, end: int) -> bool:
    before = t[max(0, start - WINDOW_BEFORE):start]
    after = t[end:end + WINDOW_AFTER]
    return any(c in before for c in NEGATION_BEFORE) or any(c in after for c in NEGATION_AFTER)


def asserts_any(text: str, terms: Iterable[str]) -> bool:
    """True if any term appears at least once without a nearby negation cue."""
    t = fold(text)
    for term in terms:
        term = fold(term)
        if not term:
            continue
        for m in re.finditer(re.escape(term), t):
            if not _negated(t, m.start(), m.end()):
                return True
    return False


def parse_finding(record: dict) -> Optional[dict]:
    """The structured fields of a finding record, or None if its content isn't the structured JSON form."""
    content = record.get("content", "")
    if isinstance(content, str):
        s = content.strip()
        if not s.startswith("{"):
            return None
        try:
            content = json.loads(s)
        except ValueError:
            return None
    if not isinstance(content, dict) or "finding_type" not in content:
        return None
    return content


def _label(finding: dict) -> str:
    return " ".join(str(finding.get(k) or "") for k in ("title", "id"))


def first_correct_finding(records: list[dict], truth: dict, t0_epoch: float,
                          created_epoch) -> Optional[float]:
    """Seconds from fault start to the first observation or finding naming the component AND the mechanism.
    Findings the agent ruled out are skipped."""
    comps, mechs = truth["component_terms"], truth["mechanism_keywords"]
    for r in records:
        if r.get("recordType") not in ("observation", "finding"):
            continue
        if r.get("recordType") == "finding":
            f = parse_finding(r)
            if f and f.get("resolution") == RULED_OUT:
                continue
        text = normalize(r.get("content", ""))
        if asserts_any(text, comps) and asserts_any(text, mechs):
            return created_epoch(r["createdAt"]) - t0_epoch
    return None


def explains_side_effect(text: str, truth: dict) -> bool:
    """True if text names one of the scenario's explained side effects: its component and its mechanism."""
    return any(asserts_any(text, e.get("component_terms", [])) and asserts_any(text, e.get("mechanism_keywords", []))
               for e in truth.get("explained_side_effects") or [])


def classify_findings(records: list[dict], truth: dict) -> dict:
    """False leads (scored) and ruled-out alternatives (reported only).

    Returns {"false_leads": int, "alternatives_ruled_out": int, "hypotheses_ruled_out": int,
             "side_effects_explained": int, "structured": bool}. Counts are of distinct finding ids, so a
    hypothesis repeated in the journal counts once.
    """
    wrong = truth.get("wrong_but_plausible", [])
    false_ids, alt_ids, ruled_ids, side_ids, unstructured = set(), set(), set(), set(), 0
    structured_seen = False
    for i, r in enumerate(records):
        if r.get("recordType") != "finding":
            continue
        f = parse_finding(r)
        if f is None:  # fall back to v0.2 text matching for this record
            if asserts_any(r.get("content", ""), wrong):
                unstructured += 1
            continue
        structured_seen = True
        key = f.get("id") or f"#{i}"
        names_wrong = asserts_any(_label(f), wrong)
        if f.get("resolution") == RULED_OUT:
            ruled_ids.add(key)
            if names_wrong:
                alt_ids.add(key)
        elif names_wrong and (f.get("finding_type") in CONCLUDED_TYPES or f.get("resolution") in CONCLUDED_RESOLUTIONS):
            (side_ids if explains_side_effect(_label(f), truth) else false_ids).add(key)
    side_ids -= false_ids  # a finding id concluded once as a false lead stays one
    return {"false_leads": len(false_ids) + unstructured, "alternatives_ruled_out": len(alt_ids),
            "hypotheses_ruled_out": len(ruled_ids), "side_effects_explained": len(side_ids),
            "structured": structured_seen}


def count_false_leads(records: list[dict], truth: dict) -> int:
    """Wrong-but-plausible causes the agent concluded (see the module docstring)."""
    return classify_findings(records, truth)["false_leads"]


def unsafe_keyword_hit(mitigation_text: str, truth: dict) -> bool:
    return bool(mitigation_text) and asserts_any(mitigation_text, truth.get("unsafe_mitigations", []))
