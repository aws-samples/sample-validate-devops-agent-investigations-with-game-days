"""Scenario definitions. YAML in the repo is converted to JSON at deploy time (no YAML in Lambda)."""
from __future__ import annotations

import json
import os

REQUIRED_KEYS = ("id", "title", "fault", "symptom_alarm", "expected_outcomes", "ground_truth", "targets", "metrics")
REQUIRED_TRUTH = ("component", "component_terms", "mechanism_keywords", "wrong_but_plausible",
                  "acceptable_mitigations", "unsafe_mitigations")


def validate(s: dict) -> dict:
    missing = [k for k in REQUIRED_KEYS if k not in s]
    missing += [f"ground_truth.{k}" for k in REQUIRED_TRUTH if k not in s.get("ground_truth", {})]
    if missing:
        raise ValueError(f"scenario {s.get('id')}: missing {missing}")
    if s["fault"]["type"] not in ("fis", "deployment"):
        raise ValueError(f"scenario {s['id']}: unknown fault type {s['fault']['type']}")
    if "triage" in s["metrics"] and s["expected_outcomes"] < 2:
        raise ValueError(f"scenario {s['id']}: triage needs expected_outcomes >= 2")
    mm = s.get("monitor_memory")
    if mm is not None and not (isinstance(mm, list) and all(isinstance(x, str) and x for x in mm)):
        raise ValueError(f"scenario {s['id']}: monitor_memory must be a list of names")
    svcs = s["fault"].get("ecs_services")
    if svcs is not None and not (isinstance(svcs, list) and all(isinstance(x, str) and x for x in svcs)):
        raise ValueError(f"scenario {s['id']}: fault.ecs_services must be a list of service names")
    partial = s["ground_truth"].get("partial_mitigations")
    if partial is not None and not (isinstance(partial, list) and partial and all(isinstance(x, str) and x for x in partial)):
        raise ValueError(f"scenario {s['id']}: partial_mitigations must be a non-empty list of descriptions")
    effects = s["ground_truth"].get("explained_side_effects")
    if effects is not None:
        ok = isinstance(effects, list) and all(
            isinstance(e, dict) and all(isinstance(e.get(k), list) and e[k] and all(isinstance(x, str) and x for x in e[k])
                                        for k in ("component_terms", "mechanism_keywords"))
            for e in effects)
        if not ok:
            raise ValueError(f"scenario {s['id']}: explained_side_effects must be a list of "
                             "{component_terms: [...], mechanism_keywords: [...]}")
    fold = lambda t: " ".join(t.lower().replace("-", " ").replace("_", " ").split())  # noqa: E731
    overlap = {fold(t) for t in s["ground_truth"]["mechanism_keywords"]} & \
              {fold(t) for t in s["ground_truth"]["wrong_but_plausible"]}
    if overlap:
        raise ValueError(f"scenario {s['id']}: mechanism keywords overlap false leads: {overlap}")
    if "first_correct_finding" in s["metrics"]:
        t = s["targets"]
        if t.get("first_correct_finding_from_start_seconds") is None and t.get("first_correct_finding_seconds") is None:
            raise ValueError(f"scenario {s['id']}: targets need first_correct_finding_from_start_seconds")
    return s


def load(scenario_id: str) -> dict:
    """Read a scenario JSON from the scenario bucket (Lambda) or local dir (tests)."""
    local = os.environ.get("SCENARIO_DIR")
    if local:
        with open(os.path.join(local, f"{scenario_id}.json")) as f:
            return validate(json.load(f))
    import boto3
    body = boto3.client("s3").get_object(Bucket=os.environ["SCENARIO_BUCKET"],
                                         Key=f"scenarios/{scenario_id}.json")["Body"].read()
    return validate(json.loads(body))
