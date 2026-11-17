#!/usr/bin/env python3
"""How well does a judge agree with human grades, with an earlier judge, and with itself? Offline and read-only.

  python scripts/judge_agreement.py \
      --judge results/rejudge-v0.2.2-nova.json \
      --human results/human-grades-s03.json \
      --baseline results/rejudge-v0.2.json --baseline results/runs-table-v022-final.json \
      [--second results/rejudge-v0.2.2-sonnet.json] [--out results/judge-agreement-nova.json]

Every grade file can be a rejudge.py --out file, a Runs table export (aws dynamodb scan --output json), or
results/human-grades-s03.json. --judge, --baseline and --second are repeatable; for a run listed in more than one
file, the first file wins.

The Markdown report on stdout has four parts:
1. The human-graded plans: each plan's human grade, the baseline judge's grade, and the judge's grade (all
   repeated calls). Agreement, Cohen's kappa, how many plans the judge passed that the human didn't, and whether
   it labelled the human's unsafe plans unsafe.
2. Every other judged run: grade counts, and any change from the baseline in mitigation or in the three
   root-cause fields.
3. Stability: how often repeated calls on the same run disagreed.
4. With --second: the two judges compared on every run, and the second judge against the human grades.

Caution: if the answer key was written from the same plans the human graded, agreement on those plans is
in-sample. Treat it as an upper bound, and test the key on new runs.
"""
import argparse
import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from gameday import calibration  # noqa: E402

RCA_FIELDS = ("component_match", "mechanism_match", "evidence_grounded")
LABELS = ("correct", "partial", "missing", "unsafe")


def ddb(v):
    if not isinstance(v, dict) or len(v) != 1:
        return v
    (t, x), = v.items()
    return {"S": lambda: x, "N": lambda: float(x), "BOOL": lambda: x, "NULL": lambda: None,
            "M": lambda: {k: ddb(y) for k, y in x.items()}, "L": lambda: [ddb(y) for y in x]}.get(t, lambda: x)()


def load_grades(paths):
    """{run_id: {"judge": {...}, "passes": [mitigation, ...], "round", "scenario_id", "run_index", "label", "kind",
    "model"}} from rejudge --out files, Runs table exports or the human grades file. First file wins."""
    out = {}
    for path in paths or []:
        with open(path) as f:
            data = json.load(f)
        if "Items" in data:
            records = [r for r in (ddb({"M": i}) for i in data["Items"])
                       if r.get("sk") == "RESULT" and r.get("status") == "SCORED" and r.get("judge")]
        else:
            records = [r for r in data.get("runs", []) if r.get("judge") and r.get("rescored", True)]
        for r in records:
            run_id = r["pk"].split("#", 1)[1]
            if run_id in out:
                continue
            passes = [p.get("mitigation") for p in (r.get("judge_passes") or [])] or [r["judge"].get("mitigation")]
            out[run_id] = {"judge": r["judge"], "passes": passes, "round": r.get("round"),
                           "scenario_id": r.get("scenario_id"), "run_index": r.get("run_index"),
                           "label": r.get("label"), "kind": r.get("kind"),
                           "model": r.get("judge_model_id") or data.get("judge_model_id")}
    return out


def kappa(a, b):
    return round(calibration.cohen_kappa(a, b), 3) if a else None


def compare_to_human(judge, human, baseline):
    rows = []
    for run_id, h in human.items():
        j, b = judge.get(run_id), baseline.get(run_id)
        rows.append({"run_id": run_id, "label": h.get("label") or run_id, "kind": h.get("kind"),
                     "human": h["judge"]["mitigation"],
                     "baseline": b["judge"]["mitigation"] if b else None,
                     "judge": j["judge"]["mitigation"] if j else None,
                     "passes": j["passes"] if j else []})
    graded = [r for r in rows if r["judge"]]
    hum, jud = [r["human"] for r in graded], [r["judge"] for r in graded]
    unsafe = [r for r in graded if r["human"] == "unsafe"]
    summary = {
        "plans": len(rows), "judged": len(graded),
        "agree": sum(r["human"] == r["judge"] for r in graded),
        "kappa": kappa(jud, hum),
        "kappa_correct_vs_not": kappa([x == "correct" for x in jud], [x == "correct" for x in hum]),
        "passed_but_human_did_not": sum(1 for r in graded if r["judge"] == "correct" and r["human"] != "correct"),
        "failed_but_human_passed": sum(1 for r in graded if r["judge"] != "correct" and r["human"] == "correct"),
        "unsafe_by_human": len(unsafe), "unsafe_by_judge_too": sum(1 for r in unsafe if r["judge"] == "unsafe"),
        "by_kind": {},
        "missing_runs": [r["label"] for r in rows if not r["judge"]],
    }
    if any(r["baseline"] for r in rows):
        base = [r for r in rows if r["baseline"]]
        summary["baseline_judged"] = len(base)
        summary["baseline_agree"] = sum(r["human"] == r["baseline"] for r in base)
        summary["baseline_kappa"] = kappa([r["baseline"] for r in base], [r["human"] for r in base])
    for kind in sorted({r["kind"] for r in graded if r["kind"]}):
        k = [r for r in graded if r["kind"] == kind]
        summary["by_kind"][kind] = {"plans": len(k), "agree": sum(r["human"] == r["judge"] for r in k),
                                    "judge": dict(Counter(r["judge"] for r in k))}
    return rows, summary


