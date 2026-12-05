# Optional: hide FIS experiments from the agent

The AWS managed policy `AIDevOpsAgentAccessPolicy` on the Agent Space role allows `fis:List*`
and `cloudtrail:LookupEvents`. AWS Ops Agent (formerly AWS DevOps Agent) kept the policy's name; its version of
30 November 2026 (v17) still allows both. Attaching `deny_fis_reads.json` to the **game-day** Agent Space
role stops the agent from listing or reading FIS experiments.

CloudTrail still records `StartExperiment`, and blocking CloudTrail would break S4, which
relies on change history. So this policy narrows what the agent can see without closing it
completely. Combine it with strict scoring and opaque experiment tags (Part 1, Step 2).

Deploy with `-c agentSpaceRoleName=<role-name>` to have the stack attach it. Never attach it
to your production Agent Space role.
