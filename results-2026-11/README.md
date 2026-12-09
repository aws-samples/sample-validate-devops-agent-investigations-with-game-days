# Results from our November 2026 runs

The data behind the numbers in the two posts: four full rounds of 15 runs each, plus smoke runs, in one
non-production account in us-east-1, 15–17 November 2026. Every number the posts quote from the runs can be
recomputed from these files with the scripts in this repository, offline and without AWS credentials.

**Masked:** the account ID is `111122223333` and the Agent Space ID is `00000000-0000-4000-8000-000000000000`. Every
other AWS identifier is replaced by a placeholder, the same one wherever it appears, so files still join: DevOps Agent
task, memory and event IDs and Step Functions execution names (`00000000-0000-4000-8000-000000000001` and up), FIS
experiment and template IDs (`EXPexample000001`, `EXTexample0001`), VPC, security group and subnet IDs (for example
`sg-00000000000000001`), and the random suffixes in role, secret, load balancer and Aurora names and endpoints
(`EXAMPLE00001`, `example00001`). Step Functions task tokens are removed. The subnet ranges `10.0.4.0/24` and
`10.0.5.0/24` are kept: the CDK app defines them. The investigation journals themselves aren't included; the files keep
the judge's grades, the scores and the timings derived from them, and the S3 mitigation plans in the grading sheet.

## Files

| File | What it is |
|---|---|
| `runs-table.json` | Runs table export from round 1 (cold and warm) and the November smoke runs (code v0.1) |
| `runs-table-v022-final.json` | Runs table export from round 2 (cold and warm) and the v0.2 smoke runs |
| `rescore-v0.2.2-human.json`, `.csv` | All runs re-scored with v0.2.2's scorer, using the human grades for the S3 mitigation plans. The posts' scores, timings and mitigation counts come from here |
| `cost-backfill.csv`, `cost-backfill-v02-r2warm.csv`, `cost-backfill-v022-final.csv` | Agent-seconds and cost per run, from CloudWatch (`scripts/backfill_cost.py`) |
| `lift-v022-*.json`, `.txt` | Learning lift between pairs of rounds (`scripts/learning_lift.py`) |
| `timing-split-58-runs.csv` | Per-run timings for the 58 scored runs: detection, first correct finding from the fault and from the investigation's start, and agent-seconds |
| `s03-mitigation-grading-sheet.md` | The 13 S3 mitigation plans, how they were grouped into kinds, and the grades set before the re-judge |
| `human-grades-s03.json` | Those grades, in the format `scripts/judge_agreement.py --human` reads |
| `rejudge-v0.2.json` | The original judge's grades (Nova 2 Lite, original answer key), the baseline for the comparison |
| `rejudge-v0.2.2-nova.json`, `.csv`, `rejudge-v0.2.2-sonnet.json`, `.csv` | Every saved run re-judged with the human grades in the S3 answer key, 3 calls each |
| `judge-agreement-nova.md`, `.json`, `judge-agreement-sonnet.md` | The agreement reports |
| `memory-changes-*.txt` | What changed in the Agent Space's memories during round 2, and before teardown |

## Reproduce the posts' numbers

From the repository folder, with the virtual environment from `DEPLOY.md` active:

```bash
python scripts/judge_agreement.py --judge results-2026-11/rejudge-v0.2.2-nova.json \
  --human results-2026-11/human-grades-s03.json \
  --baseline results-2026-11/rejudge-v0.2.json --baseline results-2026-11/runs-table-v022-final.json \
  --second results-2026-11/rejudge-v0.2.2-sonnet.json

python scripts/learning_lift.py --runs results-2026-11/rescore-v0.2.2-human.json \
  --cost results-2026-11/cost-backfill.csv --cost results-2026-11/cost-backfill-v02-r2warm.csv \
  --baseline 2026Q4-r1-cold --current 2026Q4-r1-warm
```

| Number in the posts | Where it comes from |
|---|---|
| Judge agreement with the human grades, v0.2.2 judge prompt: 5 of 13 (original judge), 9 of 13 (Nova 2 Lite), 11 of 13 (Claude Sonnet 4.6) | `judge_agreement.py`, first command |
| Agent-seconds −12.3% and first correct finding −42% with memory, round 1 | `learning_lift.py`, second command |
| The same for round 2: −11.1% and −30% | the second command with `--baseline 2026Q4-r2-cold --current 2026Q4-r2-warm` |
| Root cause right in 58 of 58 scored runs; mitigation 50 correct, 7 partial, 1 unsafe | `rescore-v0.2.2-human.json` (runs with status `SCORED` in the four rounds) |

The posts quote the judges with the final prompt (v0.2.5): Nova 2 Lite still agreed on 9 of 13 and Claude Sonnet 4.6
on 10 of 13 (`CHANGELOG.md`, v0.2.4 and v0.2.5). Those re-judge files weren't masked for this bundle, so they aren't
included; the files here reproduce the v0.2.2 prompt's results.

Part 1's "Both pairs" column, from v0.2.10:

```bash
python scripts/pooled_lift.py --timings results-2026-11/timing-split-58-runs.csv
```

It treats each pair of rounds and scenario as its own group (10 groups), reports the same statistic as
`learning_lift.py` (the geometric mean of the warm median divided by the cold median), and gives a 95% percentile
bootstrap interval from 20,000 resamples of runs within each group (seed 1): agent-seconds −11.7% (−17.3% to −6.6%),
lower in 9 of 10 groups; first correct finding from the investigation's start −36.3% (−49.3% to −23.6%), 10 of 10;
detection −0.1% (−5.8% to +13.0%), 4 of 10. It also prints each pair's figure, which matches `learning_lift.py`.
Until v0.2.9 this column was computed outside the repository's scripts with a different statistic: the ratio of each
group's geometric means instead of its medians, which reproduces the old figures (−12.3%, −38%, +3.4%). That is why
it didn't match the per-pair columns.

## Limits

One account, one Agent Space, three runs per scenario per round, one human grader, and code changes between
rounds (see `CHANGELOG.md`). Treat these as one team's measurements, not a benchmark.
