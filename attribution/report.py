"""Quarterly report (Part 2, 'Report with confidence intervals') as Markdown."""
from __future__ import annotations

from . import pipeline


def _ci(change: dict) -> str:
    if change.get("ci") is None:
        return f"{change.get('shift')} min ({change.get('note')})"
    lo, hi = change["ci"]
    flag = " (interval includes 0: can't tell yet)" if change.get("includes_zero") else ""
    return f"{change['shift']:+} min, 95% CI {lo:+} to {hi:+}{flag}"


def build(rows: list[dict], label: str = "synthetic example, not measured results") -> str:
    cov = pipeline.coverage(rows)
    lead = pipeline.lead_time(rows)
    diag = pipeline.by_stratum(rows, "time_to_diagnose_min")
    rec = pipeline.by_stratum(rows, "time_to_recover_min")
    did = pipeline.difference_in_differences(rows)
    mix = pipeline.incident_mix(rows)
    mitig = pipeline.mitigation_summary(rows)
    rep = pipeline.repeat_summary(rows)
    lines = [f"# Quarterly AWS Ops Agent impact report ({label})", "",
             "| Measure | Value |", "|---|---|",
             f"| Incidents (after period, closed) | n = {cov['incidents_after']} |",
             f"| Investigation coverage | {cov['investigation_coverage']:.0%} |",
             f"| Feedback coverage | {cov['feedback_coverage']:.0%} |",
             f"| Agent accuracy | {cov['accuracy']:.0%} |",
             f"| Agent first to root cause (and correct) | {lead.get('share_agent_first_and_correct', 0):.0%}; "
             f"median lead {lead.get('median_lead_min')} min |",
             f"| Open incidents excluded | {cov['open_excluded']} |", ""]
    for title, table in (("Time to diagnose (detection to root cause)", diag),
                         ("Time to recover (to mitigation)", rec)):
        lines += [f"## {title}", "", "| Stratum | Before median (P75, n) | After median (P75, n) | Change |",
                  "|---|---|---|---|"]
        for k, v in table.items():
            b, a = v["before"], v["after"]
            lines.append(f"| {k} | {b['median']} ({b['p75']}, n={b['n']}) | {a['median']} ({a['p75']}, n={a['n']}) "
                         f"| {_ci(v['change'])} |")
        lines.append("")
    if did and "did_minutes" in did:
        lo, hi = did["ci"]
        n = did["cells_n"]
        lines += ["## Against a control (difference-in-differences, time to diagnose)", "",
                  "| Estimate | 95% CI | Cells (n) |", "|---|---|---|",
                  f"| {did['did_minutes']:+} min | {lo:+} to {hi:+} | treated {n['treated_before']}/{n['treated_after']}, "
                  f"control {n['control_before']}/{n['control_after']} (before/after) |", ""]
    elif did:
        lines += ["## Against a control", "", did["note"], ""]
    if rep:
        lines += ["## Repeat and new incidents", "",
                  "Repeats of a known cause, which the agent's memory can speed up, as a share of closed incidents "
                  "whose repeat field was recorded:", "",
                  "| Period | Repeat | New | Not recorded |", "|---|---|---|---|"]
        for period in ("before", "after"):
            m = rep["mix"][period]
            share = f"{m['repeat_share']:.0%}" if m["repeat_share"] is not None else "-"
            lines.append(f"| {period} | {share} (n={m['repeat']}) | {m['known'] - m['repeat']} | {m['unknown']} |")
        lines += ["", "Time to diagnose by severity and repeat:", "",
                  "| Stratum | Before median (P75, n) | After median (P75, n) | Change |", "|---|---|---|---|"]
        for k, v in rep["time_to_diagnose"].items():
            b, a = v["before"], v["after"]
            lines.append(f"| {k} | {b['median']} ({b['p75']}, n={b['n']}) | {a['median']} ({a['p75']}, n={a['n']}) "
                         f"| {_ci(v['change'])} |")
        lines += ["", "If the share of repeats changed, part of a change in the overall median can come from the mix. "
                  "Compare repeat and new incidents separately.", ""]
    if mitig:
        lines += ["## Mitigation verdicts", "",
                  "Responders' grades of the agent's mitigation plans (after period, closed incidents with an "
                  f"investigation). Graded: {mitig['graded']} of {mitig['investigations']} "
                  f"({mitig['coverage']:.0%})." if mitig["coverage"] is not None else
                  "Responders' grades of the agent's mitigation plans: no investigations in the after period.", "",
                  "| Grade | Investigations | Share of graded |", "|---|---|---|"]
        for v in pipeline.MITIGATION_VERDICTS:
            share = mitig["shares"].get(v)
            lines.append(f"| {v} | {mitig['counts'][v]} | {share:.0%} |" if share is not None
                         else f"| {v} | {mitig['counts'][v]} | - |")
        if mitig["counts"]["unsafe"]:
            lines += ["", f"**{mitig['counts']['unsafe']} plan(s) graded unsafe.** Review each one, even if nobody "
                      "ran it: a proposed unsafe step is a reason to restrict the agent's scope."]
        lines.append("")
    lines += ["## Incident mix", "", "| Category | Before | After |", "|---|---|---|"]
    for cat in sorted(set(mix.get("before", {})) | set(mix.get("after", {}))):
        lines.append(f"| {cat} | {mix['before'].get(cat, 0):.0%} | {mix['after'].get(cat, 0):.0%} |")
    lines += ["", "Read the stages as *consistent with* an effect, not as an exact breakdown.", ""]
    return "\n".join(lines)
