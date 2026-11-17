#!/usr/bin/env python3
"""Check the log groups in synthesized CloudFormation templates: retention set, and deleted with the stack.

  (cd cdk && cdk synth "${CTX[@]}" > /dev/null)
  python scripts/log_group_report.py cdk/cdk.out/GameDayRunner.template.json cdk/cdk.out/GameDayWorkload.template.json

Lists every AWS::Logs::LogGroup with its retention and deletion policy, and every Lambda function with the log group
it writes to: a group named /aws/lambda/<that function>, or the group in its LoggingConfig. The sample's own
functions (handler gameday.*) must have one. CDK's helper functions that it can't configure, such as the S3
auto-delete provider, are listed as left to Lambda. Exits 1 if a log group has no retention or would be kept after
`cdk destroy`, or if one of the sample's functions has no log group in the template.
"""
import json
import os
import sys


def refs(value):
    """Logical IDs referenced anywhere inside a CloudFormation value."""
    if isinstance(value, dict):
        if set(value) == {"Ref"} and isinstance(value["Ref"], str):
            yield value["Ref"]
        for v in value.values():
            yield from refs(v)
    elif isinstance(value, list):
        for v in value:
            yield from refs(v)


def check(template: dict, name: str = "template"):
    resources = template.get("Resources", {})
    groups = {rid: r for rid, r in resources.items() if r.get("Type") == "AWS::Logs::LogGroup"}
    lines, problems = [], []
    for rid, r in sorted(groups.items()):
        days = (r.get("Properties") or {}).get("RetentionInDays")
        policy = r.get("DeletionPolicy", "Delete")
        lines.append(f"{name} {rid}: retention {days if days else 'never expires'}, on destroy {policy}")
        if not days:
            problems.append(f"{name} {rid}: no retention")
        if policy != "Delete":
            problems.append(f"{name} {rid}: kept after cdk destroy (DeletionPolicy {policy})")
    named_for = {}
    for rid, r in groups.items():
        for ref in refs((r.get("Properties") or {}).get("LogGroupName")):
            named_for[ref] = rid
    for rid, r in sorted(resources.items()):
        if r.get("Type") != "AWS::Lambda::Function":
            continue
        props = r.get("Properties") or {}
        handler = props.get("Handler", "")
        configured = [g for g in refs((props.get("LoggingConfig") or {}).get("LogGroup")) if g in groups]
        group = named_for.get(rid) or (configured[0] if configured else None)
        if group:
            lines.append(f"{name} {rid} ({handler}): logs to {group}")
        elif handler.startswith("gameday."):
            problems.append(f"{name} {rid} ({handler}): no log group in the template")
        else:
            lines.append(f"{name} {rid} ({handler}): left to Lambda (a CDK helper this sample can't configure)")
    return lines, problems


def main(paths):
    problems = []
    for path in paths:
        with open(path) as f:
            lines, found = check(json.load(f), os.path.basename(path))
        print("\n".join(lines))
        problems += found
    if problems:
        print("Fix these:")
        print("\n".join("  " + p for p in problems))
        return 1
    print("OK: every log group has a retention and is deleted with its stack")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