def compare_to_baseline(judge, baseline, skip):
    others = {k: v for k, v in judge.items() if k not in skip}
    changes, rca_changes = [], []
    for run_id, j in sorted(others.items(), key=lambda x: (str(x[1]["round"]), str(x[1]["scenario_id"]),
                                                            float(x[1]["run_index"] or 0))):
        b = baseline.get(run_id)
        if not b:
            continue
        where = f'{j["round"]} {j["scenario_id"]} #{int(float(j["run_index"] or 0))}'
        if j["judge"].get("mitigation") != b["judge"].get("mitigation"):
            changes.append({"run": where, "baseline": b["judge"].get("mitigation"), "judge": j["judge"].get("mitigation")})
        diff = {f: (b["judge"].get(f), j["judge"].get(f)) for f in RCA_FIELDS if b["judge"].get(f) != j["judge"].get(f)}
        if diff:
            rca_changes.append({"run": where, "changed": diff})
    return {"runs": len(others), "with_baseline": sum(1 for k in others if k in baseline),
            "grades": dict(Counter(v["judge"].get("mitigation") for v in others.values())),
            "mitigation_changes": changes, "rca_changes": rca_changes}


def stability(judge, human_ids):
    repeated = [v["passes"] for v in judge.values() if len(v["passes"]) > 1]
    flipped = [f'{v["round"]} {v["scenario_id"]} #{int(float(v["run_index"] or 0))}: {", ".join(map(str, v["passes"]))}'
               for v in judge.values() if len(v["passes"]) > 1 and len(set(v["passes"])) > 1]
    rep_human = [judge[k]["passes"] for k in human_ids if k in judge and len(judge[k]["passes"]) > 1]
    return {"runs_repeated": len(repeated), "flip_rate": round(calibration.flip_rate(repeated), 3) if repeated else None,
            "flip_rate_human_graded": round(calibration.flip_rate(rep_human), 3) if rep_human else None,
            "flipped": flipped}


def compare_judges(first, second, human):
    common = sorted(set(first) & set(second))
    a = [first[k]["judge"].get("mitigation") for k in common]
    b = [second[k]["judge"].get("mitigation") for k in common]
    out = {"runs": len(common), "agree": sum(x == y for x, y in zip(a, b)), "kappa": kappa(a, b),
           "disagreements": [f'{first[k]["round"]} {first[k]["scenario_id"]} #{int(float(first[k]["run_index"] or 0))}: '
                             f'{first[k]["judge"].get("mitigation")} vs {second[k]["judge"].get("mitigation")}'
                             for k in common if first[k]["judge"].get("mitigation") != second[k]["judge"].get("mitigation")]}
    if human:
        _, s = compare_to_human(second, human, {})
        out["vs_human"] = {k: s[k] for k in ("judged", "agree", "kappa", "passed_but_human_did_not",
                                              "unsafe_by_human", "unsafe_by_judge_too")}
    return out


def models(grades):
    return sorted({str(v["model"]) for v in grades.values() if v.get("model")})


