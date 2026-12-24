# Architecture review follow-up

> **Older record.** It describes the code on its date, and some findings have been fixed since. It was written for the hosted version. For the current state see [project status](PROJECT_STATUS.md), for the direction [ADR 0005](adr/0005-installed-app-instead-of-hosted-service.md).

Compared [the review](ARCHITECTURE_REVIEW_2026-12-12.md) with 16 open and 14 closed GitHub issues and refreshed main `04c987d` and staging `e7448a0`. The local implementation branch is `fix/agent-review`, based on staging. GitHub has five new issues and seven existing issues with additional acceptance criteria. All remain open pending review and release verification.

## Local verification

The Windows verification script passed all seven stages. SQLite pytest passed 93 tests, frontend unit tests passed 15 and the streaming suite passed 7. Strict TypeScript, ESLint, the Vite production build, the harness drift checks and the offline hook checks passed. Playwright passed all 15 browser contracts using local Edge. The clean frontend install resolves Vite 6.4.6 and npm audit reported zero advisories at verification time.

Local checks used Python 3.12 and Node 26. Hosted Node 24 and Chromium, dedicated PostgreSQL, live identity, Groq and external MCP integrations were not verified. Passlib issued an Argon2 version warning and the Node 26 build warned about deprecated module registration. No deployment or promotion was attempted.

## Release boundaries

- The branch addresses the review's host-execution risk by disabling the built-in tools and host stdio registration by default. Read [the operator instructions](OPERATIONS.md#agent-runtime-defaults) before upgrading a trusted development installation. The [shared runtime proposal](adr/0004-shared-agent-runtime.md) still requires a worker implementation and isolation tests.
- Pending approvals recover independently of persisted assistant text. The broader history feature in #37 still needs storage and hydration of prior action details.
- Changes are local to the staging-based branch. A separate release or backport is needed for main. No issues have been closed.

## Updated issues

| GitHub issue | Assessment | Remaining acceptance criteria |
|---|---|---|
| [#20](https://github.com/Nitsh-kumar/GPT_craft/issues/20) | Actual usage settlement already in scope | Verify two model invocations charge their sum once. Handle repeated metadata, unknown usage, interruptions and expired reservations consistently with OPERATIONS.md. Check quota responses and SSE together. |
| [#22](https://github.com/Nitsh-kumar/GPT_craft/issues/22) and [#36](https://github.com/Nitsh-kumar/GPT_craft/issues/36) | Extend the terminal event rule to agent and approval streams | Preserve fragmented legacy frames. Reject duplicate completion and late data without invoking content callbacks. Test the same contract on resume. |
| [#35](https://github.com/Nitsh-kumar/GPT_craft/issues/35) | Staging includes default tier and mock lifecycle changes | Explicitly cover malformed tiers, successful output, rejection feedback and error limits through MCP configuration and public tool invocation. |
| [#36](https://github.com/Nitsh-kumar/GPT_craft/issues/36) | Staging includes model retention and retry state | Clarify that retry is appropriate only for a still-pending action. Reconcile a conflict or lost response before displaying the card. |
| [#37](https://github.com/Nitsh-kumar/GPT_craft/issues/37) | History hydration explicitly includes pending approvals | Verify reload with a last user message and no assistant reply. Show one actionable card, preserve ownership, and keep existing history compatible. |
| [#38](https://github.com/Nitsh-kumar/GPT_craft/issues/38) | Covers per-session isolation | Treat this as a shared-release blocker. Until isolation exists, disable host tools in shared mode. Agree on runtime and workspace lifecycle in an ADR before enabling them. |
| [#25](https://github.com/Nitsh-kumar/GPT_craft/issues/25) | Requires a clean CI baseline | Reproduce browser failures under CI Node 24 and Chromium. Separate environment failures from product failures. Verify Windows test cleanup releases the SQLite file. |

Staging contains work for [#33](https://github.com/Nitsh-kumar/GPT_craft/issues/33) and [#34](https://github.com/Nitsh-kumar/GPT_craft/issues/34). Verify PostgreSQL migration and identity-provider behavior before recommending closure. Track release documentation under [#27](https://github.com/Nitsh-kumar/GPT_craft/issues/27). Keep the public plan denial under [#18](https://github.com/Nitsh-kumar/GPT_craft/issues/18). The audit found no reason to enable billing.

## New issues

| Priority and title | Why separate | Done when |
|---|---|---|
| [#39](https://github.com/Nitsh-kumar/GPT_craft/issues/39) P1 · Patch Vite and limit dev server exposure | #26 covers Python reproducibility | A clean lockfile install resolves a supported patched release. Default development binds loopback. Verify dev startup, browser contracts and production build on both release lines. |
| [#40](https://github.com/Nitsh-kumar/GPT_craft/issues/40) P1 · Correlate tool outcomes across approval and resumption | #37 focuses on persistence. The live view already misreports outcomes | A tool call has a single visible lifecycle across approval. Success, rejection and failure have explicit outcomes. Existing clients retain compatible event fields. |
| [#41](https://github.com/Nitsh-kumar/GPT_craft/issues/41) P1 · Keep conversation selection and history consistent | #37 addresses restored telemetry, not selection failure | Failed or delayed history loads never pair A's transcript with B's ID. Deletion invalidates pending loads. Browser checks cover failed selection, rapid switching and deletion. |
| [#42](https://github.com/Nitsh-kumar/GPT_craft/issues/42) P2 · Bound workspace search work | Closed #13 and open #38 address tools and isolation. Output length alone does not bound resource usage | A synthetic large tree respects file and byte budgets, reports partial results and honors cancellation. Verify the existing output limit. |
| [#43](https://github.com/Nitsh-kumar/GPT_craft/issues/43) P2 · Enable strict TypeScript and independent linting | #25 runs configured checks. Both branches pass those but fail strict compilation | Direct React type dependencies, strict compilation and a separate lint command pass on a clean install and in CI. Retain build and test checks. |

## Test boundaries

Tests cover the exported SSE readers, late content, chat, approval, history and quota HTTP/SSE endpoints with the offline provider factory, public MCP and workspace tool interfaces, and Playwright user flows. Installation, compiler, lint, build and verification commands cover tooling changes. Each change starts with one failing behavior and ends with a focused passing check before moving on.
