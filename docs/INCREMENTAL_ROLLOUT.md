# GPTCraft incremental rollout

> **Superseded plan.** Its feature sequence is no longer followed. It was written for the hosted version. For the current state see [project status](PROJECT_STATUS.md), for the direction [ADR 0005](adr/0005-installed-app-instead-of-hosted-service.md).

Planning snapshot, 18 December 2026. [21 open issues](https://github.com/Nitsh-kumar/GPT_craft/issues?q=is%3Aissue%20is%3Aopen) cover both unfinished work and fixes awaiting evidence. The local branch `fix/agent-review` starts at `e7448a0` and contains uncommitted changes. The local `main` reference is `04c987d`. Neither reference identifies the deployed build. Refresh both before release.

**First action** — record the deployed revision and inspect its registered tools in a shared-mode test deployment. If host workspace or stdio tools are reachable, suspend shared Agent Studio access immediately. Keep ordinary chat available where safe. Verify the local default-deny change separately before restoring access. An older build may ignore `GPTCRAFT_SINGLE_OPERATOR=false`.

## Fix queue

Work down the table one issue at a time. Each row is a checkpoint. For each issue compare the release candidate with the issue's full acceptance criteria. Reproduce any gap, add a failing test, fix it and verify the affected flow end to end before moving on. When the behavior already passes, record the revision, environment and test output against the issue. Track staging and main evidence separately. Do not close an issue solely because a local test passes.

| Checkpoint | Order | Evidence required |
| --- | --- | --- |
| Contain host access | #38 interim safeguard | Shared mode exposes no host tools or stdio processes, including after restart and resume. Trusted single-operator mode remains explicit. Keep #38 open for the worker. |
| Protect accounts and data | #18 → #33 → #34 | Repeated plan requests return 403 without changing entitlements or counters. Run migration twice on dedicated PostgreSQL, verify data preservation and RLS on every internal table, and deny public access. Exercise ownership through two accounts. Check inactive users, callback token handling, audience and rotating signing keys. |
| Secure local development | #39 | On both release lines, verify patched Vite from a clean install, loopback binding, browser contracts and build. |
| Verify inference and limits | #19 → #23 → #21 → #20 | Provider errors stay errors. Catalog, routed model and stored identity agree. Concurrent calls at the daily limit cannot overspend. Test UTC rollover, duplicate reports, two model calls, interruption and expiry. Compare persisted charges with quota and stream responses. |
| Make actions reliable | #35 → #22 → #36 → #40 → #41 | Check MCP defaults and malformed tiers. Stop cancels upstream. Chat and approval streams accept fragmented frames and exactly one terminal event. Resume preserves model and budget. Reconcile lost responses before retry. Show one outcome per action. Switching, deleting or failing to load a conversation never shows another transcript. |
| Reproduce the release | #24 → #26 → #43 → #25 → #27 | Verify offline hooks, hashed installs, strict types, separate lint, tests and builds. Confirm required hosted checks and branch protection. Align status and operator instructions with the tested revision. |
| Bound search before workspace access | #42 | A large synthetic tree hits explicit file and byte budgets, signals partial results, respects cancellation and caps output at 4,000 characters. |

The first six checkpoints gate the history pilot. #42 can wait until the first workspace pilot. Prioritize an independently verified containment release if shared users are exposed. Keep optional deployment adapters paused during staging.

## Feature sequence

Each increment starts disabled for shared users. Use a server-side allowlist per capability and check it again on resume. If cohort controls are unavailable, use a separate test deployment. Preserve existing v1 chat routes, modes and event compatibility throughout.

| Increment | Smallest useful release and dependency | Promotion test and fallback |
| --- | --- | --- |
| 1. Recoverable history (#37) | After #40 and #41, persist user-visible action summaries and outcomes with ownership, RLS and deletion. Keep credentials and private model reasoning out of storage. | Reload a completed action and a pending approval with no assistant reply. Show exactly one actionable card. Check legacy conversations and a second account. Disable history hydration on regression while retaining pending approval recovery. |
| 2. Read-only workspace (#38) | After #42, decide the worker boundary and cost limits. Pilot one user-selected snapshot with read-only access, no network and expiring grants. | On the target pool, test two tenants with identical file names, concurrent sessions, cancellation, worker loss and volume deletion. Disable dispatch and revoke grants on failure. Never fall back to the host. |
| 3. Approved writes, then commands (#38) | Release a single approved file edit first. Only after it passes, add bounded non-interactive commands in a separate release. | Reject stale approvals, require a fresh diff, deduplicate retries and verify one exported revision. Enforce 30 seconds and 4,000 characters. Disable mutations independently and retain the last safe snapshot. |
| 4. Read-only research | After isolated execution, pilot retrieval from allowed public sources with visible citations and request budgets. | Block private destinations and unauthorized redirects. Verify cancellation and source attribution. Disable outbound retrieval on failure. |
| 5. Vault and first integration | Prove per-user encryption, rotation, revocation and log redaction first. Then pilot one read-only connector, proposed calendar availability. | A second account cannot use the grant. Revocation stops access. Disable the connector and revoke tokens if needed. |
| 6. External actions | After the connector, pilot one Tier 3 operation with explicit confirmation of target and payload per action. | Rejection sends nothing. Changed payload needs fresh approval. A lost response cannot duplicate a write. Disable writes and reconcile uncertain outcomes before retry. |
| 7. Semantic memory | After tenant isolation checks, offer opt-in retrieval alongside current SQL memory. | Compare relevance on fixed examples. Verify opt-out, deletion and cross-account isolation. Revert to SQL retrieval and remove derived records on deletion. |
| 8. Verified billing | After accounting passes, replay signed test events before enabling any paid entitlement. | Duplicate, reordered and invalid events cannot grant access or refill quota. Pause upgrades and reconcile the ledger on mismatch. Keep public plan mutation disabled. |

## Release procedure for each increment

1. **Candidate** — use a focused PR to staging. Update matching contract and migration docs. Require Windows verification, browser contracts and hosted PostgreSQL, frontend, browser and Windows hook checks. Add repeatable staging smoke tests for real sign-in, Groq, proxy cancellation and any enabled remote MCP service before the first pilot.
2. **Operator pilot** — test two controlled accounts on staging. Record build, schema revision, enabled capabilities, success and error counts, latency, quota deltas and cleanup results. Exclude message bodies and secrets. Establish the baseline on the previous safe build.
3. **Production promotion** — follow [Operations](OPERATIONS.md) for the release PR, stopped traffic, backup, migration, deployment and smoke checks. Ship new capabilities disabled. Never mix old and new accounting writers.
4. **Proposed expansion** — operators first, then five invited accounts, then 10% of eligible accounts, then all eligible accounts. Skip a cohort if it would shrink access. At each stage observe at least 24 hours and 20 completed attempts including retry and cancellation tests. Hold if evidence is sparse, errors or latency regress against baseline, or required checks are missing.
5. **Stop immediately** on any tenant leak, unapproved action, duplicate effect, incorrect charge or failed workspace cleanup. Disable the capability, revoke active grants and preserve audit evidence. Reconcile effects before reopening. For database rollback stop traffic and reconcile legacy and current counters per [Operations](OPERATIONS.md). Repeat the failed stage before expanding.

## Next planning decisions

Before #37, agree on user-visible fields and retention. Before #38, choose the isolation technology and resource budget. Before integrations, select the first provider and minimum scopes. These choices and the cohort sizes are proposals. Create new tracker tickets only for uncovered work, linking their blockers to the existing issues.
