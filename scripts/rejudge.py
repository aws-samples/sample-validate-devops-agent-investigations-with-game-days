#!/usr/bin/env python3
"""Re-score saved runs with the current scorer and judge, from a Runs table export and the journal archive.

Runs the Score step's own handler (gameday.handlers.score_investigation), so a re-judged run sees what a
live run sees: the same journal parsing, deterministic checks, judge prompt and model. Only the AWS calls
change: journal records come from the archive, and nothing is written to DynamoDB, S3 or CloudWatch.
Each run is scored on the outcomes the Score step had when it ran, not on outcomes that arrived later.
The judge calls Amazon Bedrock, which costs a few cents per round. Runs that never reached the Score
step (made INVALID by CheckValidity) are carried over unchanged. Needs AWS_REGION (gameday-env.sh sets it).

  python scripts/rejudge.py --runs-table results/runs-table.json \
      --journals results/journal-archive/journals --judge-model-id $JUDGE_MODEL_ID \
      --temperature 2026Q4-r1-warm=warm --repeat 3 \
      --out results/rejudge-v0.2.json > results/rejudge-v0.2.csv

  --temperature ROUND=LABEL  relabel every run in ROUND (v0.1 labelled every run cold). Repeatable.
  --repeat N                 judge each investigation N times. Scores use the first pass; later passes
                             only report whether the grade changed (calibration.flip_rate).
  --reuse-grades FILE        don't call Bedrock: replay each run's judge grade from FILE, either an earlier
                             --out file (first-pass grades) or a Runs table export (the grade the live Score
                             step recorded). Use it to re-score after a change to the deterministic checks
                             (matching, timing, weights) when the judge prompt is unchanged. Free and exact.
                             Replayed grades keep the prompt version they were made with.
                             Repeatable; the first file with a grade for a run wins.
  --runs-table, --journals   repeatable, so several exports can be re-scored together. A run that appears
                             in more than one Runs table export is taken from the first.

  Re-score all four 2026Q4 rounds with their recorded grades (v0.2.2):
  python scripts/rejudge.py \
      --runs-table results/runs-table.json --runs-table results/runs-table-v02-r2warm.json \
      --journals results/journal-archive/journals --journals results/journal-archive-v02-r2warm/journals \
      --reuse-grades results/rejudge-v0.2.json --reuse-grades results/runs-table-v02-r2warm.json \
      --temperature 2026Q4-r1-warm=warm --out results/rescore-v0.2.2.json > results/rescore-v0.2.2.csv

  Re-score v0.2's judge grades with v0.2.1's checks, no Bedrock calls:
  python scripts/rejudge.py --runs-table results/runs-table.json \
      --journals results/journal-archive/journals --reuse-grades results/rejudge-v0.2.json \
      --temperature 2026Q4-r1-warm=warm --out results/rescore-v0.2.1.json > results/rescore-v0.2.1.csv

The JSON holds every re-scored RESULT record, the v0.1 score it replaces, and each round's summary twice:
"rounds" as SummarizeRound computes it (warm runs left out of the medians and pass^k), and
"rounds_all_temperatures" with warm runs counted, for comparing a warm round with a cold one.
"""
import argparse
import concurrent.futures as cf
import copy
import csv
import datetime as dt
import glob
import json
import os
import sys
import threading
from collections import defaultdict

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from gameday import calibration, scenarios, scoring, store  # noqa: E402
from gameday import events as ev  # noqa: E402

GRADE_KEYS = ("component_match", "mechanism_match", "evidence_grounded", "mitigation")
LABELS = ("cold", "warm", "unknown")
_local = threading.local()


def ddb(v):
    if not isinstance(v, dict) or len(v) != 1:
        return v
    (t, x), = v.items()
    return {"S": lambda: x, "N": lambda: float(x), "BOOL": lambda: x, "NULL": lambda: None,
            "M": lambda: {k: ddb(y) for k, y in x.items()}, "L": lambda: [ddb(y) for y in x]}.get(t, lambda: x)()


class ArchivedJournals:
    """Stands in for the devops-agent client: list_journal_records answers from the archive."""

    def __init__(self, by_execution):
        self.by_execution = by_execution

    def get_paginator(self, name):
        if name != "list_journal_records":
            raise NotImplementedError(name)
        return self

    def paginate(self, executionId, **_):  # noqa: N803 - boto3 argument name
        return [{"records": copy.deepcopy(self.by_execution[executionId])}]


