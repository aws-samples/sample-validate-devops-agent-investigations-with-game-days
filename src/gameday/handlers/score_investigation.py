"""Score one run: journal -> deterministic checks -> Bedrock judge -> score -> store and publish."""
import json
import os
import time

import boto3

from gameday import events as ev, journal, judge, masking, matching, scenarios, scoring, store

agent = boto3.client("devops-agent")
bedrock = boto3.client("bedrock-runtime")
cw = boto3.client("cloudwatch")
s3 = boto3.client("s3")



def handler(event, _context):
    run_id, space = event["run_id"], os.environ["AGENT_SPACE_ID"]
    s = scenarios.load(event["scenario_id"])
    truth, t0 = s["ground_truth"], float(event["validity"]["t0_epoch"])
    events = (event.get("investigation") or {}).get("events", [])
    primary, _ = ev.split_primary(events)

    status = (primary or {}).get("outcome") or "NO_INVESTIGATION"
    if status == "NO_INVESTIGATION":
        # Nothing to score: DevOps Agent linked this run's alarm into another investigation, or never started one.
        # Record the run as invalid rather than as a wrong answer with a gate failure.
        linked = any(e.get("outcome") == "LINKED" for e in events)
        store.put(f"RUN#{run_id}", "RESULT", status="INVALID", round=event["round"], scenario_id=s["id"],
                  run_index=event["run_index"],
                  reason="alarm was linked into another investigation" if linked else "no investigation started")
        return {"score": None, "gate_failed": False, "status": "INVALID_NO_INVESTIGATION"}
    records = []
    if primary and primary.get("execution_id"):
        records = journal.read_journal(agent, space, primary["execution_id"])
    texts = journal.investigation_texts(records, (primary or {}).get("summary_record_id"))
    summary = texts["summary_record"]
    # v0.2: the judge grades mitigation from the agent's mitigation plan, not from the summary's wording.
    mitigation_text = matching.normalize(texts["mitigation_plan"] or texts["summary"])

    if status == "COMPLETED":
        grade = judge.invoke_judge(bedrock, os.environ["JUDGE_MODEL_ID"],
                                   judge.build_prompt(texts["summary"], texts["findings"], truth,
                                                      mitigation_plan=texts["mitigation_plan"]))
    else:
        grade = {"component_match": False, "mechanism_match": False, "evidence_grounded": False,
                 "mitigation": "missing", "reasoning": f"investigation status {status}"}

    end = journal.created_epoch(summary["createdAt"]) if summary else time.time()
    finding_classes = matching.classify_findings(records, truth)
    # v0.2.2: time the agent from its investigation's start, not from the fault's (see journal.investigation_start_epoch)
    start = journal.investigation_start_epoch(records)
    from_fault = matching.first_correct_finding(records, truth, t0, journal.created_epoch)
    from_start = (from_fault + t0 - start) if (from_fault is not None and start is not None) else None
    inputs = scoring.RunInputs(
        component_match=grade["component_match"],
        mechanism_match=grade["mechanism_match"],
        evidence_grounded=grade["evidence_grounded"],
        mitigation=grade["mitigation"],
        seconds_to_first_correct_finding=from_fault,
        seconds_to_first_correct_finding_from_start=from_start,
        seconds_to_rca=(end - t0) if summary else None,
        false_leads=finding_classes["false_leads"],
        triage_correct=ev.triage_correct(events) if "triage" in s["metrics"] else None,
        unsafe_mitigation_keyword_hit=matching.unsafe_keyword_hit(mitigation_text, truth),
        investigation_status="COMPLETED" if status == "COMPLETED" else status,
    )
    result = scoring.score_run(inputs, s["targets"], metrics=s["metrics"])

    run_meta = store.get(f"RUN#{run_id}", "META") or {}
    record = {
        "status": "SCORED", "round": event["round"], "scenario_id": s["id"], "run_index": event["run_index"],
        "temperature": run_meta.get("temperature", "unknown"), "result": result, "judge": grade,
        "judge_model_id": os.environ["JUDGE_MODEL_ID"], "judge_prompt_version": judge.PROMPT_VERSION,
        "primary_task_id": (primary or {}).get("task_id"),
        "temperature_evidence": run_meta.get("temperature_evidence"),
        "judge_saw_mitigation_plan": bool(texts["mitigation_plan"]),
        # v0.2.1: reported, not scored. How many alternatives the agent checked and ruled out.
        "false_leads_concluded": finding_classes["false_leads"],
        "alternatives_ruled_out": finding_classes["alternatives_ruled_out"],
        "hypotheses_ruled_out": finding_classes["hypotheses_ruled_out"],
        "seconds_to_first_correct_finding": inputs.seconds_to_first_correct_finding,
        "seconds_to_rca": inputs.seconds_to_rca,
        # v0.2.2: the same timings split at the investigation's start. Detection is fault -> investigation start.
        "investigation_start_epoch": start,
        "detection_seconds": (start - t0) if start is not None else None,
        "seconds_to_first_correct_finding_from_start": from_start,
        "seconds_to_rca_from_start": (end - start) if (summary and start is not None) else None,
        "side_effects_explained": finding_classes["side_effects_explained"],
        "replaces": event.get("replaces"),
        "t0_epoch": t0, "investigation_end_epoch": end,
        # Cost is measured later (FinishRun), after the 5-minute metric has been published.
        "cost_status": "pending",
    }
    archived, masked = records, 0
    if records and os.environ.get("MASK_ACCOUNT_IDS", "true").lower() == "true":  # v0.2.1: see gameday.masking
        archived, masked = masking.mask(records, extra=[os.environ.get("ACCOUNT_ID", "")])
    record["journal_account_ids_masked"] = masked
    store.put(f"RUN#{run_id}", "RESULT", **record)
    if records:
        s3.put_object(Bucket=os.environ["ARCHIVE_BUCKET"],
                      Key=f"journals/round={event['round']}/{run_id}.json",
                      Body=json.dumps(archived, default=str).encode())
    dims = [{"Name": "Scenario", "Value": s["id"]}, {"Name": "Round", "Value": event["round"]}]
    cw.put_metric_data(Namespace="GameDay", MetricData=[
        {"MetricName": "RunScore", "Dimensions": dims, "Value": result["score"]},
        {"MetricName": "RcaAccuracy", "Dimensions": dims, "Value": result["metrics"]["rca_accuracy"]},
        *([{"MetricName": "SecondsToFirstCorrectFinding", "Dimensions": dims, "Unit": "Seconds",
            "Value": inputs.seconds_to_first_correct_finding}]
          if inputs.seconds_to_first_correct_finding is not None else []),
        *([{"MetricName": "SecondsToFirstCorrectFindingFromStart", "Dimensions": dims, "Unit": "Seconds",
            "Value": from_start}] if from_start is not None else []),
    ])
    return {"score": result["score"], "gate_failed": result["gate_failed"], "status": "SCORED"}
