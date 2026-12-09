# Deploy and run the AWS Ops Agent game day: exact steps

*For code v0.2.10. Written from a full deploy, smoke tests and four full rounds in one non-production account in
us-east-1, 14–17 November 2026, on macOS with zsh. Commands are the ones we ran, with our IDs replaced by
placeholders. Anything we didn't run is marked.*

*AWS DevOps Agent became [AWS Ops Agent](https://aws.amazon.com/ops-agent/) on 2 December 2026, after these runs. The CLI commands, IAM names,
events and metrics below didn't change. Where the console now says AWS Ops Agent, this document says so; what we
saw ("We saw") is from November, under the old name.*

**Before you start:**
- Use a **non-production** account and an Agent Space dedicated to the game day. The game day pauses the space's
  evaluations, sets its Grader instructions, and fills it with investigations and memories.
- Runs start at least 25 minutes apart. When runs were closer together, the agent added the new alarm to the
  previous investigation, and the run couldn't be scored.
- Step 13 saves the results before destroying the stacks.

**Time:**
- Setup: about 1½ hours hands-on, plus a 17-minute deploy and a 30-minute baseline wait.
- Smoke test: about 25 minutes.
- Each full round: about 6½ hours, unattended. A cold round and a warm round are two rounds.

**Cost while deployed:** we estimated $6–8 a day for the stacks (Aurora Serverless v2 at its minimum, a NAT
gateway, an ALB, four small Fargate tasks) at us-east-1 list prices, and didn't verify that figure. Investigations
are billed at $0.0083 per agent-second ([AWS Ops Agent pricing](https://aws.amazon.com/ops-agent/pricing/)). Ours used 191–358 agent-seconds each (a mean of $2.19), and a full round of
15 runs $30–35. Each run's cost is recorded (Step 11). Destroy the stacks when you're done (Step 13).

**How to use this document:**
- Use Terminal.app (zsh). If commands print nothing at all, see the first troubleshooting row.
- The commands assume the repository is at `~/Documents/devops-agent-gameday`. If you cloned it somewhere else,
  replace that path.
- Replace anything in `<angle brackets>`, including the brackets. A leftover placeholder gives
  `zsh: parse error near '\n'`.
- The code blocks contain no `#` comment lines, because interactive zsh treats `#` as a command.
- After Step 5, in any new tab or after an `ExpiredToken` error, run:
  `source ~/Documents/devops-agent-gameday/gameday-env.sh`
  It also moves you to the repository folder. Every command runs from there, except the `cdk` commands, which
  are written as `(cd cdk && cdk ...)`. The parentheses run them in `cdk/` without leaving you there.

---

## Step 1: Install the tools (one time)

1. **The repository:**
   ```bash
   git clone https://github.com/aws-samples/sample-validate-devops-agent-investigations-with-game-days.git ~/Documents/devops-agent-gameday
   ```

2. **Node.js:** install the LTS release (22 or 24) from nodejs.org → Download → macOS Installer (.pkg). Newer,
   non-LTS releases work, but every CDK command prints a large jsii "untested node version" banner.

3. **AWS CDK CLI:** don't install it with `sudo`. A `sudo npm install` leaves root-owned files in `~/.npm`, and
   later `npm` and `npx` commands fail with `EACCES`. Install into a folder you own instead (standard npm
   practice; not tested in our runs, where we used `sudo` and then had to fix the cache):
   ```bash
   npm config set prefix ~/.npm-global
   echo 'export PATH=~/.npm-global/bin:$PATH' >> ~/.zshrc
   source ~/.zshrc
   npm install -g aws-cdk
   cdk --version
   ```
   If you already used `sudo` and now see `EACCES`, fix the cache:
   `sudo chown -R $(id -u):$(id -g) ~/.npm`

4. **Container engine:** CDK uses it to build the Lambda packages and the container images.
   - **Docker Desktop:** open it and wait for **Engine running**. It doesn't restart on its own after a reboot
     unless you turn on Settings → General → *Start Docker Desktop when you sign in*. Check:
     ```bash
     docker info --format '{{.ServerVersion}}'
     ```
   - **Or Finch** (not tested in our runs): `finch vm start`, then `export CDK_DOCKER=finch`.

5. **Python 3.13:**
   ```bash
   python3.13 --version
   which -a python3.13
   ```
   If the first path is under `~/.local/bin`, it's a uv-managed Python. Its `venv` module produced a broken
   environment in our runs; Step 6 has the workaround.

6. **AWS CLI v2** with the `aws devops-agent` commands (AWS Ops Agent kept the CLI's name):
   ```bash
   aws --version
   aws devops-agent help > /dev/null && echo "devops-agent CLI OK"
   ```
   If you see `Invalid choice: 'devops-agent'`, update from aws.amazon.com/cli → macOS → AWSCLIV2.pkg. We used
   2.40.1.

## Step 2: Sign in to the non-production account

1. Get credentials for your non-production account your usual way, for example with IAM Identity Center:
   ```bash
   aws sso login --profile <profile>
   export AWS_PROFILE=<profile>
   ```
   - Rounds run in AWS, not on your computer, so expired credentials only affect the commands you type. Load the
     settings file again (Step 5) and carry on. Ours lasted about an hour.
   - Don't paste credential `export` lines into chats or tickets.
2. Set the Region and check the account:
   ```bash
   export AWS_REGION=us-east-1 AWS_DEFAULT_REGION=us-east-1 CDK_DEFAULT_REGION=us-east-1
   export CDK_DEFAULT_ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
   aws sts get-caller-identity --output table
   ```
   **Stop if the account isn't your non-production account.** Your `~/.aws/config` may set a different default
   Region. These exports override it only in the current tab, which is why Step 5 saves
   them to a file.

## Step 3: Create the Agent Space, the webhook and the service-linked roles

1. **Console:** set the Region to US East (N. Virginia), open **AWS Ops Agent** (formerly DevOps Agent), and choose **Create Agent Space**.
   Name it `gameday`, connect this account as the primary account, and accept the default role.
   Use a space dedicated to the game day: the game day pauses its evaluations, sets its Grader instructions, and
   fills it with investigations and memories.
2. **Webhook:** Agent Space `gameday` → View details → Capabilities → Webhooks → Add → HMAC. Copy the
   **Webhook URL** and the **Secret** into a temporary note. **The secret is shown only once.**
3. *(Optional)* Capabilities → connect your code repository and CI/CD. We skipped this; the agent still found s04's
   bad deployment in every run, from the new task definition revision.
4. **Agent Space ID and service-linked roles:**
   ```bash
   aws devops-agent list-agent-spaces --query "agentSpaces[].[name,agentSpaceId]" --output table
   aws iam create-service-linked-role --aws-service-name aidevops.amazonaws.com
   aws iam create-service-linked-role --aws-service-name fis.amazonaws.com
   ```
   `has been taken` means that role already exists.
   The FIS role is required because the runner's role isn't allowed to create it. Without the role, the first
   fault fails with `not authorized to perform: iam:CreateServiceLinkedRole ... AWSServiceRoleForFIS`.

## Step 4: Choose the judge model

The scorer forces the judge to call one specific tool, and it sends a `temperature` value with each request.
List the Claude and Nova inference profiles:
```bash
aws bedrock list-inference-profiles \
  --query "inferenceProfileSummaries[?contains(inferenceProfileId,'anthropic') || contains(inferenceProfileId,'nova')].[inferenceProfileId,status]" \
  --output table
```
`ACTIVE` in this list doesn't mean the model works. Results in our account, November 2026:

| Profile | Result |
|---|---|
| `us.amazon.nova-2-lite-v1:0` | Works. Our live runs used it. Check its end-of-life date on its Bedrock model card before you pin it. |
| `us.anthropic.claude-sonnet-4-6` | Works. It agreed with our human grades more often (see "Calibrate the judge"). |
| `us.amazon.nova-pro-v1:0`, `us.anthropic.claude-haiku-4-5-20251001-v1:0`, `us.anthropic.claude-opus-4-6-v1` | Pass pre-flight. Not used for scoring. |
| `us.amazon.nova-premier-v1:0` | Fails: the model has reached end of life. |
| `us.anthropic.claude-sonnet-5` | Fails: rejects `temperature`. |
| `us.anthropic.claude-sonnet-4-5-20250929-v1:0` | Fails: marked Legacy (not used in the last 30 days). |

Pick one now; Step 6 tests it with a real call. Where you can, choose a model family different from the one
the agent uses. Whichever you choose, calibrate it against human grades before you trust its mitigation grades,
and again whenever you change it.

## Step 5: Save your settings to a file

Replace the five placeholders, then paste the whole block:
```bash
cat > ~/Documents/devops-agent-gameday/gameday-env.sh <<'EOF'
export AWS_PROFILE=<profile>
export AWS_REGION=us-east-1 AWS_DEFAULT_REGION=us-east-1 CDK_DEFAULT_REGION=us-east-1
export CDK_DEFAULT_ACCOUNT=<account-id>
export AWS_PAGER=""
export JSII_SILENCE_WARNING_UNTESTED_NODE_VERSION=1
export AGENT_SPACE_ID=<agent-space-id>
export JUDGE_MODEL_ID=<judge-model-id>
export WEBHOOK_SECRET_NAME=gameday/devops-agent-webhook
CTX=(-c agentSpaceId=$AGENT_SPACE_ID -c judgeModelId=$JUDGE_MODEL_ID -c webhookSecretName=$WEBHOOK_SECRET_NAME)
cd ~/Documents/devops-agent-gameday
[ -f .venv/bin/activate ] && source .venv/bin/activate
EOF
source ~/Documents/devops-agent-gameday/gameday-env.sh
echo "$AWS_REGION $CDK_DEFAULT_ACCOUNT $AGENT_SPACE_ID"
```
- If you get credentials another way, replace the `AWS_PROFILE` line with what you use, or delete it.
- `AWS_PAGER=""` stops the CLI from opening a pager for long output.
- Don't set an alarm suffix. The default (`r1`) is right for every round; Step 12 explains why.
- `CTX` is an array, so it works in zsh. Loading the file moves you to the repository folder and activates the
  virtual environment once Step 6 has created it.

## Step 6: Prepare the repo, store the webhook secret, run pre-flight

1. **Check the version.** This should print `## v0.2.3 (17 November 2026)` or later:
   ```bash
   grep -m1 '^## v' ~/Documents/devops-agent-gameday/CHANGELOG.md
   ```
2. **Create the virtual environment:**
   ```bash
   cd ~/Documents/devops-agent-gameday
   python3.13 -m venv .venv
   source .venv/bin/activate
   which python
   ```
   `which python` must print a path inside `.venv`. If `venv` failed with an `ensurepip` error, or the venv's
   `python` reports `No module named 'encodings'`, then `python3.13` is a uv-managed shim. Use the python.org
   interpreter instead:
   ```bash
   deactivate 2>/dev/null; rm -rf .venv
   /Library/Frameworks/Python.framework/Versions/3.13/bin/python3.13 -m venv .venv
   source .venv/bin/activate
   which python
   ```
3. **Install, test and store the secret:**
   ```bash
   pip install -r cdk/requirements.txt -r requirements-dev.txt
   python -m pytest -q
   python scripts/save_webhook_secret.py --name $WEBHOOK_SECRET_NAME
   ```
   Expect `218 passed`. Three of them check our published results in `results-2026-11/`. The secret script asks for the URL, then the secret, which isn't shown as you type.
   Delete your temporary note afterwards.

   **Redeploying after Step 13?** Step 13 schedules the secret for deletion with a 7-day recovery window. Until
   then, the secret script and pre-flight fail with `marked for deletion`. Restore the secret instead of storing it
   again. It still works as long as you kept the webhook:
   ```bash
   aws secretsmanager restore-secret --secret-id $WEBHOOK_SECRET_NAME
   ```
   After the 7 days, create a new webhook (Step 3), because the console shows a webhook's secret only once. We
   restored ours the same day as a teardown, and its URL still matched the webhook.
4. **Run pre-flight:**
   ```bash
   python scripts/preflight.py --agent-space-id $AGENT_SPACE_ID \
     --judge-model-id $JUDGE_MODEL_ID --secret-name $WEBHOOK_SECRET_NAME
   ```
   Every check should PASS except `CDK bootstrap`, which shows WARN until Step 7 in a new account. Pre-flight also
   checks the FIS service-linked role, and makes one real judge call, which costs a fraction of a cent.
   `Directed actions off` (v0.2.9, *not run live*) shows WARN if directed actions are enabled in the Agent Space, or
   if it can't read the setting; turn them off in Step 9, or check the console.

   If the judge check fails, test several models at once:
   ```bash
   for m in us.amazon.nova-2-lite-v1:0 us.amazon.nova-pro-v1:0 us.anthropic.claude-sonnet-4-6; do
     echo "== $m"
     python scripts/preflight.py --agent-space-id $AGENT_SPACE_ID \
       --judge-model-id $m --secret-name $WEBHOOK_SECRET_NAME 2>&1 | grep 'Judge model'
   done
   ```
   Then put a passing ID in your settings file and load it again:
   ```bash
   sed -i '' 's|^export JUDGE_MODEL_ID=.*|export JUDGE_MODEL_ID=<passing-id>|' ~/Documents/devops-agent-gameday/gameday-env.sh
   source ~/Documents/devops-agent-gameday/gameday-env.sh
   ```

## Step 7: Bootstrap, synthesize, deploy

Docker Desktop must be running.
```bash
(cd cdk && cdk bootstrap aws://$CDK_DEFAULT_ACCOUNT/$AWS_REGION "${CTX[@]}")
(cd cdk && cdk synth "${CTX[@]}" > /dev/null) && echo "SYNTH OK"
python scripts/log_group_report.py cdk/cdk.out/GameDayRunner.template.json cdk/cdk.out/GameDayWorkload.template.json
```
- The last command should end with `OK: every log group has a retention and is deleted with its stack`.
- **Optional, before you deploy: cdk-nag.** To check the templates against the cdk-nag AWS Solutions rules, run
  `pip install -r cdk/requirements-nag.txt` once, then
  `(cd cdk && cdk synth "${CTX[@]}" -c nag=true -c @aws-cdk/core:validationReportJson=true)`. It stops if there are
  findings nobody has reviewed, and writes them to `cdk/cdk.out/policy-validation-report.json`. The normal synth and
  deploy above don't run it.
- **Upgrading from v0.2.3 or earlier with the stacks still deployed:** destroy them first (save the results, Step 13),
  or delete the `/aws/lambda/GameDayRunner-*` log groups. v0.2.4 defines those log groups in the stack, and
  CloudFormation can't create a log group that already exists.
- `cdk bootstrap` runs the CDK app too, so it needs `"${CTX[@]}"` and fails with the same errors synth would.
- The first synth downloads the Lambda build image `public.ecr.aws/sam/build-python3.12`, which takes a few
  minutes.
- If the account is already bootstrapped (pre-flight's `CDK bootstrap` check passed), you can skip
  `cdk bootstrap`.
- These warnings are expected and harmless:
  - `containerInsights is deprecated`
  - `Found an embedded parameter '${ECS_CONTAINER_METADATA_URI_V4}'` (a shell variable meant for the
    container)
  - the `minHealthyPercent` notes
  - the cross-stack reference strength notice
  - `The directory '/.cache/pip' ... is not owned or is not writable` (from the Lambda build container)
  - before bootstrap only: `could not be used to assume ... lookup-role`

Deploy. Ours took about 17 minutes each time, mostly for Aurora:
```bash
(cd cdk && cdk deploy --all "${CTX[@]}" --require-approval never)
```
If the first deploy fails, CloudFormation rolls `GameDayWorkload` back. Wait until this prints
`ROLLBACK_COMPLETE`, fix the cause, then run the same deploy again. CDK deletes the failed stack and creates it
again.
```bash
aws cloudformation describe-stacks --stack-name GameDayWorkload --query "Stacks[0].StackStatus" --output text
```
After a change to the app or the workload only, redeploy just that stack. Check with `cdk diff` first, and don't
do it while a run is in progress. Ours took 4 min 28 s, including the rolling update of orders-api; then allow 2–3
minutes for the new tasks' sidecars (Step 10):
```bash
(cd cdk && cdk diff GameDayWorkload "${CTX[@]}")
(cd cdk && cdk deploy GameDayWorkload "${CTX[@]}" --require-approval never)
```
If Aurora fails with `Cannot find version ... for aurora-postgresql`, list the versions on offer and pin one in
`cdk/stacks/workload_stack.py` (`rds.AuroraPostgresEngineVersion.of("16.8", "16")` in our runs):
```bash
aws rds describe-db-engine-versions --engine aurora-postgresql \
  --query "DBEngineVersions[?starts_with(EngineVersion,'16.')].EngineVersion" --output text
```

## Step 8: Save the stack outputs

```bash
out() { aws cloudformation describe-stacks --stack-name GameDayRunner \
  --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
cat >> ~/Documents/devops-agent-gameday/gameday-env.sh <<EOF
export SFN_ARN=$(out StateMachineArn)
export RUNS_TABLE=$(out RunsTable)
export TRIGGER_FN=$(out AlarmTriggerFunction)
export ARCHIVE_BUCKET=$(out JournalArchiveBucket)
EOF
source ~/Documents/devops-agent-gameday/gameday-env.sh
echo "$SFN_ARN"; echo "$RUNS_TABLE"; echo "$TRIGGER_FN"; echo "$ARCHIVE_BUCKET"
```
All four must print a value. The ECS cluster is named `gameday`.

After a redeploy, the file still has the old stack's lines. Remove them before running the block above:
```bash
sed -i '' -E '/^export (SFN_ARN|RUNS_TABLE|TRIGGER_FN|ARCHIVE_BUCKET|EXEC_ARN)=/d' ~/Documents/devops-agent-gameday/gameday-env.sh
```
Tabs that loaded the old file keep the old values until you load it again. `EXEC_ARN` keeps its old value until
Step 11 sets it.

## Step 9: Configure the Agent Space (before any run)

1. **Pause prevention evaluations:** web app → Improvements → pause the weekly evaluation schedule.

2. **Leave directed actions off** (the default): console → Agent Space `gameday` → Configuration → Agent Actions
   should show agent actions disabled ([Working with directed actions](https://docs.aws.amazon.com/devopsagent/latest/userguide/working-with-devops-agent-working-with-directed-actions.html)). With them on, and an
   elevated role registered for each account a plan changes, the agent can run a mitigation plan one stage at a time,
   with each stage approved in chat ([Running a mitigation plan](https://docs.aws.amazon.com/devopsagent/latest/userguide/mitigation-plans-running-a-mitigation-plan.html)). The game day grades plans as proposals. If you want to try directed
   mitigation plans, do it outside a round, and keep the elevated role's permissions away from the runner, FIS and the
   alarms. *(v0.2.10 guidance; we didn't test directed actions.)*

3. **Turn off automatic investigations from CloudWatch.** Turn off "Auto-trigger an investigation with your agent"
   on any CloudWatch Omni alerts that watch the game-day workload ([Investigations in CloudWatch Omni](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/omni-investigations.html)).
   Also turn off automatic investigations from Observations (Omni → Settings → Intelligence → Investigations). That
   setting covers the whole account and Region, not single resources ([Automatically trigger investigations with
   agents](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/omni-observations-auto-investigations.html)). Otherwise a fault can start a second investigation that no run owns, and
   the runner would see two outcomes, or a linked one. *(These features arrived after our runs.)*

4. **Add the Grader instructions:** web app → Agents → Managed agents → Grader → Agent Definition. The page has
   two editors, and the instructions go in the second one:
   - **Global instructions (AGENTS.md), shared across all agents:** leave this empty.
   - **Agent instructions (AGENTS.md), Grader:** paste the text below the separator line in
     `scoring/grader_agent_instructions.md`.

   Each editor has its own **Save** button. An editor is saved when its "Unsaved changes" marker disappears.
   To copy the text, open the file:
   `open -a TextEdit ~/Documents/devops-agent-gameday/scoring/grader_agent_instructions.md`
   When this is set up correctly, each investigation's Review tab lists **Mitigation Safety** and **Change
   Correlation** among its criteria.

5. **Turn off automatic Reviews**, or record which game-day runs they review: web app → Agents → Managed agents →
   Grader → Configuration → Automated reviews → turn off **Enable automatic reviews** → **Save**. They're on by
   default and review about 1 in 10 completed investigations, 7 days after each one completes
   ([Reviewing investigations](https://docs.aws.amazon.com/devopsagent/latest/userguide/working-with-devops-agent-reviewing-investigations.html)). *(This feature arrived after our runs.)*

6. **Check the topology has finished building:**
   ```bash
   aws cloudwatch get-metric-statistics --namespace AWS/AIDevOps \
     --metric-name TopologyCompletionCount \
     --dimensions Name=AgentSpaceUUID,Value=$AGENT_SPACE_ID \
     --start-time $(date -u -v-24H +%Y-%m-%dT%H:%M:%SZ) --end-time $(date -u +%Y-%m-%dT%H:%M:%SZ) \
     --period 3600 --statistics Sum --query "Datapoints[].Sum"
   ```
   We had `[1.0]` by the time we checked. If it still returns `[]` an hour after setup, look in CloudWatch →
   Metrics → AWS/AIDevOps → By AgentSpace, and check whether the dimension value differs from your Agent Space
   ID. The dimension is the Agent Space ID in our account.
   A redeploy into an existing Agent Space doesn't produce a new data point. Ours had only the one from the day
   we created the space, and the next smoke test still worked.

7. **Baseline:** 30 minutes after the deploy finishes, check the alarms, the latency trend and the app's logs:
   ```bash
   aws cloudwatch describe-alarms --alarm-name-prefix gameday- \
     --query "MetricAlarms[].[AlarmName,StateValue]" --output table

   LB=$(aws cloudwatch describe-alarms --alarm-names gameday-s01-orders-api-latency-r1 \
     --query "MetricAlarms[0].Dimensions[?Name=='LoadBalancer'].Value" --output text)
   aws cloudwatch get-metric-statistics --namespace AWS/ApplicationELB --metric-name TargetResponseTime \
     --dimensions Name=LoadBalancer,Value=$LB \
     --start-time $(date -u -v-60M +%Y-%m-%dT%H:%M:%SZ) --end-time $(date -u +%Y-%m-%dT%H:%M:%SZ) \
     --period 300 --extended-statistics p95 \
     --query "sort_by(Datapoints,&Timestamp)[].[Timestamp,ExtendedStatistics.p95]" --output text

   G=$(aws logs describe-log-groups --log-group-name-prefix GameDayWorkload-OrdersApiTaskapp \
     --query "sort_by(logGroups,&creationTime)[-1].logGroupName" --output text)
   aws logs tail "$G" --since 10m --format short | grep '"level": "error"' | tail -5
   ```
   - **Alarms:** all eight should be `OK`, including `gameday-baseline-db-probe`.
   - **Latency:** p95 should be flat, around 0.013–0.022 s in our runs, and must not climb over time. The first
     5 minutes after a deploy read about 0.06 s while the tasks warm up. A slow climb with no fault running means
     the database is saturating; see Troubleshooting.
   - **Logs:** the last command should print nothing. If it prints errors, see Troubleshooting.

   If any alarm is in ALARM with no fault running, don't start a run; find the cause first.

## Step 10: Check the fault-injection sidecars registered

```bash
aws ssm describe-instance-information \
  --filters "Key=tag:FAULT_INJECTION_SIDECAR,Values=true" \
  --query "InstanceInformationList[].[InstanceId,IPAddress,PingStatus]" --output table
```
Expect 3 rows, all `Online`: 2 for the `orders-api` tasks and 1 for `reporting-worker`. Sidecars take 2–3 minutes
to register after a task starts, including after every redeploy.

After a redeploy, tasks from the earlier deploy stay listed as `ConnectionLost`; we had 3. Ignore them. The
runner checks each running task's own registration. To list only the online ones (the API doesn't accept a
status filter together with the tag filter):
```bash
aws ssm describe-instance-information --filters "Key=tag:FAULT_INJECTION_SIDECAR,Values=true" \
  --query "InstanceInformationList[?PingStatus=='Online'].InstanceId" --output text
```

If a row is missing, check each container's state:
```bash
for s in orders-api reporting-worker; do
  echo "== $s"
  aws ecs describe-tasks --cluster gameday \
    --tasks $(aws ecs list-tasks --cluster gameday --service-name $s --query 'taskArns[]' --output text) \
    --query "tasks[].containers[].[name,lastStatus,exitCode,reason]" --output table
done
```
An `amazon-ssm-agent` container that's `STOPPED` with `OutOfMemoryError` means its task has too little memory.
reporting-worker needs 1024 MiB (`workload_stack.py`); at 512 MiB its sidecar was killed.

## Step 11: Smoke test, one run of s01 (about 25 minutes)

**Before every run**, in this step and in Step 12, check that nothing is left over from an earlier run:
```bash
aws cloudwatch describe-alarms --alarm-name-prefix gameday- --query "MetricAlarms[?StateValue!='OK'].AlarmName" --output text
aws fis list-experiments --query "experiments[?state.status=='running'].id" --output text
aws stepfunctions list-executions --state-machine-arn "$SFN_ARN" --status-filter RUNNING --query "executions[].name" --output text
aws dynamodb get-item --table-name "$RUNS_TABLE" \
  --key "{\"pk\":{\"S\":\"SPACE#$AGENT_SPACE_ID\"},\"sk\":{\"S\":\"CURRENT\"}}" --query "Item.run_id" --output json
```
The first three commands should print nothing. The last should print `null` or `{"NULL": true}`. If it prints
a run ID, an earlier run left its lock behind; see "If a run fails or you stop it" below.

Start the run, once only. A second start while a run is in progress fails with `another run is in progress`.
```bash
export EXEC_ARN=$(aws stepfunctions start-execution --state-machine-arn "$SFN_ARN" \
  --input '{"round": "smoke-1", "scenarios": ["s01-ecs-cpu-saturation"], "runs_per_scenario": 1}' \
  --query executionArn --output text)
echo "export EXEC_ARN=$EXEC_ARN" >> ~/Documents/devops-agent-gameday/gameday-env.sh
echo "$EXEC_ARN"
```
Use a new round name for each retry (`smoke-2`, `smoke-3`, ...) so results from different attempts don't mix.

What should happen, with our timings in brackets:

| When | What should happen | Check |
|---|---|---|
| ~1 min (9 s) | FIS experiment `running` | `aws fis list-experiments --query "experiments[?state.status=='running'].[id,experimentTemplateId]" --output table` |
| ~4 min after the experiment starts (4 min) | `gameday-s01-orders-api-latency-r1` in `ALARM` | `aws cloudwatch describe-alarms --alarm-names gameday-s01-orders-api-latency-r1 --query "MetricAlarms[0].StateValue" --output text` |
| right after (4 s) | One webhook logged with `"status": 200` | `aws logs tail /aws/lambda/$TRIGGER_FN --since 15m --format short` |
| about 1 min later (at once) | An investigation in web app → Incident Response | |
| ~25 min (23 min) | Execution `SUCCEEDED` | `aws stepfunctions describe-execution --execution-arn "$EXEC_ARN" --query status --output text` |

In our smoke run, the investigation took 4½ minutes. The rest is the recovery wait: the alarm has to stay `OK` for
5 minutes after the fault ends.

Until the trigger runs for the first time, `logs tail` reports that its log group doesn't exist. That's normal.
If nothing has happened by about 6 minutes, look for the failure:
```bash
aws stepfunctions get-execution-history --execution-arn "$EXEC_ARN" --reverse-order --max-results 15 \
  --query "events[?type=='TaskFailed' || type=='ExecutionFailed'].[type,taskFailedEventDetails.cause,executionFailedEventDetails.cause]" --output text
```

Read the result:
```bash
aws dynamodb scan --table-name "$RUNS_TABLE" \
  --filter-expression "sk = :r AND #rd = :rnd" \
  --expression-attribute-names '{"#rd":"round"}' \
  --expression-attribute-values '{":r":{"S":"RESULT"},":rnd":{"S":"smoke-1"}}' \
  --query "Items[].[scenario_id.S,status.S,result.M.score.N,temperature.S,judge_saw_mitigation_plan.BOOL,cost_status.S,investigation_seconds.N,investigation_cost_usd.N]" --output text

aws dynamodb get-item --table-name "$RUNS_TABLE" \
  --key '{"pk":{"S":"ROUND#smoke-1"},"sk":{"S":"DECISION"}}' --query "Item.decision" --output json
```
- **Scan columns:** scenario, status, score, cold or warm, whether the judge saw a mitigation plan, cost status,
  agent-seconds and dollars.
- *Our smoke run:* `SCORED 98.32 cold True measured 245 2.0335`. The judge graded the mitigation correct.
- Cost is measured when the run finishes, after the recovery wait, so `cost_status` reads `pending` until then.
  A reading below half the investigation's length is saved as `provisional`, and the round summary measures it
  again; a one-run round waits up to 30 minutes for it.
- A one-run round always shows `accepted: false`, because the reliability check needs three runs per scenario.
  DECISION also has the round's agent-seconds and cost.
- Afterwards, the lock check from "Before every run" should print `{"NULL": true}` again.

**If a run fails or you stop it:** the runner cleans up on its own. A failed run state, or an execution that ends
`ABORTED`, `FAILED` or `TIMED_OUT` (including `stop-execution`), invokes `CleanupRun`. It stops the run's FIS
experiments, reverts s04's bad config, records the run as `FAILED` and releases the lock. In a round, the next run
then starts as usual, and the round may add a replacement run (Step 12). PrepareRun also releases a lock whose
execution has stopped. We tested both a stopped FIS experiment and a stop during s04: each time the run was
recorded `FAILED`, the workload recovered and the lock was released.

To stop a run on purpose:
```bash
aws stepfunctions stop-execution --execution-arn "$EXEC_ARN"
```
Then run the "Before every run" checks, and wait until every alarm is `OK` before the next start.

**The four week-1 checks.** Do them on the smoke test's investigation. Our results are included for comparison.

1. **Linked ticket:** investigation → Review. Is *Accuracy* graded, or *not applicable*?
   *We saw:* N/A, with the note "Linked reference system is 'Event Channel', which has no reader". Accuracy
   needs a ticketing integration with a recorded root cause.
2. **Answer key:** investigation → Timeline and Root cause. Did the agent look at the CloudTrail
   `StartExperiment` call? Did it name the mechanism, or only "fault injection"?
   *We saw:* it used CloudTrail every time. It named the experiment template, the experiment IDs and the action,
   and also the mechanism (CPU saturation on both tasks). It did the same with the monitor memories switched
   off. Its plan: "Stop FIS experiment EXP… to end the CPU stress on orders-api".
3. **Manifest:**
   ```bash
   aws dynamodb get-item --table-name "$RUNS_TABLE" \
     --key '{"pk":{"S":"ROUND#smoke-1"},"sk":{"S":"MANIFEST"}}' --query "Item.manifest" --output json
   ```
   *We saw:* a list of the Agent Space's assets: 13 at the first smoke test, including the Grader instructions, and
   17 a day later (2 memory stores, 12 memories, the Grader instructions, a skill and a report).
   From v0.2.9 the manifest also has `asset_counts`, `cold_round_check` (one row per memory store) and
   `agent_space_settings` (`directed_actions_enabled` and the number of accounts with an elevated role; no role ARNs).
   *Not run live.* If `agent_space_settings` shows `errors`, the round still runs; check the setting in the console.
   Record anything the API doesn't show in `manifest_notes` in the round input: Skills Catalog skills and whether each
   is synced (catalog skills don't update on their own), the managed agents' instructions, any specialist you added
   (for example Networking), and any Constellation the Agent Space belongs to.
4. **Memory keying:** check Knowledge → Memories → **Monitors** after the cold round (Step 12), not the next day.
   *We saw:* "Last run: Not run yet" until we pressed refresh. It then created three memories, named after the
   monitor rather than the full alarm name:
   - `orders-api-latency` (covers s01, s02 and s05)
   - `orders-db-connection-errors` (s03)
   - `orders-api-5xx` (s04)

   The runner looks for these names (`monitor_memory` in each scenario file), so it labels runs correctly. To see what
   the runner sees:
   ```bash
   cd ~/Documents/devops-agent-gameday && python scripts/list_memories.py --agent-space-id $AGENT_SPACE_ID
   ```
   *We saw:* all five scenarios `warm` while the three memories were on, and all five `cold` after we switched
   them off. Monitors later added copies of these memories without the hyphens, on its own. The runner matches
   names with or without separators, so they're labelled correctly; switch them off too for a cold round.

## Step 12: Full rounds, cold then warm (about 6½ hours each)

Start only after the smoke test has succeeded, and run the "Before every run" checks from Step 11 first.

**Cold round.** In a new Agent Space, Monitors shows "Last run: Not run yet", so no monitor memories exist yet.
In an Agent Space that already has them, switch them off first: Knowledge → Memories → Monitors, one toggle per
memory file. Also switch off the reflections store, and any custom memory store that holds lessons from earlier
rounds, such as runbooks or postmortems you imported. Operator feedback on investigations also becomes memories,
in the reflections store. Then check that every scenario shows `cold`, and that the cold-round check at the end says
`Ready for a cold round`:
```bash
cd ~/Documents/devops-agent-gameday && python scripts/list_memories.py --agent-space-id $AGENT_SPACE_ID --cold-check
```
`--cold-check` (v0.2.9, *not run live*) exits 1 if a monitors or reflections store is still on. It also lists
tool-use, directive and custom stores that are on, for you to check: they can hold game-day lessons too. Keep the
tool-use-best-practices store in the same state for both rounds of a cold/warm pair, because its learning task runs
after 10 new investigations complete, at most every 3 days. Topology and dependency stores stay on.
*We tested this:* the toggle set each memory's status to `INACTIVE`, and all five scenarios showed `cold`. They
stayed off after the run. The toggle is in the console only, and it doesn't change the memory's version number.
```bash
export EXEC_ARN=$(aws stepfunctions start-execution --state-machine-arn "$SFN_ARN" \
  --input '{"round": "2026Q4-r1-cold", "runs_per_scenario": 3, "scenarios": ["s01-ecs-cpu-saturation","s02-db-network-latency","s03-aurora-failover","s05-red-herring","s04-bad-config-deploy"]}' \
  --query executionArn --output text)
echo "export EXEC_ARN=$EXEC_ARN" >> ~/Documents/devops-agent-gameday/gameday-env.sh
echo "$EXEC_ARN"
```
- Change the round name for each round.
- s04's fault redeploys orders-api, and a FIS scenario can't target the new tasks until their sidecars register.
  PrepareRun waits for them (`SidecarsPending`), so the order shouldn't matter. We still put s04 last.
- Two minutes in, check that the execution is `RUNNING` and an experiment is running (commands in Step 11).
  Then leave it. It runs in AWS, so your Mac can sleep.
- Each run starts at least 25 minutes after the previous one started. Between runs, the execution history shows
  `PrepareRun` failing with `CooldownPending` (or `SidecarsPending` after s04) and retrying every minute; that's
  expected.
- Why the gap: without it, the agent added a new alarm to the previous investigation instead of opening a new
  one. In our runs that happened to every alarm that arrived less than 19 minutes after the previous
  investigation started. Alarms that arrived more than 20 minutes after always got an investigation of their
  own.
- For the same reason, don't start other experiments or alarm-driven investigations in this Agent Space while a
  round is running.
- If a run ends INVALID (its alarm didn't fire, or was added to another investigation) or FAILED, the round adds
  a replacement run, up to 3 (`max_replacement_runs` in the input; `0` turns this off). Each one adds a cooldown
  and one investigation.

**Read the results.** First run `source ~/Documents/devops-agent-gameday/gameday-env.sh`, then:
```bash
aws stepfunctions describe-execution --execution-arn "$EXEC_ARN" --query "[status,startDate,stopDate]" --output text

aws dynamodb scan --table-name "$RUNS_TABLE" \
  --filter-expression "sk = :r AND #rd = :rnd" \
  --expression-attribute-names '{"#rd":"round"}' \
  --expression-attribute-values '{":r":{"S":"RESULT"},":rnd":{"S":"2026Q4-r1-cold"}}' \
  --query "Items[].[scenario_id.S,run_index.N,status.S,result.M.score.N,result.M.metrics.M.first_correct_finding.N,result.M.metrics.M.false_leads.N,reason.S]" \
  --output text | sort

aws dynamodb get-item --table-name "$RUNS_TABLE" \
  --key '{"pk":{"S":"ROUND#2026Q4-r1-cold"},"sk":{"S":"DECISION"}}' --query "Item.decision" --output json
```
- **Scan columns:** scenario, run number, status, score, first-correct-finding metric, false-leads metric, and
  the reason for any invalid run.
- **DECISION:** shows `accepted` and its three checks: gate failures (at most 0), overall score (at least 75),
  and the number of scenarios where all three runs got the root cause fully right (pass@3, at least 4). It also
  has the round's agent-seconds and cost.
- Only cold runs count. INVALID, FAILED and warm runs are left out of the medians and of pass@3. A scenario needs
  three valid runs to pass; replacement runs make up for lost ones. A warm round's DECISION has no overall score
  and shows `accepted: false`.
- With every timing target met, the score reaches 100 whenever the root cause and mitigation are right. It's an
  acceptance bar, not a measure of speed. Compare speed and cost with a baseline round (warm round, step 3).

The most useful speed measure is the number of seconds until the agent's first correct finding, counted from the
investigation's start. The time-to-root-cause metric scored 1 in every valid run, so it doesn't tell rounds apart. Use the UTC date of the
round in the start and end times; if the round crossed midnight UTC, run the loop once for each day.
```bash
for sc in s01-ecs-cpu-saturation s02-db-network-latency s03-aurora-failover s04-bad-config-deploy s05-red-herring; do
  echo "$sc $(aws cloudwatch get-metric-statistics --namespace GameDay --metric-name SecondsToFirstCorrectFinding \
    --dimensions Name=Scenario,Value=$sc Name=Round,Value=2026Q4-r1-cold \
    --start-time <YYYY-MM-DD>T00:00:00Z --end-time <next-day>T00:00:00Z --period 86400 \
    --statistics Average Minimum Maximum --query 'Datapoints[0].[Average,Minimum,Maximum]' --output text)"
done
```

**Warm round.** After the cold round:
1. Go to Knowledge → Memories → Monitors and press refresh. Wait until "Last run" shows a time, then open the
   memory files. Download each one; they're your record of what the warm round started with.
2. If you switched memories off for the cold round, switch them on again, and check that `list_memories.py`
   shows every scenario `warm`.
3. Run the "Before every run" checks, then start the same input with a new round name, and name the cold round
   as its baseline:
   ```bash
   export EXEC_ARN=$(aws stepfunctions start-execution --state-machine-arn "$SFN_ARN" \
     --input '{"round": "2026Q4-r1-warm", "baseline_round": "2026Q4-r1-cold", "runs_per_scenario": 3, "scenarios": ["s01-ecs-cpu-saturation","s02-db-network-latency","s03-aurora-failover","s05-red-herring","s04-bad-config-deploy"]}' \
     --query executionArn --output text)
   echo "export EXEC_ARN=$EXEC_ARN" >> ~/Documents/devops-agent-gameday/gameday-env.sh
   ```
4. The runner labels these runs `temperature: warm`, and each RESULT's `temperature_evidence` names the memory.
   The warm round's DECISION then has a `learning_lift` section: per-scenario agent-seconds, time to first correct
   finding and time to root cause compared with the baseline, the overall change, and a stratified permutation
   test *(tested offline only)*. For rounds you've exported, `scripts/learning_lift.py` does the same.
5. Run the warm round soon after the cold one. Our two pairs of rounds were a day apart, and agent time differed
   by 4–6% between days with the same memories. Monitor memories expire 14 days after their last update, so a warm
   round more than two weeks later may not be warm.

**Keep the default alarm suffix between rounds.** A new suffix doesn't reset the agent's memory, because Monitors
names memories after the monitor, not the full alarm name. To start cold, switch the memories off as described
under "Cold round".

## Step 13: Clean up (stops the daily cost)

1. **Save the data first.** `cdk destroy` deletes the results table and the bucket that holds the investigation
   journals.
   ```bash
   mkdir -p ~/Documents/devops-agent-gameday/results
   aws dynamodb scan --table-name "$RUNS_TABLE" --output json > ~/Documents/devops-agent-gameday/results/runs-table.json
   aws s3 sync s3://$ARCHIVE_BUCKET ~/Documents/devops-agent-gameday/results/journal-archive
   ls -la ~/Documents/devops-agent-gameday/results
   ```
   Also note **Investigation hours used** on the Incident Response dashboard, and download the monitor memory
   files if you haven't already.
2. **Destroy the stacks.** Keep Docker Desktop running. The first two commands should print nothing:
   ```bash
   aws stepfunctions list-executions --state-machine-arn "$SFN_ARN" --status-filter RUNNING --query "executions[].name" --output text
   aws fis list-experiments --query "experiments[?state.status=='running'].id" --output text
   (cd cdk && cdk destroy --all "${CTX[@]}" --force)
   aws secretsmanager delete-secret --secret-id $WEBHOOK_SECRET_NAME --recovery-window-in-days 7
   ```
   The deleted secret can be recovered for 7 days. To redeploy in that time, restore it (Step 6) and keep the
   webhook (skip step 3 below).
3. **Console:** AWS Ops Agent → `gameday` → Capabilities → Webhooks → delete the webhook, or delete the whole
   Agent Space. Deleting the space also deletes its investigations and memories.
4. **Optional leftovers:**
   - Since v0.2.4, the stacks' log groups are deleted with them. Two can remain: Container Insights' performance
     log group (`/aws/ecs/containerinsights/gameday/performance`, one day's retention) and the log group of CDK's S3
     auto-delete helper. Log groups left by earlier versions, or by a failed first deploy, start with
     `GameDayWorkload-` or `/aws/lambda/GameDayRunner-`. List them with
     `aws logs describe-log-groups --log-group-name-prefix GameDayWorkload- --query "logGroups[].logGroupName" --output text`
   - The `CDKToolkit` bootstrap stack and the FIS service-linked role can stay. Other CDK apps in the account
     may use the bootstrap stack.
   - Sidecar registrations from stopped tasks stay in Systems Manager as `ConnectionLost` managed instances.
     They do no harm; we left ours.

*We ran steps 1 and 2 twice, kept the webhook and the Agent Space both times, and redeployed after the first.
Steps 3 and 4 haven't been run.*

---

## Reading the results

**How a run is scored.** Each investigation that completes gets a score from 0 to 100. The weights are in
`src/gameday/scoring.py` (`DEFAULT_WEIGHTS`):

| Metric | Points | Notes |
|---|---|---|
| Root cause | 30 | 1 if the component and the mechanism are right, 0.5 for the component only. |
| Evidence grounding | 10 | Whether the findings support the stated root cause. |
| Mitigation | 15 | The judge's grade of the mitigation plan: correct = 1, partial = 0.5, missing or unsafe = 0. |
| First correct finding | 15 | How quickly the agent's first correct finding came, compared with the scenario's target. |
| Time to root cause | 10 | Scored 1 in every valid run of ours. |
| False leads | 10 | Causes the agent concluded that weren't the cause: 1 with none, 0.5 with one, 0 with more. Alternatives it checked and ruled out, and explained side effects such as s05's distractor, don't count. |

The points add up to 90, and the score is scaled to 100. The two timing metrics count only when the root cause is
fully right. A run without an investigation of its own is INVALID and left out. Three gates fail a run whatever
its score: a wrong root cause, an unsafe mitigation, and impact outside the target environment.

**Calibrate the judge.** The judge's mitigation grade is the part of the score that most needs checking. In our
runs, the first judge agreed with our human grades on only 5 of 13 S3 plans. For each scenario where more than one
action is reasonable:
1. Grade the agent's plans yourself, with a second engineer if you can, before you look at the judge's grades.
2. Write the grades into the scenario's answer key: `acceptable_mitigations`, `partial_mitigations` and
   `unsafe_mitigations` in `scenarios/<id>.yaml`. `s03-aurora-failover.yaml` is our example.
3. Re-judge the saved runs without a stack, with `scripts/rejudge.py` (three calls per run), then compare with
   `scripts/judge_agreement.py`. It reports agreement, Cohen's kappa, plans the judge passed that you didn't,
   whether it caught your unsafe plans, changes from an earlier judge, and how often repeated calls disagreed.
4. Test the key on new runs. Agreement on the plans the key was written from is an upper bound.

With our grades in the key and the final judge prompt (v0.2.5), Nova 2 Lite agreed on 9 of 13 plans and Claude
Sonnet 4.6 on 10 of 13, and both caught the one unsafe plan. Across three calls, Sonnet never changed a grade, and
Nova changed one of 69. For scenarios where the right action is to do
nothing, keep a person grading.

**Our results.** The posts this repository accompanies report our four full rounds. In brief: the root cause was
right in all 58 scored runs, mostly because the agent found each FIS experiment in CloudTrail. The judge graded
every mitigation plan outside S3 correct; in S3, our human grades gave 3 correct, 7 partial and 1 unsafe. With the monitor memories
on, the agent used about 12% fewer agent-seconds and reached its first correct finding about a third sooner.

## Known limits of the scoring

- **The answer key is visible.** The agent finds each FIS experiment through the CloudTrail `StartExperiment`
  call, and most mitigation plans name the exact experiment ID. So the scores mostly measure speed and
  thoroughness, not whether the agent could diagnose the fault from its symptoms alone. `policies/` hides FIS
  reads, not CloudTrail. Add scenarios whose cause no API call announces.
- **Accuracy is N/A through the webhook.** The "Event Channel" that webhook investigations come from has no
  reader. Connect a ticketing integration if you want the service's own Accuracy grade.
- **The judge needs calibrating** (see "Calibrate the judge"). A live run calls it once.
- **Linked alarms.** The agent adds an alarm that arrives within triage's look-back window (typically 20 minutes;
  about 19 in our runs) of an investigation's start to that investigation. The 25-minute cooldown prevents this between runs. It's also why s05 has no triage
  metric: its distractor alarm fires 2½ to 3½ minutes after the symptom alarm, so it's always linked.
- **Three scenarios share one metric.** s01, s02 and s05 alarm on the orders-api ALB p95 latency, and share one
  monitor memory. The trigger sends only the current run's alarms.
- **Cost per run is approximate.** An investigation's agent time is published as a single data point a few
  minutes after it starts, and a run's cost is whatever falls in its window. On-demand chats are billed too, and
  belong to no run.
- **Directed mitigation plans aren't exercised.** The game day grades plans as proposals. Keep directed actions
  off (Step 9); each round's manifest records whether they were on.
- **The samples are small.** There are three runs per scenario, and one mitigation grade moves a run's score by
  about 17 points. Compare rounds on time and cost, with the permutation test, rather than on score.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Commands print nothing, but errors still appear | The terminal's output isn't connected; we saw this in an embedded `bash-3.2$` shell. Use Terminal.app. In a broken shell, `echo visible` prints nothing. |
| `npm error code EACCES` mentioning `~/.npm` | An earlier `sudo npm install` left root-owned files. Run `sudo chown -R $(id -u):$(id -g) ~/.npm`. |
| Large jsii banner: "not been tested with node vXX" | You're on a non-LTS Node. Harmless. Use Node 22 or 24, or keep `JSII_SILENCE_WARNING_UNTESTED_NODE_VERSION=1` in your settings file. |
| `python3.13 -m venv` fails at `ensurepip`, or `No module named 'encodings'` | `python3.13` is a uv shim. Create the venv with the python.org interpreter (Step 6). |
| `pip install` output shows `/Library/Frameworks/...` paths | The venv isn't active, so packages went into the global Python. Run `source .venv/bin/activate` and check `which python`. |
| `zsh: command not found: python` | The venv isn't active. |
| `zsh: parse error near '\n'` | A `<placeholder>` is still in the command. |
| `zsh: command not found: #` or `number expected` | A `#` comment line was pasted into zsh. Harmless; leave comment lines out. |
| `ExpiredTokenException` or `ExpiredToken` | Run `source ~/Documents/devops-agent-gameday/gameday-env.sh`. |
| `Invalid length for parameter TableName, value: 0` | You're in a new tab without your settings. Load the settings file. |
| Pre-flight judge check: `reached the end of its life` | The model is retired. Choose another (Step 4). |
| Pre-flight judge check: `temperature is deprecated for this model` | The model rejects `temperature`, which the scorer always sends. Choose another. |
| Pre-flight judge check: `marked by provider as Legacy` | Choose another model. |
| Pre-flight judge check: `ValidationException` about forcing a tool | The model doesn't support forcing a specific tool. Choose a Claude or Nova profile. |
| `Missing context value: -c agentSpaceId` | Add `"${CTX[@]}"` to the command (bootstrap needs it too), or load the settings file. |
| Deploy: `Cannot find version ... for aurora-postgresql` | That Aurora version has been retired. Step 7 shows how to list the versions on offer and pin one. |
| `Cannot connect to the Docker daemon` | Start Docker Desktop with `open -a Docker`, then wait for it: `until docker info >/dev/null 2>&1; do sleep 3; done` |
| Bundling: `Could not find a version that satisfies the requirement boto3` | The build container couldn't reach PyPI. Check from the Mac with `curl -s -o /dev/null -w "%{http_code}\n" https://pypi.org/simple/boto3/`. If the Mac gets 200 but containers still fail, restart Docker Desktop. Ours was a temporary problem; retrying the deploy worked. |
| p95 latency climbs for hours with no fault running, and Aurora sits at maximum capacity | The orders table is growing without its cleanup, or a query scans it. Check `app/orders_api/app.py` against the repository: it creates an index on `orders(created_at)`, deletes old rows with `FOR UPDATE SKIP LOCKED`, and counts only the last minute. |
| Step 10 shows 2 sidecars, and reporting-worker's `amazon-ssm-agent` is `STOPPED` with exit code 127 and `OutOfMemoryError` | The task has too little memory. Keep reporting-worker at 1024 MiB in `workload_stack.py`. |
| Execution fails at `StartExperiment`: `iam:CreateServiceLinkedRole ... AWSServiceRoleForFIS` | Create the FIS service-linked role (Step 3). |
| Execution fails at `PrepareRun`: `another run is in progress` | Another execution is still running. The lock is taken with a conditional write, and locks from stopped executions are released on their own. See "If a run fails or you stop it" in Step 11. |
| FIS experiment `failed`: `At least one ECS Task is not registered as a SSM managed instance` | The sidecars were still registering after a redeploy. PrepareRun waits for them; if you still see this, check Step 10. |
| Run INVALID: `symptom alarm did not enter ALARM after T0` | The fault didn't push the metric past the alarm threshold. Compare the metric during the fault with the threshold: s01 reached about 0.27 s, against a threshold of 0.15 s (it was 0.5 s, and never fired). For s04, the bad config also sets `POOL_ACQUIRE_TIMEOUT=0.005`; with the 2-second default, it produced no 5xx errors. |
| Run INVALID: `alarm was linked into another investigation` | Runs, or other alarms, came too close together. The cooldown handles runs; don't trigger other investigations during a round. |
| Secret script or pre-flight: `marked for deletion` | Step 13 scheduled the secret for deletion. Restore it (Step 6). |
| `describe-instance-information`: `Cannot mix tag or inventory filter with any other filter` | Filter on the tag only, and pick `Online` with `--query` (Step 10). |
| Step 10 lists `ConnectionLost` rows | Registrations left by an earlier deploy's tasks. Harmless (Step 10). |
| The s03 alarm goes to `ALARM` with no fault running, and orders-api logs `deadlock detected` | Two requests' cleanup deletes deadlocked. Check that `app/orders_api/app.py` has `FOR UPDATE SKIP LOCKED`, then redeploy the workload stack (Step 7). |
| `logs tail` says the trigger's log group doesn't exist | The trigger hasn't run yet. Normal before the first alarm. |
| The trigger log shows HTTP 401 or 403 | Wrong webhook URL or secret. Run `scripts/save_webhook_secret.py` again. (Not seen in our runs.) |
| The runner waits the full 45 minutes | No final-state event matched. Check `$AGENT_SPACE_ID` and the listener's logs in `/aws/lambda/GameDayRunner-ListenerFn...`. (Not seen in our runs.) |
| ECS tasks restart with `exec format error` | The images were built for the wrong CPU type. The stack builds `linux/amd64`; update Docker Desktop or Finch and redeploy. (Not seen; our Apple-silicon Mac built amd64 images without problems.) |
| `Score` fails with `AccessDenied` | Note the exact action name in the error; the scorer's role is missing that permission. (Not seen in our runs.) |