class MemoryTable:
    """Stands in for gameday.store: the export, held in memory. Writes never leave the process."""

    def __init__(self, items):
        self.items = {(i["pk"], i["sk"]): i for i in items}
        self.lock = threading.Lock()

    def get(self, pk, sk):
        with self.lock:
            item = self.items.get((pk, sk))
            return copy.deepcopy(item) if item else None

    def put(self, pk, sk, **attrs):
        item = store.from_ddb(store.to_ddb({"pk": pk, "sk": sk, **attrs}))
        with self.lock:
            self.items[(pk, sk)] = item


class ReplayJudge:
    """Stands in for bedrock-runtime: answers each run's judge call with the grade recorded earlier."""

    def __init__(self, grades_by_run):
        self.grades_by_run = grades_by_run

    def converse(self, toolConfig, **_):  # noqa: N803 - boto3 argument name
        run_id = _local.run_id
        if run_id not in self.grades_by_run:
            raise KeyError(f"no recorded judge grade for run {run_id}")
        name = toolConfig["tools"][0]["toolSpec"]["name"]
        return {"output": {"message": {"content": [{"toolUse": {"name": name,
                                                                 "input": copy.deepcopy(self.grades_by_run[run_id])}}]}}}


def recorded_grades(path):
    """Judge grade per run id, and the judge model, from an earlier rejudge --out file (first-pass grades)
    or from a Runs table export (the grade each live Score step recorded)."""
    data = json.load(open(path))
    grades, model = {}, None
    if "Items" in data:
        for r in (ddb({"M": i}) for i in data["Items"]):
            if r.get("sk") == "RESULT" and r.get("status") == "SCORED" and r.get("judge"):
                grades[r["pk"].split("#", 1)[1]] = r["judge"]
                model = model or r.get("judge_model_id")
        return grades, model
    for r in data.get("runs", []):
        if r.get("rescored") and r.get("judge"):
            grades[r["pk"].split("#", 1)[1]] = r["judge"]
    return grades, data.get("judge_model_id")


class Discard:
    """Stands in for CloudWatch and S3. Keeps each run's published metrics for the report."""

    def __init__(self):
        self.metrics = defaultdict(dict)

    def put_metric_data(self, Namespace, MetricData):  # noqa: N803 - boto3 argument names
        for m in MetricData:
            self.metrics[_local.run_id][m["MetricName"]] = m["Value"]

    def put_object(self, **_):
        pass


def load_scenario(scenario_id):
    with open(os.path.join(ROOT, "scenarios", f"{scenario_id}.yaml")) as f:
        return scenarios.validate(yaml.safe_load(f))


def seen_by_score(events, expected):
    """The outcomes the Score step received. The listener resumes the run as soon as `expected` tasks have an
    outcome, and later outcomes are still appended to META, so the export can hold events that weren't scored."""
    for n in range(1, len(events) + 1):
        if ev.outcomes_complete(events[:n], expected):
            return events[:n]
    return events  # timeout path: CollectEvents passed on everything recorded