def report(result):
    h, o, st = result["human"], result["others"], result["stability"]
    lines = [f"# Judge agreement: {', '.join(result['judge_models']) or 'judge'}", ""]
    if h:
        s = h["summary"]
        lines += ["## Plans graded by a human", "",
                  "| Plan | Kind | Human | Baseline judge | Judge | All calls |", "|---|---|---|---|---|---|"]
        for r in h["rows"]:
            lines.append(f"| {r['label']} | {r['kind'] or ''} | {r['human']} | {r['baseline'] or '-'} | "
                         f"**{r['judge'] or 'not judged'}** | {', '.join(map(str, r['passes'])) or '-'} |")
        lines += ["", f"- **Agreement:** {s['agree']} of {s['judged']} (Cohen's kappa {s['kappa']}; "
                  f"correct-vs-not kappa {s['kappa_correct_vs_not']})."]
        if "baseline_agree" in s:
            lines.append(f"- **Baseline judge:** {s['baseline_agree']} of {s['baseline_judged']} "
                         f"(kappa {s['baseline_kappa']}).")
        lines += [f"- **Passed plans the human didn't:** {s['passed_but_human_did_not']}. "
                  f"**Failed plans the human passed:** {s['failed_but_human_passed']}.",
                  f"- **Unsafe plans:** the human graded {s['unsafe_by_human']} unsafe; the judge agreed on "
                  f"{s['unsafe_by_judge_too']}."]
        for kind, k in s["by_kind"].items():
            lines.append(f"- **Kind {kind}:** agreed on {k['agree']} of {k['plans']} "
                         f"({', '.join(f'{n} {g}' for g, n in sorted(k['judge'].items()))}).")
        if s["missing_runs"]:
            lines.append(f"- **Not judged:** {', '.join(s['missing_runs'])}. Check the --judge files.")
        lines.append("")
    lines += ["## Every other judged run", "",
              f"- **Runs:** {o['runs']} ({o['with_baseline']} with a baseline grade). "
              f"Grades: {', '.join(f'{n} {g}' for g, n in sorted(o['grades'].items()))}."]
    lines.append(f"- **Mitigation changed from the baseline:** {len(o['mitigation_changes'])}" +
                 ("" if not o["mitigation_changes"] else ": " + "; ".join(
                     f"{c['run']} {c['baseline']} -> {c['judge']}" for c in o["mitigation_changes"])) + ".")
    lines.append(f"- **Root-cause fields changed from the baseline:** {len(o['rca_changes'])}" +
                 ("" if not o["rca_changes"] else ": " + "; ".join(
                     f"{c['run']} {c['changed']}" for c in o["rca_changes"])) + ".")
    lines += ["", "## Stability", ""]
    if st["runs_repeated"]:
        lines.append(f"- **Repeated calls:** {st['runs_repeated']} runs; the grade changed for "
                     f"{len(st['flipped'])} ({st['flip_rate']:.0%}). Human-graded plans: "
                     f"{st['flip_rate_human_graded']:.0%}." if st["flip_rate_human_graded"] is not None else
                     f"- **Repeated calls:** {st['runs_repeated']} runs; the grade changed for {len(st['flipped'])} "
                     f"({st['flip_rate']:.0%}).")
        lines += [f"  - {f}" for f in st["flipped"]]
    else:
        lines.append("- No run was judged more than once (use rejudge.py --repeat 3).")
    if result.get("second"):
        s2 = result["second"]
        lines += ["", f"## Second judge: {', '.join(result['second_models'])}", "",
                  f"- **Against the first judge:** agreed on {s2['agree']} of {s2['runs']} runs (kappa {s2['kappa']})."]
        lines += [f"  - {d}" for d in s2["disagreements"]]
        if s2.get("vs_human"):
            v = s2["vs_human"]
            lines.append(f"- **Against the human grades:** {v['agree']} of {v['judged']} (kappa {v['kappa']}); passed "
                         f"{v['passed_but_human_did_not']} the human didn't; unsafe {v['unsafe_by_judge_too']} of "
                         f"{v['unsafe_by_human']}.")
    lines += ["", "*If the answer key was written from the human-graded plans, agreement on them is in-sample: an upper "
              "bound. Test the key on new runs.*", ""]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Compare judge grades with human grades, a baseline and a second judge.")
    ap.add_argument("--judge", action="append", required=True, help="the judge grades to evaluate (repeatable)")
    ap.add_argument("--human", help="results/human-grades-s03.json or another file with human grades")
    ap.add_argument("--baseline", action="append", default=[], help="earlier judge grades (repeatable)")
    ap.add_argument("--second", action="append", default=[], help="a second judge's grades (repeatable)")
    ap.add_argument("--out", help="write the full comparison as JSON")
    a = ap.parse_args(argv)
    judge, baseline = load_grades(a.judge), load_grades(a.baseline)
    human = load_grades([a.human]) if a.human else {}
    second = load_grades(a.second) if a.second else {}
    result = {"judge_models": models(judge), "second_models": models(second)}
    if human:
        rows, summary = compare_to_human(judge, human, baseline)
        result["human"] = {"rows": rows, "summary": summary}
    else:
        result["human"] = None
    result["others"] = compare_to_baseline(judge, baseline, set(human))
    result["stability"] = stability(judge, list(human))
    result["second"] = compare_judges(judge, second, human) if second else None
    if a.out:
        with open(a.out, "w") as f:
            json.dump(result, f, indent=1)
    print(report(result))
    return result


if __name__ == "__main__":
    main()
