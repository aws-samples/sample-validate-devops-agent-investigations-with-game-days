#!/usr/bin/env python3
"""Per-run investigation cost for rounds scored by v0.1, whose cost fields read 0.

Reads a DynamoDB export of the Runs table (aws dynamodb scan --output json > runs-table.json) and
queries AWS/AIDevOps ConsumedInvestigationTime for each scored run's window: from its fault start
until one 5-minute period before the next run's fault start (runs are sequential), and at most
45 minutes. CloudWatch keeps these 5-minute datapoints for 63 days, so run this within two months
of the round.

  python scripts/backfill_cost.py --runs-table results/runs-table.json --agent-space-id <id> \
      --price 0.0083 > results/cost-backfill.csv
"""
import argparse
import csv
import json
import os
import sys

import boto3

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from gameday import cost  # noqa: E402


def ddb(v):
    if not isinstance(v, dict) or len(v) != 1:
        return v
    (t, x), = v.items()
    return {"S": lambda: x, "N": lambda: float(x), "BOOL": lambda: x, "NULL": lambda: None,
            "M": lambda: {k: ddb(y) for k, y in x.items()}, "L": lambda: [ddb(y) for y in x]}.get(t, lambda: x)()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs-table", required=True)
    ap.add_argument("--agent-space-id", required=True)
    ap.add_argument("--price", type=float, default=0.0083)
    a = ap.parse_args()
    items = [ddb({"M": i}) for i in json.load(open(a.runs_table))["Items"]]
    meta = {i["pk"]: i for i in items if i["sk"] == "META"}
    results = [i for i in items if i["sk"] == "RESULT" and i.get("status") == "SCORED"]
    t0s = sorted(m["t0_epoch"] for m in meta.values() if m.get("t0_epoch"))
    cw = boto3.client("cloudwatch")
    w = csv.writer(sys.stdout)
    w.writerow(["round", "scenario_id", "run_index", "investigation_seconds", "investigation_cost_usd"])
    for r in sorted(results, key=lambda x: (x.get("round", ""), x.get("scenario_id", ""), x.get("run_index", 0))):
        m = meta.get(r["pk"]) or {}
        t0 = r.get("t0_epoch") or m.get("t0_epoch")
        if not t0:
            continue
        nxt = next((t for t in t0s if t > t0), None)
        sec = cost.consumed_seconds(cw, a.agent_space_id, "ConsumedInvestigationTime", t0, cost.window_end(t0, nxt))
        w.writerow([r.get("round"), r.get("scenario_id"), int(r.get("run_index") or 0), round(sec, 1),
                    cost.dollars(sec, a.price)])


if __name__ == "__main__":
    main()