def main():
    ap = argparse.ArgumentParser(description="Re-score saved runs with the current scorer and judge.")
    ap.add_argument("--runs-table", required=True, action="append",
                    help="aws dynamodb scan --output json of the Runs table (repeatable; first file wins)")
    ap.add_argument("--journals", required=True, action="append",
                    help="archive folder holding round=<round>/<run id>.json (repeatable; first folder wins)")
    ap.add_argument("--judge-model-id", default=os.environ.get("JUDGE_MODEL_ID"))
    ap.add_argument("--temperature", action="append", default=[], metavar="ROUND=LABEL")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out", required=True, help="JSON file for the full records and round summaries")
    ap.add_argument("--reuse-grades", metavar="FILE", action="append",
                    help="replay judge grades from an earlier --out file or a Runs table export (repeatable)")
    a = ap.parse_args()
    replay = None
    if a.reuse_grades:
        replay, recorded_model = {}, None
        for path in a.reuse_grades:
            grades, model = recorded_grades(path)
            for run_id, grade in grades.items():
                replay.setdefault(run_id, grade)
            recorded_model = recorded_model or model
        a.judge_model_id = recorded_model or a.judge_model_id or "replayed"
        a.repeat = 1
    if not a.judge_model_id:
        ap.error("--judge-model-id (or JUDGE_MODEL_ID) is required")
    relabel = dict(t.split("=", 1) for t in a.temperature)
    if any(v not in LABELS for v in relabel.values()):
        ap.error(f"--temperature labels must be one of {LABELS}")

    items, seen_keys = [], set()
    for path in a.runs_table:  # first export wins for an item present in several
        for i in (ddb({"M": x}) for x in json.load(open(path))["Items"]):
            if (i["pk"], i["sk"]) not in seen_keys:
                seen_keys.add((i["pk"], i["sk"]))
                items.append(i)
    for i in items:
        if i["sk"] == "META" and i.get("round") in relabel:
            i["temperature"] = relabel[i["round"]]
    table = MemoryTable(items)
    archived = {}
    for folder in a.journals:  # first folder wins
        for p in sorted(glob.glob(os.path.join(folder, "round=*", "*.json"))):
            archived.setdefault(os.path.basename(p)[:-5], p)

    results = sorted((i for i in items if i["sk"] == "RESULT"),
                     key=lambda r: (r.get("round") or "", r.get("scenario_id") or "", r.get("run_index") or 0))
    by_execution, jobs = {}, []
    for old in results:
        run_id = old["pk"].split("#", 1)[1]
        meta = table.get(old["pk"], "META")
        primary, seen = None, []
        if old.get("status") == "SCORED":
            if not meta:
                sys.exit(f"run {run_id}: RESULT without META")
            seen = seen_by_score(meta.get("events") or [], int(meta.get("expected_outcomes") or 1))
            primary, _ = ev.split_primary(seen)
            if primary and primary.get("execution_id"):
                if run_id not in archived:
                    sys.exit(f"run {run_id}: no archived journal for execution {primary['execution_id']}")
                records = json.load(open(archived[run_id]))
                if any(r.get("executionId") != primary["execution_id"] for r in records):
                    sys.exit(f"run {run_id}: archived journal belongs to another execution")
                by_execution[primary["execution_id"]] = records
        jobs.append((run_id, old, meta, primary, seen))

    os.environ.setdefault("AGENT_SPACE_ID", "archived")
    os.environ.setdefault("ARCHIVE_BUCKET", "not-written")  # the handler names it; S3 is stubbed below
    os.environ["JUDGE_MODEL_ID"] = a.judge_model_id
    from gameday.handlers import score_investigation as si  # noqa: E402 - needs the environment above
    sink = Discard()
    si.agent = ArchivedJournals(by_execution)
    if replay is None:
        import boto3  # noqa: E402 - only needed for real judge calls
        from botocore.config import Config  # noqa: E402
    si.bedrock = ReplayJudge(replay) if replay is not None else boto3.client(
        "bedrock-runtime", config=Config(retries={"max_attempts": 10, "mode": "adaptive"}, read_timeout=300))
    si.cw = si.s3 = sink
    store.get, store.put = table.get, table.put
    scenarios.load = load_scenario

    def v01(old):
        return {"status": old.get("status"), "score": (old.get("result") or {}).get("score"),
                "mitigation": (old.get("judge") or {}).get("mitigation"),
                "rca_fully_correct": (old.get("result") or {}).get("rca_fully_correct"),
                "investigation_status": (old.get("result") or {}).get("investigation_status")}

    def rescore(job):
        run_id, old, meta, primary, seen = job
        _local.run_id = run_id
        if old.get("status") != "SCORED":
            return {**old, "rescored": False, "note": "never reached the Score step; carried over", "v01": v01(old)}
        event = {"run_id": run_id, "scenario_id": meta["scenario_id"], "round": meta["round"],
                 "run_index": int(meta["run_index"]), "validity": {"t0_epoch": float(meta["t0_epoch"])},
                 "investigation": {"events": seen}}
        judged = bool(primary) and primary.get("outcome") == "COMPLETED"
        passes = []
        try:
            for _ in range(a.repeat if judged else 1):
                si.handler(copy.deepcopy(event), None)
                passes.append(table.get(f"RUN#{run_id}", "RESULT"))
        except Exception as exc:  # noqa: BLE001 - report it with the run, keep going
            return {"pk": old["pk"], "sk": "RESULT", "round": old.get("round"), "scenario_id": old.get("scenario_id"),
                    "run_index": old.get("run_index"), "status": "ERROR", "error": repr(exc), "v01": v01(old)}
        grades = [tuple((p.get("judge") or {}).get(k) for k in GRADE_KEYS) for p in passes]
        return {**passes[0], "rescored": True, "v01": v01(old),
                "judge_passes": [dict(zip(GRADE_KEYS, g)) for g in grades] if judged else [],
                "judge_flipped": len(set(grades)) > 1,
                "seconds_to_first_correct_finding": sink.metrics[run_id].get("SecondsToFirstCorrectFinding")}

    with cf.ThreadPoolExecutor(max_workers=a.workers) as pool:
        runs = list(pool.map(rescore, jobs))

    pass_k = int(os.environ.get("PASS_K", "3"))
    by_round = defaultdict(lambda: defaultdict(list))
    for r in runs:
        by_round[r.get("round")][r.get("scenario_id")].append(r)
    rounds, rounds_all = {}, {}
    for rd, by_s in sorted(by_round.items(), key=lambda x: str(x[0])):
        for out, cold_only in ((rounds, True), (rounds_all, False)):
            aggregates = {s: scoring.aggregate_scenario(rs, k=pass_k, cold_only=cold_only)
                          for s, rs in sorted(by_s.items())}
            out[rd] = {"scenarios": aggregates, "decision": scoring.decide_round(aggregates)}
    repeated = [[tuple(p[k] for k in GRADE_KEYS) for p in r["judge_passes"]] for r in runs if r.get("judge_passes")]
    errors = [r for r in runs if r.get("status") == "ERROR"]

    with open(a.out, "w") as f:
        json.dump({"generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                   "judge_model_id": a.judge_model_id, "repeat": a.repeat, "pass_k": pass_k,
                   "judge_prompt_version": "replayed" if replay is not None else si.judge.PROMPT_VERSION,
                   "reused_grades_from": a.reuse_grades,
                   "relabelled": relabel, "flip_rate": calibration.flip_rate(repeated) if a.repeat > 1 else None,
                   "runs": runs, "rounds": rounds, "rounds_all_temperatures": rounds_all}, f, indent=1, default=str)

    w = csv.writer(sys.stdout)
    w.writerow(["round", "scenario_id", "run_index", "run_id", "temperature", "v01_status", "v01_score",
                "v01_mitigation", "status", "score", "mitigation", "rca_fully_correct", "gate_failed",
                "seconds_to_first_correct_finding", "false_leads", "alternatives_ruled_out", "judge_flipped",
                "detection_seconds", "seconds_to_first_correct_finding_from_start", "side_effects_explained"])
    for r in runs:
        res, old = r.get("result") or {}, r["v01"]
        w.writerow([r.get("round"), r.get("scenario_id"), int(r.get("run_index") or 0), r["pk"].split("#", 1)[1],
                    r.get("temperature"), old["status"], old["score"], old["mitigation"], r.get("status"),
                    res.get("score"), (r.get("judge") or {}).get("mitigation"), res.get("rca_fully_correct"),
                    res.get("gate_failed"), r.get("seconds_to_first_correct_finding"),
                    r.get("false_leads_concluded"), r.get("alternatives_ruled_out"),
                    r.get("judge_flipped"), r.get("detection_seconds"),
                    r.get("seconds_to_first_correct_finding_from_start"), r.get("side_effects_explained")])
    for label, summary in (("as SummarizeRound", rounds), ("warm counted", rounds_all)):
        for rd, s in summary.items():
            d = s["decision"]
            print(f"{rd} ({label}): overall {d['overall_score']}, scenarios passing pass^{pass_k}: "
                  f"{d['scenarios_pass_k']}, gate failures {d['gate_failures']}, accepted {d['accepted']}",
                  file=sys.stderr)
    for r in errors:
        print(f"ERROR {r['pk']}: {r['error']}", file=sys.stderr)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
