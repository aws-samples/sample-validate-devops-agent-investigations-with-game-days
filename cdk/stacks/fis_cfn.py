"""Convert FIS experiment templates from API JSON (camelCase, as in the blog) to CloudFormation
properties (PascalCase). Parameter names and target keys inside actions are kept as-is."""
TOP = {"description": "Description", "targets": "Targets", "actions": "Actions",
       "stopConditions": "StopConditions", "roleArn": "RoleArn", "tags": "Tags"}
TARGET = {"resourceType": "ResourceType", "parameters": "Parameters", "selectionMode": "SelectionMode",
          "resourceArns": "ResourceArns", "resourceTags": "ResourceTags", "filters": "Filters"}
ACTION = {"actionId": "ActionId", "parameters": "Parameters", "targets": "Targets",
          "startAfter": "StartAfter", "description": "Description"}
STOP = {"source": "Source", "value": "Value"}


def to_cfn(api: dict) -> dict:
    out = {}
    for key, value in api.items():
        if key not in TOP:
            raise ValueError(f"unsupported template key: {key}")
        if key == "targets":
            value = {n: {TARGET[k]: v for k, v in t.items()} for n, t in value.items()}
        elif key == "actions":
            value = {n: {ACTION[k]: v for k, v in a.items()} for n, a in value.items()}
        elif key == "stopConditions":
            value = [{STOP[k]: v for k, v in s.items()} for s in value]
        out[TOP[key]] = value
    return out


def fill(raw: str, substitutions: dict) -> str:
    for placeholder, value in substitutions.items():
        raw = raw.replace("{{" + placeholder + "}}", value)
    if "{{" in raw:
        raise ValueError(f"unfilled placeholder in template: {raw[raw.index('{{'):][:40]}")
    return raw
