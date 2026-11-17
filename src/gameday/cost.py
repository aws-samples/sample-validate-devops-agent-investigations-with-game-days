"""Cost per run from the vended AWS/AIDevOps metrics. Reported, never scored."""
from __future__ import annotations

import datetime as dt

NAMESPACE = "AWS/AIDevOps"
PERIOD = 300  # metrics are published every 5 minutes
MAX_RUN_SECONDS = 45 * 60  # how long the runner waits for an investigation


def window(t0_epoch: float, end_epoch: float):
    """Run window padded by one metric period on each side."""
    start = dt.datetime.fromtimestamp(t0_epoch - PERIOD, tz=dt.timezone.utc)
    end = dt.datetime.fromtimestamp(end_epoch + PERIOD, tz=dt.timezone.utc)
    return start, end


def window_end(t0_epoch: float, next_t0_epoch: float | None) -> float:
    """End of a run's window when the next run's fault start is known (before window() pads it).

    An investigation's agent time is published near the investigation's start, and CloudWatch counts a
    5-minute bucket that starts inside the window in full. A padded window that ends at the next run's
    fault would also count the next run's investigation, so it stops one more period earlier.
    """
    end = t0_epoch + MAX_RUN_SECONDS
    if next_t0_epoch:
        end = min(end, next_t0_epoch - 2 * PERIOD)
    return max(end, t0_epoch)


def consumed_seconds(cloudwatch, agent_space_uuid: str, metric: str, t0_epoch: float, end_epoch: float) -> float:
    start, end = window(t0_epoch, end_epoch)
    resp = cloudwatch.get_metric_data(
        MetricDataQueries=[{
            "Id": "m1",
            "MetricStat": {"Metric": {"Namespace": NAMESPACE, "MetricName": metric,
                                      "Dimensions": [{"Name": "AgentSpaceUUID", "Value": agent_space_uuid}]},
                           "Period": PERIOD, "Stat": "Sum"},
        }],
        StartTime=start, EndTime=end)
    return float(sum(resp["MetricDataResults"][0].get("Values", [])))


# v0.2.2: a reading taken too soon after the investigation ends can hold only part of its agent time. In
# round 2 (16-17 November 2026) FinishRun saved 1-2 agent-seconds for 4 of the 6 s03 runs, whose alarm
# clears within minutes, against 241-344 measured later. A complete reading was never below 1.02x the
# investigation's wall-clock length (65 runs, 1.02-1.31), and the bad ones were below 0.01x.
PLAUSIBLE_MIN_RATIO = 0.5
COST_SETTLE_SECONDS = 30 * 60  # how long SummarizeRound waits for a provisional reading to complete


def investigation_wall_seconds(result: dict):
    """Wall-clock length of the investigation (first journal record to summary), or None if unknown."""
    start, end = result.get("investigation_start_epoch"), result.get("investigation_end_epoch")
    if start is None or end is None or float(end) <= float(start):
        return None
    return float(end) - float(start)


def assess(investigation_seconds: float, wall_seconds) -> str:
    """cost_status for a reading: "zero", "provisional" (too low to be complete) or "measured"."""
    if investigation_seconds <= 0:
        return "zero"
    if wall_seconds and investigation_seconds < PLAUSIBLE_MIN_RATIO * wall_seconds:
        return "provisional"
    return "measured"


def dollars(seconds: float, price_per_agent_second: float) -> float:
    return round(seconds * price_per_agent_second, 4)


# v0.2: the scorer used to read these metrics the moment an investigation finished, before the
# 5-minute datapoint was published, so every cost field read 0. Cost is now measured in FinishRun,
# after the recovery wait, over the whole run window, and SummarizeRound re-measures anything still 0.
def measure_run(cloudwatch, agent_space_uuid: str, t0_epoch: float, end_epoch: float,
                price_per_agent_second: float) -> dict:
    inv = consumed_seconds(cloudwatch, agent_space_uuid, "ConsumedInvestigationTime", t0_epoch, end_epoch)
    evl = consumed_seconds(cloudwatch, agent_space_uuid, "ConsumedEvaluationTime", t0_epoch, end_epoch)
    return {"investigation_seconds": inv, "investigation_cost_usd": dollars(inv, price_per_agent_second),
            "evaluation_seconds": evl, "cost_window": [t0_epoch, end_epoch]}
