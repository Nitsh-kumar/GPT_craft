# GPTCraft production readiness review

> **Older record.** It describes the code on its date, and some findings have been fixed since. It was written for the hosted version. For the current state see [project status](PROJECT_STATUS.md), for the direction [ADR 0005](adr/0005-installed-app-instead-of-hosted-service.md).

18 December 2026 · fix/agent-review · local working tree based on e7448a0

**Decision — NO-GO for public multi-tenant production, including a free chat-only launch.** Keep demonstrations restricted to a trusted operator with synthetic data. The most consequential result is that a deleted conversation's messages reached another user's model input in a local SQLite test. The primary PostgreSQL target has a separate gap in database-enforced tenant isolation. Neither paid plans nor shared execution should launch with the first chat release.

## Scope and confidence

I evaluated the self-hosted FastAPI, LangGraph, SQLAlchemy, PostgreSQL and React/Vite design against AGENTS.md, PRODUCT.md, the ADRs, PROJECT_STATUS and OPERATIONS. I reviewed the authentication, data, memory, chat, action, quota, client, migration and delivery paths, including the local changes. This is a risk-based architecture and implementation review with targeted execution. It does not certify every source line, the deployed environment, regulatory compliance or the optional PaaS adapters.

At review start there were 28 modified tracked files and five untracked files, including the ESLint configuration and rollout material. A checkout of e7448a0 cannot reproduce these results. In particular, the committed agent returns built-in host tools unconditionally in get_agent_tools. The working tree gates them. Build a clean candidate and record its commit, lockfile hashes, migration version and artifact digest before promotion.

## Findings that block public chat

### 1. Critical · Deleted state can enter another user's prompt

**Reproduced in SQLite at the graph and persistence layers.** I ran the application's graph with its SQLAlchemy saver against an in-memory database and replaced the model with a local recorder. I used synthetic owner IDs and the same thread key and message shape as ChatService. No HTTP auth flow or external model was involved.

| Step | Observed result |
| --- | --- |
| User A sends “one” | The recorder received “one” and returned “reply”. |
| User A sends “two” with reconstructed history | It received “one, reply, one, reply, two”. |
| Delete A's conversation and create B's | Both received numeric conversation ID 1 in this run. |
| B sends “new” | It received “one, reply, one, reply, two, reply, new”. |

A separate CRUD test confirmed a checkpoint blob remained after successful deletion. Deleting another conversation with a resolved approval raised `NOT NULL constraint failed: agent_approvals.conversation_id`. These are distinct failures. Numeric ID reuse was observed on SQLite only. The missing cleanup and non-nullable approval relationship are shared code. I did not establish a PostgreSQL cross-account disclosure or an incident involving real data.

