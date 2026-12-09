"""Knowledge manifest and cold/warm detection (Part 1, "Keep the results valid").

Observed in November 2026 game days:
* list_assets returns assetId, assetType, metadata, version, createdAt and updatedAt. Names live in
  `metadata`, so v0.1 (which dropped metadata) could never match a memory.
* The Monitors learning agent names a memory after the *monitor*, not the full alarm name. For example,
  gameday-s01-orders-api-latency-r1, -s02- and -s05- all fed one memory called orders-api-latency.

So each scenario declares `monitor_memory` (or it is derived from the alarm name), and a run is
labelled warm when an active memory in a monitors or reflections store mentions that key in its metadata.
Asset contents are NOT searched: topology memories list every alarm and would make every run look warm.

v0.2.1: on 16 November Monitors created ordersapilatency, ordersapi5xx and ordersdbconnectionerrors on its
own, and exact matching missed them. Matching now ignores hyphens, underscores and spaces (_key). A name
check can still miss a memory named differently, so before each run PrepareRun also records every active
memory, whatever its name or store (active_memories). The label rules don't use that record.

v0.2.9 (AWS Ops Agent, formerly AWS DevOps Agent): the round's manifest also records the Agent Space's settings
(agentspace.settings: whether directed actions are on, how many accounts have an elevated role), a count of assets
by type, and a cold-round check of every memory store (cold_round_check). Operator feedback on investigations also
becomes memories (the reflections store), the tool-use-best-practices store updates after 10 new investigations, and
you can import runbooks and postmortems into custom stores, so the monitors store is no longer the only way earlier
rounds can reach a cold round (v0.2.10 wording). The cold/warm label is unchanged.

Every call is best-effort. If the API fails, the label is "unknown", never "cold".
"""
from __future__ import annotations

import datetime as dt
import json
import re

from gameday import agentspace, matching

LEARNING_STORE_HINTS = ("monitor", "reflection")
INACTIVE_VALUES = {"inactive", "disabled", "off", "false"}
_SCENARIO_PREFIX = re.compile(r"^gameday-s\d+-")


def _safe(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs), None
    except Exception as exc:  # noqa: BLE001 - best effort by design
        return None, f"{type(exc).__name__}: {exc}"


def default_monitor_key(alarm_name: str, suffix: str | None = None) -> str:
    """gameday-s01-orders-api-latency-r1 -> orders-api-latency (how Monitors named it in our runs)."""
    key = _SCENARIO_PREFIX.sub("", alarm_name or "")
    if suffix and key.endswith(f"-{suffix}"):
        key = key[: -(len(suffix) + 1)]
    else:
        key = re.sub(r"-r\d+$", "", key)
    return key


def list_all_assets(agent, agent_space_id: str, asset_type: str | None = None) -> list[dict]:
    items, token = [], None
    while True:
        kwargs = {"agentSpaceId": agent_space_id}
        if asset_type:
            kwargs["assetType"] = asset_type
        if token:
            kwargs["nextToken"] = token
        page = agent.list_assets(**kwargs)
        items += page.get("assets") or page.get("items") or []
        token = page.get("nextToken")
        if not token:
            return items


def _metadata_text(asset: dict) -> str:
    return json.dumps(asset.get("metadata") or {}, default=str, ensure_ascii=False).lower()


def _is_inactive(asset: dict) -> bool:
    md = asset.get("metadata") or {}
    for key in ("status", "state", "active", "enabled", "isActive"):
        if key in md:
            v = str(md[key]).strip().lower()
            if key in ("active", "enabled", "isActive"):
                return v in ("false", "0", "no")
            return v in INACTIVE_VALUES
    return False


def _short(asset: dict) -> dict:
    md = asset.get("metadata") or {}
    md_text = json.dumps(md, default=str, ensure_ascii=False)
    return {"assetId": asset.get("assetId"), "assetType": asset.get("assetType"),
            "version": asset.get("version"), "updatedAt": str(asset.get("updatedAt")),
            "metadata": md if len(md_text) <= 1500 else {"_truncated": md_text[:1500]}}


