#!/usr/bin/env python3
"""Show the Agent Space's memories the way the runner sees them, and how each scenario would be labelled.

  python scripts/list_memories.py --agent-space-id <id>

Use it before a round to confirm a cold start (no active monitor memory for any scenario), and after
a round to see which memories the warm round will start with. Read-only.

v0.2.9 ends with a cold-round check of every memory store (see manifest.cold_round_check). With --cold-check it
exits 1 if a monitors or reflections store is still on.
"""
import argparse
import json
import os
import sys

import boto3
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from gameday import manifest  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent-space-id", required=True)
    ap.add_argument("--alarm-suffix", default="r1")
    ap.add_argument("--raw", action="store_true", help="print full metadata for every memory asset")
    ap.add_argument("--cold-check", action="store_true",
                    help="exit 1 unless every monitors and reflections memory store is off")
    a = ap.parse_args()
    agent = boto3.client("devops-agent")
    assets = manifest.list_all_assets(agent, a.agent_space_id)
    stores = [x for x in assets if x.get("assetType") == "memory_store"]
    memories = [x for x in assets if x.get("assetType") == "memory"]
    learning = {x["assetId"] for x in manifest.learning_memories(assets)}
    print(f"{len(stores)} memory stores, {len(memories)} memories ({len(learning)} in monitors/reflections stores)\n")
    for x in stores + memories:
        md = json.dumps(x.get("metadata") or {}, default=str)
        tag = "LEARNING" if x["assetId"] in learning else ""
        inactive = "INACTIVE" if manifest._is_inactive(x) else ""
        print(f"{x['assetType']:12s} {x['assetId']}  {tag:8s} {inactive:8s} {md if a.raw else md[:160]}")
    print("\nScenario labels the runner would assign now:")
    for name in sorted(os.listdir(os.path.join(ROOT, "scenarios"))):
        s = yaml.safe_load(open(os.path.join(ROOT, "scenarios", name)))
        alarm = f"{s['symptom_alarm']}-{a.alarm_suffix}"
        label, evidence = manifest.classify(assets, s.get("monitor_memory") or [manifest.default_monitor_key(alarm)], alarm)
        print(f"  {s['id']:28s} {label:5s} {[e['assetId'] for e in evidence]}")
    rows = manifest.cold_round_check(assets)
    print("\nCold-round check (memory stores):")
    for r in rows:
        state = "on " if r["on"] else "off"
        print(f"  {r['name'][:36]:36s} {r['kind']:13s} {state} {r['active_memories']:3d}/{r['memories']:<3d} active  "
              f"{r['action']}{'' if r['ok'] else '  <- NOT OFF'}")
    ready, switch_off, review = manifest.cold_round_ready(rows)
    if ready:
        print("Ready for a cold round: no monitors or reflections store is on.")
    else:
        print(f"Not ready for a cold round: switch off {', '.join(switch_off)}.")
    if review:
        print(f"Also check these stores for game-day lessons before a cold round: {', '.join(review)}.")
    if a.cold_check and not ready:
        sys.exit(1)


if __name__ == "__main__":
    main()