Evidence includes [conversation deletion](../backend/app/db/crud_chat.py#L40), [approval and checkpoint models](../backend/app/db/models.py#L173), [thread selection](../backend/app/services/chat.py#L562) and [unused thread cleanup](../backend/app/ai/graph/checkpointer.py#L301). Memory provenance also references the conversation at models.py line 157. Check deletion with foreign key enforcement enabled.

**Required change.** Use immutable, tenant-owned thread identities with foreign keys. Coordinate deletion with active writers, remove checkpoint rows, blobs and writes, and define how to erase or retain minimal approval audit records. Decide whether saved memories survive and detach provenance safely if retained. Preserve quota accounting. Backfill existing ownership and quarantine ambiguous orphaned state. Reject SQLite for shared production startup.

**Release test.** Delete sessions with pending and resolved approvals, extracted memories and active streams. Restart, open another tenant's session and inspect model inputs and all three checkpoint tables. Verify no state reappears and quota does not reset.

### 2. Critical · The runtime database role bypasses the intended tenant boundary

[OPERATIONS line 53](OPERATIONS.md#L53) directs the application to connect as owner. [Migration lines 49–70](../backend/app/db/migrate.py#L49) enable RLS with no public policies. That helps deny direct browser access. The backend still depends on every application query filtering correctly. [PostgreSQL's RLS documentation](https://www.postgresql.org/docs/16/ddl-rowsecurity.html) explains the owner exemption. Checkpoint tables lack a direct tenant key. This is a missing isolation control, independent of the SQLite finding.

**Required change.** Separate the migration owner from a non-owner runtime role without BYPASSRLS. Add tenant policies for reads and writes, including indirect relationships. Set verified tenant context per transaction on every connection, including independent checkpoint sessions and settlement. Define restricted paths for login, provisioning, shared plans and maintenance. Simply changing the role with no policies will deny required operations.

**Release test.** Use actual application credentials on PostgreSQL 16. Prove that missing context fails closed, cross-user reads and writes fail, a reused pooled connection cannot inherit identity, and the public role cannot access internal data. Exercise two workers through pause, restart and resume.

### 3. Critical · Different identity providers can converge on an account by email

[Local registration](../backend/app/api/routes/auth.py#L13) grants credentials immediately. [Identity resolution](../backend/app/services/auth.py#L94) falls back from a subject miss to email. An existing row can be returned even if its stored Supabase subject differs. The Google path also links by email and [local JWTs](../backend/app/core/security.py#L46) identify the user by email. The SPA's use of Supabase does not disable local API routes. This creates a risk of two principals retaining access to the same data. This finding comes from code inspection.

**Required change.** Launch with one verified identity path or explicitly link identities after proof of control. Key external identities by issuer and subject, reject mismatches, issue local tokens for immutable internal IDs and audit legacy links. [Google's identity guidance](https://developers.google.com/identity/openid-connect/openid-connect) explains why email is unsuitable as the durable key. Verify duplicate emails, changed emails, disabled accounts, concurrent first login and session revocation.

### 4. High · Browser state can outlive the signed-in identity

[AuthContext](../frontend/src/context/AuthContext.tsx#L59) installs a replacement token before the profile lookup finishes. A failed lookup can leave the prior user displayed. [Chat state](../frontend/src/hooks/useChat.ts#L13) can survive a direct account switch while the protected route remains mounted. This is a conditional client risk, not a confirmed server authorization failure.

Clear or suspend account-specific UI immediately on identity changes. Abort streams and in-flight requests, discard stale results, and key the protected subtree by verified user ID. Test two tabs, delayed profile failure, token refresh for the same user and sign-in as another user while streaming.

### 5. High · Two history sources distort the prompt and quota estimate

The repeated first turn in finding 1 occurs before deletion. [ChatService](../backend/app/services/chat.py#L171) rebuilds historical messages without stable IDs. [AgentState](../backend/app/ai/graph/state.py#L12) appends them to restored state. [The graph](../backend/app/ai/graph/agent.py#L84) takes the last ten messages, so duplicates displace useful context. [Admission](../backend/app/services/chat.py#L66) counts the reconstructed transcript, which can also overcharge the reservation for a long conversation.

Pick a canonical source of model context. Feed only new messages into a current checkpoint or rebuild the window deterministically with stable IDs. Use the same window for admission. Assert exact provider inputs over 12 turns, a restart, interrupted output and mode changes. Measure checkpoint growth and set a retention policy.

### 6. High · CI and the primary deployment instructions disagree with the application

- [Frontend CI](../.github/workflows/verify.yml#L54) runs typecheck at repository root without a package.json. Set the frontend job's default run directory or set the missing step directory. The local PowerShell runner changes directories correctly. Require a green clean-checkout workflow on the release commit.
- [Self-hosted routing](OPERATIONS.md#L62) forwards all /chat requests to the API. [React](../frontend/src/App.tsx#L34) needs GET /chat, while [FastAPI](../backend/app/api/routes/chat.py#L181) handles POST at that path. Split by method and test direct navigation, refresh, API requests, streaming and cancellation through the intended proxy. This is a predicted 405 under the documented configuration.

## Additional gates for integrations, shared actions and paid service

| Risk | Evidence and consequence | Required exit test |
| --- | --- | --- |
| Critical · Host execution | The local [tool registry](../backend/app/ai/graph/agent.py#L23) and [stdio manager](../backend/app/ai/mcp/manager.py#L579) honor a process-wide opt-in. It cannot isolate tenants. Remote MCP tools can still be shared. | Reject single-operator configuration in shared deployments. Keep MCP disconnected until tenant credentials and scopes are enforced. Before enabling execution, prove filesystem, network, process, resource and cleanup isolation in separate workers. |
| Critical · Approval integrity | [Approval preparation](../backend/app/services/chat.py#L227) checks pending status, reserves quota and later [updates by ID](../backend/app/db/crud_chat.py#L110). [Resume](../backend/app/services/chat.py#L586) targets the conversation without pinning the approved interrupt. Concurrent submissions or a newer interrupt can invalidate the decision. | Atomically claim the owned pending row with checkpoint, interrupt and parameter version. Make execution idempotent and recover claims after crashes. Race approve against reject and submit stale cards. Require at most one matching side effect and reservation. |
| High · Action identity | [Workspace](../backend/app/ai/tools/workspace.py#L340) and [MCP](../backend/app/ai/mcp/adapter.py#L150) use eight hex characters. [Upsert](../backend/app/db/crud_chat.py#L65) can overwrite the owner and payload on collision. | Use full unique IDs, immutable ownership and insert conflict handling. Force a collision in a test and verify the original record is unchanged. |
| High · Recovery UX | [Pending lookup](../frontend/src/services/chatService.ts#L44) converts every error into an empty result. A failed approval submission followed by failed reconciliation can hide a pending decision. | Distinguish unknown state from confirmed absence. Preserve read-only details, retry lookup and enable submission only for a confirmed pending action. |
| High · OAuth secrets | [Google login](../backend/app/services/auth.py#L153) writes access and refresh tokens to [ordinary string columns](../backend/app/db/models.py#L57). No application-level vault is evident on this path. | Disable that path or discard unneeded tokens. For retained credentials, use tenant-scoped encryption with keys outside the database, revocation, rotation and a migration for existing rows. Verify backups and logs. See [OWASP secrets guidance](https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html). |
| High · Provider spending | [Prompt admission](../backend/app/services/chat.py#L66) reserves one output. [The graph loop](../backend/app/ai/graph/agent.py#L137) permits repeated invocations. [Settlement](../backend/app/db/crud_token.py#L121) records unfunded excess after use. | Extend the reservation before each model call or enforce a funded run budget. Test exhaustion between tools, unknown usage, disconnects and recovery. Reconcile provider totals against the ledger. |
| Business gate · Billing | Public plan mutation is intentionally disabled. The tier definitions and quota ledger alone do not establish paid entitlements. | Keep the denial in place. Require verified billing events, replay protection, cancellation, refunds and entitlement reconciliation before accepting payment. |

## Operational release evidence

**Preserve existing strengths.** The monorepo is suitable for the next chat release. Keep the API and SPA together. Preserve offline model substitution, explicit SSE completion, cancellation, conditional quota settlement, hashed Python dependencies, and the maintenance-window migration. Isolate privileged execution behind a worker boundary before sharing it. A broad rewrite would delay the fixes above.

**Before allowing real tenant traffic**, assign owners and attach the following evidence to the release record.

1. **Backend and data team** — Resolve findings 1–3 and 5. Run the regression cases on SQLite and PostgreSQL with production-equivalent roles. Migrate a sanitized legacy snapshot twice. Verify quotas, approvals, memories and orphan handling. Time a backup restore and rehearse rollback with the counter reconciliation in [OPERATIONS](OPERATIONS.md#L85).
2. **Frontend and platform team** — Resolve findings 4 and 6. Run clean CI, exercise the built SPA against real staging services and verify login, renewal, logout, deletion, memory isolation, streaming, abort and restart. Confirm disabled features are denied at the API even with a manually constructed request.
3. **Operations** — [Health](../backend/app/main.py#L75) always reports healthy. Keep it for liveness and add readiness for database connectivity and expected schema. Verify a database outage removes the instance from service. Establish dashboards and alerts for first-token latency, stream errors, pool saturation, stuck reservations, unfunded usage and checkpoint growth. Keep prompts, tokens and tool arguments out of logs.
4. **Release owner** — Verify TLS, allowed origins, authentication throttles, signing key strength, dependency and secret scans, data retention and provider processing settings. Set service targets and recovery objectives. Run a load test at planned concurrency including slow streams, provider throttling, disconnects and rolling restart. Record measurements and rollback triggers before a limited canary. Stop immediately on identity mismatch, unexpected actions or unexplained ledger drift.

## Verification record

| Check | Result on this working tree |
| --- | --- |
| Windows scripts/verify.ps1 | All seven stages passed, including harness and offline session hooks |
| Backend Python 3.12, SQLite | 93 passed. Argon2 deprecation and pytest cache permission warnings |
| Frontend | 15 unit and 7 stream tests passed. TypeScript, ESLint and Vite production build passed. Node emitted a deprecated module registration warning |
| Playwright | 15 passed using installed Microsoft Edge via PLAYWRIGHT_CHROMIUM_EXECUTABLE. Default Chromium executable was missing. Tests use local Vite and mocked services |
| Supplemental disposable tests | Confirmed duplicate context, surviving checkpoint data, SQLite ID reuse, previous tenant content in fake model input and a deletion constraint failure. These probes were run interactively and are not permanent regression tests |
| Outstanding | Dedicated PostgreSQL and RLS tests, hosted CI and its Chromium version, live Supabase, Google, Groq and external MCP, deployment proxy, real restore and rollback, capacity testing and current vulnerability scans were not verified |

**Reconsideration order.** First qualify a free chat-only candidate with shared execution, unverified identity paths, integrations and billing disabled server-side. Then qualify isolated action execution and credentials separately. Qualify paid service only after the accounting and billing gates pass. Passing the current suite alone is insufficient for any public launch.
