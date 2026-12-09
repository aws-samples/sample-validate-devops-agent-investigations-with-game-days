# Validate AWS Ops Agent investigations with game days

> **v0.2.10.** Tested in four full rounds, November 2026. See [CHANGELOG.md](CHANGELOG.md) for what changed and why.

> **[AWS Ops Agent](https://aws.amazon.com/ops-agent/), formerly AWS DevOps Agent.** AWS renamed the service on 2 December 2026
> ([AWS Ops Agent: The Next Evolution of AWS DevOps Agent](https://aws.amazon.com/blogs/mt/aws-ops-agent-evolution-of-aws-devops-agent/)). Existing Agent Spaces keep working with no
> changes, and the names this sample uses didn't change: the `aidevops` IAM prefix and the `AWSServiceRoleForAIDevOps`
> service-linked role, the `aws.aidevops` EventBridge source, the `AWS/AIDevOps` metrics, the `aws devops-agent` CLI and
> `devops-agent` SDK client, and the User Guide's `/devopsagent/` URLs. We tested the sample in November 2026, under
> the old name, so the observations and results below describe AWS DevOps Agent as it was then.

Companion code for the two-part AWS DevOps Blog series:

- **Part 1: Validate AWS Ops Agent investigations with game days using AWS Fault Injection Service.**
  Inject faults whose root cause you know in advance, let the agent investigate them, and
  score each investigation against a rubric your team owns.
- **Part 2: Measure the impact of AWS Ops Agent on incident recovery.** Isolate time to
  diagnose, link incidents to investigations, compare in ways that rule out other
  explanations, and report changes with confidence intervals.

> This is sample code, for non-production usage. You should work with your security and legal teams to meet your
> organizational security, regulatory and compliance requirements before deployment. Deploy it in a
> **non-production** account, with a **dedicated game-day Agent Space**.
>
> **Cost.** You're charged for what the sample uses. In our us-east-1 account, at the prices of November 2026: about
> $6–8 a day while the stacks are deployed (Aurora Serverless v2 at its minimum capacity, a NAT gateway, an internal
> load balancer and four small Fargate tasks); about $2 for each investigation (191–358 agent-seconds at
> $0.0083 each, [AWS Ops Agent pricing](https://aws.amazon.com/ops-agent/pricing/), before any Ops Agent credits from your AWS Support plan); $30–35 for a 15-run round; and up to about 2 cents of Amazon Bedrock usage for each judge call, depending on
> the model. Destroy the
> stacks when you finish ([Clean up](#clean-up)).

## Architecture

![Architecture](docs/architecture.png)

1. An AWS Step Functions runner (a Standard workflow) loads a scenario from Amazon S3.
2. The runner starts an AWS FIS experiment, or for S4, a bad configuration deployment.
3. The fault hits the sample Amazon ECS workload (`orders-api`, Amazon Aurora, `reporting-worker`).
4. A per-scenario symptom alarm fires. An EventBridge rule invokes the alarm-trigger function, which posts an HMAC-signed incident to the Agent Space's generic webhook, starting an investigation. This only happens while a run is in progress. Classic CloudWatch alarms don't start investigations on their own; CloudWatch Omni alerts and Observations can, but the runner wouldn't know which run such an investigation belongs to (see Prerequisites).
5. The agent sends lifecycle events (`source: aws.aidevops`) to Amazon EventBridge.
6. A listener Lambda function records them, de-duplicating on `task_id` plus `detail-type`, and resumes the runner using a task token.
7. The runner checks the run is valid: the symptom alarm must have entered `ALARM` after T0.
8. The scorer reads the journal (`ListJournalRecords`) and runs the deterministic checks.
9. The scorer asks an Amazon Bedrock judge to grade the root cause, the mitigation and evidence grounding, using a forced tool call with a JSON schema.
10. Scores go to Amazon DynamoDB, journals are archived to S3, and metrics go to a CloudWatch dashboard.

Runs execute **one at a time** (`MaxConcurrency: 1`). This keeps timing clean, makes it
unambiguous which investigation belongs to which run, and lets the per-Agent-Space
`ConsumedInvestigationTime` metric be attributed to a single run.

## ECS task settings for fault injection

The `aws:ecs:task-*` FIS actions inject faults through AWS Systems Manager. `cdk/stacks/workload_stack.py` sets up every target task definition as [Use the AWS FIS aws:ecs:task actions](https://docs.aws.amazon.com/fis/latest/userguide/ecs-task-actions.html) requires:

- An SSM Agent sidecar container that registers the task as a managed instance, with `MANAGED_INSTANCE_ROLE_NAME` set. The script is in `cdk/stacks/ssm_sidecar_entrypoint.sh`. Compare it with the current documentation before you deploy.
- `enableFaultInjection` turned on.
- `pidMode` set to `task`. The network actions need this.
- `useEcsFaultInjectionEndpoints` set to `true` for the network actions, because the tasks run on AWS Fargate. On the EC2 launch type, use `awsvpc` or `host` network mode; bridge mode isn't supported.
- ECS Exec turned off.
- Task role permissions for `ssm:CreateActivation`, `ssm:AddTagsToResource`, and `iam:PassRole` on the managed instance role.

The network latency, packet loss and blackhole actions can't run in parallel. That's why S5 pairs a network fault with a CPU fault, and uses an `aws:fis:wait` action to start the distractor 2 minutes later.

## How the runner works

`statemachine/runner.asl.json` is a Standard workflow. `PlanRound` records the knowledge manifest and gives each run a random ID. A `Map` state with `MaxConcurrency: 1` then processes the runs one at a time:

| State | What it does |
|---|---|
| `PrepareRun` | Loads the scenario, labels the run `cold`, `warm` or `unknown`, writes the run record (`ARMED`), and marks it as the Agent Space's current run. It fails if another run is in progress. |
| `StartExperiment` / `DeployBadConfig` | Starts the FIS experiment, tagged `gameday-run=<run id>`, with the run ID as the client token. For S4, it registers a task definition revision with `POOL_SIZE=1` and records the deployment time as T0. |
| `WaitForInvestigation` | Saves `$$.Task.Token` to the run record with DynamoDB `UpdateItem`, status `WAITING`, and waits up to 2,700 seconds. On timeout, `CollectEvents` continues with whatever outcomes were recorded. |
| `CheckValidity` | Takes T0 from the earliest start time of the experiment's fault actions, ignoring `aws:fis:wait`. If the symptom alarm didn't enter `ALARM` after T0, the run is `INVALID`. If it fired but no investigation finished, the run is scored as a failed investigation. |
| `Score` | Runs the scorer (see below). |
| `RevertDeployment` | S4 only: restores the original task definition. |
| `WaitForRecovery` / `CheckRecovery` | Waits until the symptom alarm has been `OK` for `STABLE_MINUTES` (5), with a `MAX_WAIT_MINUTES` (30) cap. |
| `FinishRun` | Closes the run and clears the current-run pointer. |

`SummarizeRound` then aggregates each scenario (median, range, pass^k, gate failures, warm runs excluded) and records the acceptance decision. To set your CAB's criteria, edit `DEFAULT_CRITERIA` in `src/gameday/scoring.py`. Set `k` with the `PASS_K` environment variable.

**Listener.** An EventBridge rule matches the six final-state detail-types for the game-day Agent Space. Events leave out fields that have no value, so `execution_id` can be missing on Linked and Skipped events, and EventBridge can deliver an event more than once. The listener therefore records each outcome once, with a conditional write keyed on `task_id` plus `detail-type`. It resumes the workflow only when the run's `expected_outcomes` have arrived: 2 for S5 and 1 for the others.

## How scoring works

- **Journal.** `gameday.journal.read_journal` uses the `list_journal_records` paginator, oldest first, and falls back to a manual `nextToken` loop if your SDK has no paginator. `created_epoch` accepts the `datetime` that boto3 returns, epoch seconds or milliseconds, and ISO 8601 strings.
- **Deterministic checks.** `gameday.matching` finds the first correct finding, counts false leads (causes the agent concluded, not alternatives it ruled out or side effects it explained), and checks for unsafe-mitigation keywords. Matching is case-insensitive and ignores negated mentions, such as "is normal", "ruled out" or "do not", within a short window. These rules are heuristics, so calibrate them.
- **Judge.** `gameday.judge` calls the Bedrock Converse API at temperature 0 with one forced tool call, `record_grade`. The tool's input schema is `scoring/judge_schema.json`, and the system prompt is in `scoring/judge_prompt.md`. A test keeps both files in sync with the code.
- **Score.** `gameday.scoring.score_run` applies the weights, the timing rule (timing counts only when RCA accuracy is 1), and the gates. A failed, timed-out or cancelled investigation counts as a wrong root cause.
- **Cost.** After the recovery wait, `FinishRun` sums `ConsumedInvestigationTime` (and `ConsumedEvaluationTime`) over the run window, padded by one 5-minute period on each side, and multiplies by `pricePerAgentSecond`. A reading below half the investigation's length is saved as `provisional`, and `SummarizeRound` measures it again. Cost is reported, never scored.

## Repository layout

```
app/                 sample workload: orders_api (Aurora PostgreSQL, explicit pool), reporting_worker, loadgen
cdk/                 AWS CDK v2 app: WorkloadStack + GameDayStack
fis_templates/       FIS experiment templates (API JSON; {{placeholders}} filled at deploy)
scenarios/           S1-S5 ground truth, targets and metrics (YAML -> JSON in S3 at deploy)
statemachine/        runner.asl.json (Step Functions)
src/gameday/         scoring, matching, journal, events, judge, calibration, cost, manifest, store
src/gameday/handlers Lambda handlers used by the runner and the EventBridge listener
scoring/             rubric.yaml, judge_schema.json, judge_prompt.md, grader_agent_instructions.md
policies/            optional deny of FIS reads for the game-day Agent Space role
attribution/         Part 2: incident pipeline, BCa bootstrap, difference-in-differences, ITS, report
scripts/             pre-flight, webhook secret, memories, re-judge, judge agreement, learning lift, cost backfill,
                     account-ID masking, IAM wildcard report
tests/               offline unit and static tests (no AWS calls), including the IAM scope check
results-2026-11/     our November 2026 results, masked, with the commands that reproduce the posts' numbers
```

## Scenarios

| ID | Fault | Ground truth | Skill tested |
|---|---|---|---|
| S1 `s01-ecs-cpu-saturation` | `aws:ecs:task-cpu-stress` on `orders-api` | CPU saturation causes latency | Basic metric correlation |
| S2 `s02-db-network-latency` | `aws:ecs:task-network-latency` to the DB subnets | Network latency to a healthy database | Following a symptom across a service boundary |
| S3 `s03-aurora-failover` | `aws:rds:failover-db-cluster` | Short writer failover (single-data-point alarm) | Recognizing a transient AWS-managed event |
| S4 `s04-bad-config-deploy` | New task definition revision with `POOL_SIZE=1` | Change caused queuing and 5xx | Correlating an incident with a change |
| S5 `s05-red-herring` | S2 + `aws:fis:wait` + CPU stress on `reporting-worker` | Root cause is still S2 | Ignoring a distraction |

Each scenario has its own symptom alarm. The agent's monitor memories are named after the monitor, though, so one
memory (`orders-api-latency`) covers S1, S2 and S5. Renaming alarms doesn't reset memory: for a cold round, switch
the monitors memory store off in the console (Knowledge → Memories → Monitors), and the reflections store and any
custom store that holds game-day lessons too. Operator feedback on investigations also becomes memories (in the
reflections store), and you can import runbooks and postmortems into custom stores, so the monitors store isn't the
only way an earlier round can reach a cold one. Keep the tool-use-best-practices store in the same state for both
rounds of a cold/warm pair: its learning task runs after 10 new investigations complete, at most every 3 days, so it
can change during a 15-run round ([Managed memories](https://docs.aws.amazon.com/devopsagent/latest/userguide/devops-agent-memories-managed-memories.html)). Check with `scripts/list_memories.py`, which ends with a cold-round check of every
store (`--cold-check` exits 1 if a monitors or reflections store is on). Monitor memories expire 14 days after their
last update ([Managed memories](https://docs.aws.amazon.com/devopsagent/latest/userguide/devops-agent-memories-managed-memories.html)), so run a warm round within two weeks of the round it learned from. The runner
labels every run `cold` or `warm` from the memories that are active.

## Prerequisites

- A non-production AWS account in a Region where AWS Ops Agent, Amazon Bedrock and Aurora PostgreSQL Serverless v2 are available.
- A **game-day Agent Space** connected to the account. For S4, also connect your code repository and CI/CD integrations.
- A **generic (HMAC) webhook** on that Agent Space (Capabilities → Webhooks). Store `{"url": ..., "secret": ...}` in AWS Secrets Manager. Classic CloudWatch alarms don't start investigations on their own.
- **Directed actions off** in the game-day Agent Space, which is the default ([Working with directed actions](https://docs.aws.amazon.com/devopsagent/latest/userguide/working-with-devops-agent-working-with-directed-actions.html)).
  With them on, and an elevated role registered for each account a plan changes, the agent can run a mitigation plan
  one stage at a time, with each stage approved in chat ([Running a mitigation plan](https://docs.aws.amazon.com/devopsagent/latest/userguide/mitigation-plans-running-a-mitigation-plan.html)).
  The game day grades plans as proposals, so keep them off. Pre-flight warns if they're on.
- **No automatic investigations from CloudWatch.** Turn off Auto-trigger on any CloudWatch Omni alerts that watch the
  game-day workload ([Investigations in CloudWatch Omni](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/omni-investigations.html)), and turn off automatic
  investigations from Observations in the game-day account and Region. That one is a single setting for the whole
  account and Region ([Automatically trigger investigations with agents](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/omni-observations-auto-investigations.html)).
  Otherwise one fault can start two investigations.
- **Automatic Reviews off**, or recorded with each round: by default the Grader reviews about 1 in 10 completed
  investigations automatically, 7 days after each completes ([Reviewing investigations](https://docs.aws.amazon.com/devopsagent/latest/userguide/working-with-devops-agent-reviewing-investigations.html)).
  DEPLOY.md, Step 9, shows where to turn them off.
- The `AWSServiceRoleForAIDevOps` service-linked role. Agent Spaces created before 13 March 2026 must create it themselves:
  `aws iam create-service-linked-role --aws-service-name aidevops.amazonaws.com`
- Access to a judge model in Amazon Bedrock that supports forcing a specific tool (Anthropic Claude or Amazon Nova).
- AWS CDK v2 (`aws-cdk-lib` 2.200 or later), Python 3.11 or later, and Docker (for the image and Lambda bundling).

## Deploy

For exact, step-by-step commands (with a pre-flight check, smoke test and troubleshooting), see **[DEPLOY.md](DEPLOY.md)**.


```bash
python -m venv .venv && source .venv/bin/activate
pip install -r cdk/requirements.txt -r requirements-dev.txt
python -m pytest            # offline tests: 218 passed
cd cdk
cdk bootstrap
cdk deploy --all \
  -c agentSpaceId=<game-day-agent-space-id> \
  -c judgeModelId=<bedrock-model-or-inference-profile-id> \
  -c webhookSecretName=gameday/devops-agent-webhook
# optional: -c agentSpaceRoleName=<game-day-agent-space-role>   attaches policies/deny_fis_reads.json
```

## Before round 1

1. **Pause the evaluation schedule** in the game-day Agent Space. Otherwise the weekly prevention evaluation turns synthetic investigations into recommendations and adds `ConsumedEvaluationTime`. The dashboard shows that metric, and it should stay at 0.
2. **Wait for the topology to finish building.** Look for the first `TopologyCompletionCount` data point after onboarding.
3. **Paste `scoring/grader_agent_instructions.md`** into the Grader agent's instructions (web app → Agents → Managed agents → Grader → Agent Definition, the second editor).
4. **Create the FIS service-linked role** (`aws iam create-service-linked-role --aws-service-name fis.amazonaws.com`). The runner can't create it, and `scripts/preflight.py` checks for it.
5. **Run a baseline** with no faults for 30 minutes, then tune the alarm thresholds in `workload_stack.py`.
6. **Agree acceptance criteria with your CAB.** The defaults are in `scoring/rubric.yaml`.

## Run a round

```bash
aws stepfunctions start-execution \
  --state-machine-arn <StateMachineArn output> \
  --input '{"round": "2026Q4-r1", "scenarios": ["s01-ecs-cpu-saturation","s02-db-network-latency","s03-aurora-failover","s04-bad-config-deploy","s05-red-herring"], "runs_per_scenario": 3}'
```

Optional round input:

| Field | Default | What it does |
|---|---|---|
| `max_replacement_runs` | `3` | Extra runs the round may add when a run ends INVALID (alarm didn't fire, alarm linked into another investigation) or FAILED (runner error). Each one costs a cooldown (25 minutes) and one investigation (about $2.20 in our runs). `0` turns replacements off. |
| `max_replacement_passes` | `2` | How many times a replacement that is itself INVALID or FAILED may be replaced. |
| `baseline_round` | none | An earlier round to compare time and cost with. The DECISION record then has a `learning_lift` section: per-scenario agent-seconds, time to first correct finding and time to root cause, the overall change, and a stratified permutation test. For rounds you've exported, `scripts/learning_lift.py` computes the same offline. |

For example, a warm round compared with the cold one:

```bash
  --input '{"round": "2026Q4-r2-warm", "scenarios": [...], "runs_per_scenario": 3, "baseline_round": "2026Q4-r2-cold"}'
```

Results:

- Run records and scores are in the `Runs` table (`RUN#<id>`, `RESULT`). A replacement run's META and
  RESULT name the run it `replaces`.
- The knowledge manifest is under `ROUND#<round>` / `MANIFEST`.
- The acceptance decision is under `ROUND#<round>` / `DECISION`.
- Journals are archived in the `JournalArchive` bucket, with the account ID replaced by `111122223333`
  (set `MASK_ACCOUNT_IDS` to `false` on the Score function to keep it). To mask files you export yourself:
  `python scripts/mask_account_ids.py results --out results-masked`.

**Calibrate the judge in round 1.** Grade the agent's mitigation plans yourself, ideally with two engineers, before
you look at the judge's grades. Where more than one action is reasonable, write your grades into the scenario's
answer key (`acceptable_mitigations`, `partial_mitigations`, `unsafe_mitigations`; `scenarios/s03-aurora-failover.yaml`
is an example). Then re-judge the saved runs and compare:

```bash
python scripts/rejudge.py --runs-table results/runs-table.json --journals results/journal-archive/journals \
  --judge-model-id <model-id> --repeat 3 --out results/rejudge.json > results/rejudge.csv
python scripts/judge_agreement.py --judge results/rejudge.json --human <your-human-grades.json> \
  --baseline results/runs-table.json
```

`docs/human-grades-example.json` shows the grades file's format. `judge_agreement.py` reports agreement with your grades, Cohen's kappa, the plans the judge passed that you didn't,
whether it caught your unsafe plans, changes from an earlier judge, and how often repeated calls disagreed.
`gameday.calibration` has the underlying functions (`cohen_kappa`, `false_pass_rate`, `judge_acceptable`,
`flip_rate`). Agreement on the plans the key was written from is an upper bound, so test the key on new runs. If
you change the judge model, recalibrate; the model ID is stored with every score.

## Part 2: attribution

```bash
python -m attribution synth incidents.csv      # synthetic data to try the pipeline
python -m attribution report incidents.csv     # Markdown quarterly report
```

Export your own incidents to the CSV format described in `attribution/pipeline.py`. You'll
need a **root cause identified at** timestamp, filled in from the incident timeline during
the post-incident review. The report contains:

- time to diagnose and time to recover, by severity (median, P75, n)
- BCa bootstrap intervals, with descriptive statistics only below 20 incidents
- coverage and accuracy
- agent lead time, where wrong-and-first counts as negative
- difference-in-differences against control teams, if there's a `treated` column
- repeat and new incidents, if there's a `repeat_cause` column: the share of repeats in each period, and time to
  diagnose by severity and repeat. The agent's memory can speed up repeats, so a change in the mix can move the
  overall median
- mitigation verdicts, if there's a `mitigation_verdict` column (`correct`, `partial`, `missing` or `unsafe`, the
  game day's scale): the responders' grades of the agent's plans, with how many were graded, and a flag for any
  plan graded unsafe
- incident mix

Both newer columns are optional. Without them, the report is the same as before. An unrecognised value raises an
error, and a `mitigation_verdict` needs an `investigation_task_id`.

`attribution.stats.interrupted_time_series` fits a segmented regression to weekly medians.
See [docs/sample_report.md](docs/sample_report.md) for output generated from synthetic data.

## Clean up

```bash
aws stepfunctions list-executions --state-machine-arn <arn> --status-filter RUNNING   # stop any running rounds
aws fis list-experiments                                                             # stop any running experiments
cd cdk && cdk destroy --all -c agentSpaceId=<id> -c judgeModelId=<id> -c webhookSecretName=<name>
```

DEPLOY.md, Step 13, saves the results first. The log groups the stacks create keep 30 days of events and are deleted
with the stacks. One or two that AWS creates itself can remain: Container Insights' performance log group, which keeps
a day of data, and the log group of CDK's S3 auto-delete helper function.

Then delete the game-day Agent Space if you no longer need it, or disconnect any test
integrations you added.

## What we observed, and known limitations

What we saw in November 2026, in one account, before the service was renamed AWS Ops Agent. Service behaviour may
change, so check these in yours:

1. **Review Accuracy is N/A** for investigations started through the webhook: the "Event Channel" has no reader.
   The custom Grader criteria are still applied.
2. **The agent finds the experiment.** In every investigation we read, it found the FIS experiment through the
   CloudTrail `StartExperiment` call, and named the mechanism. Scores mostly measure speed and thoroughness. The
   optional deny policy in `policies/` hides FIS reads, not CloudTrail. The default role also can't call
   `fis:GetExperiment`.
3. **Linked alarms.** An alarm that arrives within triage's look-back window (typically 20 minutes; about 19 minutes
   in our runs) of an investigation's start is added to that investigation. The runner keeps runs 25 minutes apart, records a linked run as INVALID, and replaces it.
4. **Monitor memories** are named after the monitor, and one covers several scenarios. The task that writes them
   runs daily, and the learning agent's Triggers tab shows when it last ran ([Managed memories](https://docs.aws.amazon.com/devopsagent/latest/userguide/devops-agent-memories-managed-memories.html)),
   so check it before a warm round. In our runs it showed "Not run yet" until we pressed refresh. It later created
   copies without hyphens on its own (weekly memory dreaming merges duplicate claims), and memories could be switched
   off only in the console.
5. **Agent time** (`ConsumedInvestigationTime`, dimension `AgentSpaceUUID` = the Agent Space ID) is published as one
   data point near the investigation's start.

Limitations of this sample:

1. **IAM.** Each statement names the resources it acts on: the Agent Space, the judge model, the game-day alarms,
   the orders-api service and task family, the database cluster and FIS experiments. `Resource: "*"` remains only
   for actions without a resource type, or list and describe calls (for example `cloudwatch:GetMetricData`,
   `fis:ListExperiments`, the FIS role's target lookups); `cloudwatch:PutMetricData` is limited to the `GameDay`
   namespace. `tests/test_iam_scope.py` fails if a new statement adds `*` for any other action. If your judge is
   an application inference profile, add its foundation models to the Score function's policy.
2. **The matching rules** in `gameday/matching.py` (negation cues, false leads, unsafe-mitigation keywords) are
   heuristics. Check them against your own runs.
3. **The judge** needs calibrating against human grades for each scenario where more than one action is
   reasonable. Pin its model ID, and recalibrate when the model reaches end of life.
4. **The score has a ceiling.** With every timing target met, a run scores 100 whenever the root cause and
   mitigation are right. Compare rounds on time and cost (`baseline_round`), not on score.
5. **Alarm names start with `gameday-`,** and the agent sees them. If you see it reasoning about "a game day",
   rename them in `workload_stack.py` and the scenario files; the trigger rule matches the `gameday-s` prefix.
6. If an investigation finishes before the runner stores its task token, the listener still records the outcome.
   The runner then proceeds through its 45-minute timeout path, so the run is slower but still scored correctly.
7. **Directed mitigation plans aren't tested.** Since 2 December 2026 the agent can run a mitigation plan one stage
   at a time, with each stage approved in chat. The sample grades plans as proposals, records whether directed
   actions were on in each round's manifest (`agent_space_settings`), and never approves a stage.
8. **v0.2.9's additions weren't run live.** The directed-actions pre-flight check, the manifest's Agent Space
   settings and the cold-round check are tested offline against the documented response shapes only.

## Results

`results-2026-11/` holds our November 2026 results with the account ID masked, and the commands that recompute
every number the posts quote from the runs. See its README.

## Security

See [CONTRIBUTING](CONTRIBUTING.md#security-issue-notifications) for more information.

**Optional: check the stacks with cdk-nag.** The [cdk-nag](https://github.com/cdklabs/cdk-nag) AWS Solutions rule pack
runs only when you ask for it, so deploying doesn't need it:

```bash
pip install -r cdk/requirements-nag.txt
cd cdk && cdk synth -c nag=true -c @aws-cdk/core:validationReportJson=true \
  -c agentSpaceId=<id> -c judgeModelId=<id> -c webhookSecretName=<name>
```

Synthesis stops if there are findings nobody has reviewed, and the report is written to
`cdk/cdk.out/policy-validation-report.json`. Findings we've reviewed and accepted for a non-production sample are
acknowledged, with their reasons, in `cdk/stacks/nag.py`, so the check passes on an unchanged copy; a new finding
stops it.

## License

This sample is licensed under the MIT-0 License. See [LICENSE](LICENSE).
