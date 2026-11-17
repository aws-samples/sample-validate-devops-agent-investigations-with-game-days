#!/usr/bin/env python3
"""Did any memory change during a round? Read-only, and independent of the runner's cold/warm labels.

Compares the memories saved in the round's MANIFEST (recorded when the round started, with each asset's
version and update time) with the Agent Space's memories now. Anything new, removed or updated means the
memories didn't stay as they were, whatever their names. Run it after the round, before anyone changes a
memory again.

  python scripts/memory_changes.py --round 2026Q4-r2-cold

Uses AGENT_SPACE_ID and RUNS_TABLE from gameday-env.sh. Exits 1 if anything changed, 0 if nothing did.
"""
import argparse
import datetime as dt
import os
import sys

import boto3

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
from gameday import manifest, store  # noqa: E402

KINDS = ("memory", "memory_store")


def when(value):
    """updatedAt as UTC, whether the API returned a datetime or the MANIFEST stored str(datetime)."""
    if isinstance(value, dt.datetime):
        return value.astimezone(dt.timezone.utc)
    return dt.datetime.fromisoformat(str(value)).astimezone(dt.timezone.utc)


def version(value):
    """The MANIFEST stores numbers as decimals (1.0); the API returns 1."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return value


def name(asset):
    md = asset.get("metadata") or {}
    return md.get("name") or md.get("_truncated", "")[:40]


def status(asset):
    return "INACTIVE" if manifest._is_inactive(asset) else "active"


def changes(saved: list[dict], now: list[dict]) -> list[str]:
    before = {a["assetId"]: a for a in saved if a.get("assetType") in KINDS}
    after = {a["assetId"]: a for a in now if a.get("assetType") in KINDS}
    out = []
    for aid in sorted(set(before) | set(after)):
        b, a = before.get(aid), after.get(aid)
        if b is None:
            out.append(f"NEW      {a['assetType']:12s} {name(a)}: {status(a)}, version {a.get('version')}, "
                       f"updated {when(a.get('updatedAt')):%d %b %H:%M} UTC")
        elif a is None:
            out.append(f"REMOVED  {b['assetType']:12s} {name(b)}")
        elif version(b.get("version")) != version(a.get("version")) or when(b.get("updatedAt")) != when(a.get("updatedAt")):
            out.append(f"CHANGED  {a['assetType']:12s} {name(a)}: version {version(b.get('version')):g} -> "
                       f"{version(a.get('version')):g}, updated {when(b.get('updatedAt')):%d %b %H:%M} -> "
                       f"{when(a.get('updatedAt')):%d %b %H:%M} UTC, now {status(a)}")
    return out


def main():
    ap = argparse.ArgumentParser(description="List memories that changed since a round started.")
    ap.add_argument("--round", required=True)
    ap.add_argument("--agent-space-id", default=os.environ.get("AGENT_SPACE_ID"))
    a = ap.parse_args()
    if not a.agent_space_id:
        ap.error("--agent-space-id (or AGENT_SPACE_ID) is required")
    os.environ.setdefault("TABLE_NAME", os.environ.get("RUNS_TABLE", ""))
    if not os.environ["TABLE_NAME"]:
        ap.error("set RUNS_TABLE (load gameday-env.sh) or TABLE_NAME")
    saved = (store.get(f"ROUND#{a.round}", "MANIFEST") or {}).get("manifest") or {}
    if not isinstance(saved.get("assets"), list):
        sys.exit(f"no asset list in ROUND#{a.round} MANIFEST: {saved.get('assets')}")
    now = manifest.list_all_assets(boto3.client("devops-agent"), a.agent_space_id)
    found = changes(saved["assets"], now)
    kept = sum(1 for x in saved["assets"] if x.get("assetType") in KINDS)
    print(f"round {a.round}: manifest recorded {saved.get('recorded_at')}; {kept} memories and stores then, "
          f"{sum(1 for x in now if x.get('assetType') in KINDS)} now")
    print("\n".join(found) if found else "no memory or store was added, removed or updated since the round started")
    sys.exit(1 if found else 0)


if __name__ == "__main__":
    main()
