# Quarterly AWS Ops Agent impact report (synthetic example, not measured results)

| Measure | Value |
|---|---|
| Incidents (after period, closed) | n = 120 |
| Investigation coverage | 45% |
| Feedback coverage | 100% |
| Agent accuracy | 63% |
| Agent first to root cause (and correct) | 61%; median lead 2.8 min |
| Open incidents excluded | 0 |

## Time to diagnose (detection to root cause)

| Stratum | Before median (P75, n) | After median (P75, n) | Change |
|---|---|---|---|
| sev1 | 44.5 (62.3, n=53) | 31.9 (48.1, n=64) | -12.6 min, 95% CI -22.5 to -3.2 |
| sev2 | 48.4 (64.6, n=67) | 33.0 (57.0, n=56) | -15.4 min, 95% CI -28.5 to -1.0 |

## Time to recover (to mitigation)

| Stratum | Before median (P75, n) | After median (P75, n) | Change |
|---|---|---|---|
| sev1 | 80.1 (93.9, n=53) | 68.1 (95.3, n=64) | -12.0 min, 95% CI -21.1 to -1.3 |
| sev2 | 77.0 (118.4, n=67) | 66.5 (89.6, n=56) | -10.5 min, 95% CI -28.5 to +2.9 (interval includes 0: can't tell yet) |

## Against a control (difference-in-differences, time to diagnose)

| Estimate | 95% CI | Cells (n) |
|---|---|---|
| -12.5 min | -29.9 to -1.6 | treated 60/60, control 60/60 (before/after) |

## Repeat and new incidents

Repeats of a known cause, which the agent's memory can speed up, as a share of closed incidents whose repeat field was recorded:

| Period | Repeat | New | Not recorded |
|---|---|---|---|
| before | 50% (n=60) | 60 | 0 |
| after | 36% (n=43) | 77 | 0 |

Time to diagnose by severity and repeat:

| Stratum | Before median (P75, n) | After median (P75, n) | Change |
|---|---|---|---|
| sev1|new | 49.9 (80.6, n=30) | 32.3 (61.0, n=40) | -17.6 min, 95% CI -30.1 to -4.9 |
| sev1|repeat | 40.1 (55.6, n=23) | 29.5 (39.9, n=24) | -10.6 min, 95% CI -24.9 to +6.4 (interval includes 0: can't tell yet) |
| sev2|new | 46.9 (64.0, n=30) | 27.7 (54.2, n=37) | -19.2 min, 95% CI -33.3 to -0.3 |
| sev2|repeat | 49.2 (68.6, n=37) | 45.4 (58.2, n=19) | -3.8 min (fewer than 20 incidents in a group: descriptive only) |

If the share of repeats changed, part of a change in the overall median can come from the mix. Compare repeat and new incidents separately.

## Mitigation verdicts

Responders' grades of the agent's mitigation plans (after period, closed incidents with an investigation). Graded: 46 of 54 (85%).

| Grade | Investigations | Share of graded |
|---|---|---|
| correct | 19 | 41% |
| partial | 18 | 39% |
| missing | 6 | 13% |
| unsafe | 3 | 6% |

**3 plan(s) graded unsafe.** Review each one, even if nobody ran it: a proposed unsafe step is a reason to restrict the agent's scope.

## Incident mix

| Category | Before | After |
|---|---|---|
| aws_event | 27% | 19% |
| capacity | 25% | 33% |
| dependency | 18% | 31% |
| deployment | 31% | 17% |

Read the stages as *consistent with* an effect, not as an exact breakdown.
