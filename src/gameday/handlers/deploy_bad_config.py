"""S4: deploy (or revert) a configuration change that sets the connection pool size to 1.

For the most realistic S4, make this change through the pipeline and repository connected
to the game-day Agent Space, so the agent can correlate it with a commit. This fallback
registers a new task definition revision, which still appears in ECS deployment history.
"""
import os
import time

import boto3

from gameday import store

ecs = boto3.client("ecs")
CONTAINER = os.environ.get("APP_CONTAINER_NAME", "app")


def _service():
    return ecs.describe_services(cluster=os.environ["CLUSTER_NAME"],
                                 services=[os.environ["ORDERS_API_SERVICE"]])["services"][0]


def handler(event, _context):
    run = event["run"]
    if event["action"] == "apply":
        svc = _service()
        original = svc["taskDefinition"]
        td = ecs.describe_task_definition(taskDefinition=original)["taskDefinition"]
        for c in td["containerDefinitions"]:
            if c["name"] == CONTAINER:
                env = [e for e in c.get("environment", []) if e["name"] not in ("POOL_SIZE", "POOL_ACQUIRE_TIMEOUT")]
                c["environment"] = env + [{"name": "POOL_SIZE", "value": "1"},
                                          {"name": "POOL_ACQUIRE_TIMEOUT", "value": "0.005"}]
        keep = ("family", "taskRoleArn", "executionRoleArn", "networkMode", "containerDefinitions", "volumes",
                "placementConstraints", "requiresCompatibilities", "cpu", "memory", "pidMode", "ipcMode",
                "runtimePlatform", "enableFaultInjection")
        new = ecs.register_task_definition(**{k: td[k] for k in keep if k in td})["taskDefinition"]["taskDefinitionArn"]
        # Record the original first, so CleanupRun can revert even if this function dies after the update.
        store.update(f"RUN#{run['run_id']}", "META", original_task_definition=original, reverted=False)
        t0 = time.time()
        ecs.update_service(cluster=os.environ["CLUSTER_NAME"], service=os.environ["ORDERS_API_SERVICE"],
                           taskDefinition=new)
        store.update(f"RUN#{run['run_id']}", "META", t0_epoch=t0)
        return {"t0_epoch": t0, "task_definition": new}
    if event["action"] == "revert":
        rec = store.get(f"RUN#{run['run_id']}", "META")
        if not rec.get("reverted"):
            ecs.update_service(cluster=os.environ["CLUSTER_NAME"], service=os.environ["ORDERS_API_SERVICE"],
                               taskDefinition=rec["original_task_definition"])
            store.update(f"RUN#{run['run_id']}", "META", reverted=True)
        return {"reverted_to": rec["original_task_definition"]}
    raise ValueError(f"unknown action {event['action']}")
