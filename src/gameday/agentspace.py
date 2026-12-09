"""Agent Space settings that change what a game day measures (v0.2.9).

AWS DevOps Agent became AWS Ops Agent on 2 December 2026. The API, the `aidevops` IAM prefix and the
`aws.aidevops` events kept their names. One launch matters for a game day: with directed mitigation plans, the
agent can run a mitigation plan one stage at a time once directed actions are enabled on the Agent Space (the
`elevatedActionsEnabled` preference, off by default), an elevated role is registered for each account the plan
changes, and an operator approves each stage in chat. A game day grades plans as proposals, so keep directed actions
off in the game-day Agent Space. The runner never approves a stage.

Every call is best-effort: the response shapes below are from the documentation, not from a live run, so values are
looked up wherever they appear in the response, and anything unreadable is recorded as None with the error.
"""
from __future__ import annotations

TRUE_VALUES = {"true", "1", "yes", "on", "enabled"}


def find_key(obj, key):
    """First value stored under `key` anywhere in a nested dict/list response, or None."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            found = find_key(v, key)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = find_key(v, key)
            if found is not None:
                return found
    return None


def _truthy(value) -> bool:
    return value is True or str(value).strip().lower() in TRUE_VALUES


def directed_actions(agent_space_response) -> bool | None:
    """True if directed actions are enabled, False if the preference is off or unset, None if unreadable.

    The preference defaults to false, so a readable preferences map without the key means off."""
    prefs = find_key(agent_space_response, "preferences")
    if isinstance(prefs, dict):
        return _truthy(prefs.get("elevatedActionsEnabled", False))
    value = find_key(agent_space_response, "elevatedActionsEnabled")
    if value is not None:
        return _truthy(value)
    return None


def elevated_role_count(associations: list[dict]) -> int:
    """How many account associations have an elevated role registered (agentElevatedRoleArn)."""
    return sum(1 for a in associations or [] if find_key(a, "agentElevatedRoleArn"))


def list_all_associations(agent, agent_space_id: str) -> list[dict]:
    items, token = [], None
    while True:
        kwargs = {"agentSpaceId": agent_space_id, **({"nextToken": token} if token else {})}
        page = agent.list_associations(**kwargs)
        items += page.get("associations") or page.get("items") or []
        token = page.get("nextToken")
        if not token:
            return items


def settings(agent, agent_space_id: str) -> dict:
    """What the knowledge manifest records about the Agent Space itself. Role ARNs aren't recorded, only a count,
    so the manifest holds no account IDs from them."""
    out: dict = {"directed_actions_enabled": None, "preferences": None, "elevated_role_registrations": None}
    errors = []
    try:
        resp = agent.get_agent_space(agentSpaceId=agent_space_id)
        prefs = find_key(resp, "preferences")
        out["preferences"] = prefs if isinstance(prefs, dict) else None
        out["directed_actions_enabled"] = directed_actions(resp)
    except Exception as exc:  # noqa: BLE001 - best effort by design
        errors.append(f"get_agent_space: {type(exc).__name__}: {exc}")
    try:
        out["elevated_role_registrations"] = elevated_role_count(list_all_associations(agent, agent_space_id))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"list_associations: {type(exc).__name__}: {exc}")
    if errors:
        out["errors"] = errors
    return out


def preflight_verdict(agent_space_response) -> tuple[str, str]:
    """(status, detail) for scripts/preflight.py: PASS when off, WARN when on or unreadable."""
    state = directed_actions(agent_space_response)
    if state is False:
        return "PASS", "off (elevatedActionsEnabled is false or unset)"
    if state is True:
        return "WARN", ("directed actions are ON in this Agent Space, so the agent can run the stages of a "
                        "mitigation plan that someone approves in chat during a run. Turn them off for the game day: Configuration -> Agent "
                        "Actions in the console. With the CLI, update-agent-space --preferences replaces the whole "
                        "preference set, so pass every preference you want to keep.")
    return "WARN", "couldn't read the elevatedActionsEnabled preference; check Configuration -> Agent Actions"