def build_manifest(agent, agent_space_id: str, judge_model_id: str, extra: dict | None = None) -> dict:
    manifest = {"recorded_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                "agent_space_id": agent_space_id, "judge_model_id": judge_model_id, **(extra or {})}
    assets, err = _safe(list_all_assets, agent, agent_space_id)
    manifest["assets"] = f"unavailable ({err})" if err else [_short(a) for a in assets]
    if not err:
        counts: dict = {}
        for a in assets:
            counts[str(a.get("assetType"))] = counts.get(str(a.get("assetType")), 0) + 1
        manifest["asset_counts"] = counts
        manifest["cold_round_check"] = cold_round_check(assets)
    manifest["agent_space_settings"] = agentspace.settings(agent, agent_space_id)
    return manifest


def learning_memories(assets: list[dict]) -> list[dict]:
    """Memories that belong to a monitors or reflections store (by store id or by their own metadata)."""
    stores = [a for a in assets if a.get("assetType") == "memory_store"
              and any(h in _metadata_text(a) for h in LEARNING_STORE_HINTS)]
    store_ids = {str(a.get("assetId")).lower() for a in stores}
    memories = [a for a in assets if a.get("assetType") == "memory"]
    # Prefer explicit store membership. Fall back to name hints only if no memory references a store id,
    # because other memories (for example topology) can mention the word "monitor" in a description.
    by_store = [a for a in memories if any(sid in _metadata_text(a) for sid in store_ids)]
    if by_store:
        return by_store
    return [a for a in memories if any(h in _metadata_text(a) for h in LEARNING_STORE_HINTS)]


def _key(text) -> str:
    """Memory-name matching: the scorer's fold (hyphens and underscores read as spaces), then spaces dropped.
    orders-api-latency, orders_api_latency, "orders api latency" and ordersapilatency all match."""
    return matching.fold(text).replace(" ", "")


def classify(assets: list[dict], monitor_keys: list[str], alarm_name: str = "") -> tuple[str, list[dict]]:
    keys = [k for k in (_key(x) for x in [*(monitor_keys or []), alarm_name] if x) if k]
    hits = [a for a in learning_memories(assets)
            if not _is_inactive(a) and any(k in _key(_metadata_text(a)) for k in keys)]
    return ("warm" if hits else "cold"), [_short(h) for h in hits]


def _store_id(asset: dict):
    md = asset.get("metadata") or {}
    return md.get("memory_store_id") or md.get("memoryStoreId")


def active_memories(assets: list[dict]) -> dict:
    """Every active memory, whatever its name or store, with its ID, version and update time.

    Recorded before each run, so a memory that appears mid-round shows up in the record of the first run
    that could read it. `learning` marks memories in a monitors or reflections store; other learned stores
    (tool-use-best-practices appeared on 16 November) are listed too. The cold/warm label doesn't use this.
    """
    store_names = {a.get("assetId"): (a.get("metadata") or {}).get("name")
                   for a in assets if a.get("assetType") == "memory_store"}
    learning = {a.get("assetId") for a in learning_memories(assets)}
    active = sorted((a for a in assets if a.get("assetType") == "memory" and not _is_inactive(a)),
                    key=lambda a: str(a.get("assetId")))
    rows = [{"assetId": a.get("assetId"), "name": (a.get("metadata") or {}).get("name"),
             "store": store_names.get(_store_id(a)) or _store_id(a), "version": a.get("version"),
             "updatedAt": str(a.get("updatedAt")), "learning": a.get("assetId") in learning} for a in active]
    return {"active_memories": rows, "active_memory_count": len(rows),
            "active_learning_memory_count": sum(1 for r in rows if r["learning"])}


def memory_state(agent, agent_space_id: str, alarm_name: str, monitor_keys: list[str] | None = None):
    """One listing for the label and the record: (label, evidence, record). label is 'warm', 'cold' or
    'unknown'. If the listing fails, the record holds the error instead of the memories."""
    assets, err = _safe(list_all_assets, agent, agent_space_id)
    if err:
        return "unknown", [{"error": err}], {"active_memories": None, "memory_listing_error": err}
    keys = monitor_keys or [default_monitor_key(alarm_name)]
    label, evidence = classify(assets, keys, alarm_name)
    return label, evidence, active_memories(assets)


def memory_temperature(agent, agent_space_id: str, alarm_name: str, monitor_keys: list[str] | None = None):
    """Returns (label, evidence). label is 'warm', 'cold' or 'unknown'."""
    label, evidence, _ = memory_state(agent, agent_space_id, alarm_name, monitor_keys)
    return label, evidence


# ---- Cold-round check (v0.2.9) --------------------------------------------------------------------------------
# What to do with each kind of memory store before a cold round. Monitors and reflections hold what the agent
# learned from earlier rounds' incidents and feedback, so they must be off. Tool-use, directive and custom stores
# can hold game-day lessons too: check what's in them. Topology and dependency stores describe the environment,
# which a cold round should still know, so they stay on.
COLD_ROUND_ACTIONS = {"monitors": "switch off", "reflections": "switch off", "tool-use": "review",
                      "directives": "review", "understanding": "keep on", "custom": "review"}


def store_kind(name) -> str:
    k = _key(name or "")
    if "monitor" in k:
        return "monitors"
    if "reflection" in k:
        return "reflections"
    if "tooluse" in k:
        return "tool-use"
    if "directive" in k:
        return "directives"
    if any(h in k for h in ("understanding", "topology", "dependenc")):
        return "understanding"
    return "custom"


def cold_round_check(assets: list[dict]) -> list[dict]:
    """One row per memory store: its kind, whether it's on, how many of its memories are active, the action for a
    cold round, and ok=False when a store that must be off is on. A store counts as off when the store itself is
    inactive, or when it has memories and all of them are inactive (the console toggles we used in November 2026
    set each memory's status). An empty monitors or reflections store that is on still fails: its learning task can
write to it during the round. Memories without a store ID aren't counted."""
    memories = [a for a in assets if a.get("assetType") == "memory"]
    rows = []
    for st in sorted((a for a in assets if a.get("assetType") == "memory_store"),
                     key=lambda a: str((a.get("metadata") or {}).get("name") or a.get("assetId"))):
        name = (st.get("metadata") or {}).get("name") or str(st.get("assetId"))
        mine = [m for m in memories if str(_store_id(m)) == str(st.get("assetId"))]
        active = [m for m in mine if not _is_inactive(m)]
        on = not _is_inactive(st) and (not mine or bool(active))
        kind = store_kind(name)
        action = COLD_ROUND_ACTIONS[kind]
        rows.append({"store": st.get("assetId"), "name": name, "kind": kind, "on": on, "memories": len(mine),
                     "active_memories": len(active), "action": action,
                     "ok": not (on and action == "switch off")})
    return rows


def cold_round_ready(rows: list[dict]) -> tuple[bool, list[str], list[str]]:
    """(ready, stores to switch off, stores to review). Ready when no monitors or reflections store is on."""
    off = [r["name"] for r in rows if not r["ok"]]
    review = [r["name"] for r in rows if r["action"] == "review" and r["on"] and r["active_memories"]]
    return not off, off, review
