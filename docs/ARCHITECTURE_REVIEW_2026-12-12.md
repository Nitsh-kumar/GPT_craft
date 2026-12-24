# GPTCraft architecture and release review

> **Older record.** It describes the code on its date, and some findings have been fixed since. It was written for the hosted version. For the current state see [project status](PROJECT_STATUS.md), for the direction [ADR 0005](adr/0005-installed-app-instead-of-hosted-service.md).

12 December 2026 · Fetched from origin · main `04c987d` · staging `e7448a0`

**Decision — Hold shared Agent Studio deployment.** Keep host tools limited to a trusted single operator. Patch the developer toolchain on both branches now. Preserve staging's improvements, close the approval and accounting gaps below, then promote through the documented maintenance window. No production configuration was inspected.

The snapshots differ in 55 files (+3,654 / −1,084 lines). The review compares the trees and traces selected paths through the graph, API, database, client, UI and tests. Unless specified, line numbers refer to staging. High priority means a release or operational decision is needed. Medium means fix in the next reliability iteration. These are engineering priorities, distinct from vendor severity ratings.

## What is actually shipped

| Area | main | staging | Remaining evidence or work |
|---|---|---|---|
| Core chat and persistence | Implemented | Retained | Validate deployed proxy streaming, disconnect and live provider metadata |
| Agent Studio | Graph, tools, checkpointing and cards already present despite the staging wording in main's status file | #36 adds model persistence, resume handling and reducer tests | Reload, retry and accurate telemetry remain partial |
| PostgreSQL | RLS list covers only part of the schema | #33 adds six models including users, conversations and messages | Verify actual roles after migration. Enabling RLS without client policies restricts ordinary roles. The privileged backend still owns user filtering. See backend/app/db/migrate.py:30–75 |
| Auth and OAuth | Older flow | #34 revises OAuth, token verification, login and associated tests | Exercise real redirect, provider key rotation and disabled-account flows before release |
| MCP | Client infrastructure | #35 adds production mock filtering and more conservative defaults | Configuration validation and outcome reporting remain incomplete |
| Verification | Local script and hosted workflows | Adds harness drift and hook checks | Confirm hosted checks and branch protection independently |
| Personalization | Preferences and stored memories | Still SQL and heuristic based | Semantic retrieval remains planned |
| Billing | Public upgrade disabled | Still disabled | Intentional until verified billing. Keep the denial test. The subscription page is not a working checkout |
| Future platform | No isolated per-user runtime demonstrated | Explicit roadmap | Sandboxes, credential vault, integrated research, Tier 3 review and live smoke automation are separate deliverables |

Sources include docs/PROJECT_STATUS.md on each branch, docs/OPERATIONS.md, ADRs 0002 and 0003, the personal agent spec and the branch delta. The status headings alone understate what main already contains. Track releases by commit and distinguish merged, migrated and smoke-tested states.

## Cross-branch findings

### High — Provider usage can be lost across agent steps

The graph loops from tools back to the model (backend/app/ai/graph/agent.py:128–139). Each new usage report replaces the previous number in backend/app/services/chat.py (main:309, staging:357). If two invocations report 120 and 80 tokens separately, only 80 reaches normal settlement. This is a static finding conditional on provider reporting semantics. Repeated cumulative chunks also make a naive sum unreliable.

Record a final usage figure per model invocation, deduplicate repeated reports, then sum across invocations. Add a provider-factory test for two calls, repeated metadata, missing metadata on the second call and cancellation. Assert the daily balance, reservation and final event agree.

### High — Approval interruptions apply a different accounting policy

On interruption, both versions substitute the prompt word count or 10 for missing provider usage (main chat.py:369–377, staging:418–427). This discards context and tool costs. The normal path passes unknown usage through to TokenUsageCRUD.finish, which retains the reservation as required by docs/OPERATIONS.md. The interruption path also converts a missing settlement result to zeroes where normal completion raises an error.

Use one settlement policy for normal and interrupted generations, expose estimated usage consistently and handle expired reservations before reporting success. Verify missing usage and concurrent expiry at the HTTP boundary. Do not change the daily request-slot rule.

### High — Development dependency covered by a published advisory

Both frontend/package-lock.json files resolve Vite 6.4.1. [GitHub advisory GHSA-p9ff-h696-f583](https://github.com/advisories/GHSA-p9ff-h696-f583) lists this version for CVE-2026-39363, a high-severity development-server file disclosure issue. The dev script in frontend/package.json binds all interfaces. This finding concerns reachable dev servers. It does not establish exposure in the built static SPA.

Use loopback by default. Upgrade the lock to a currently supported patched release and verify with a clean install, development startup, browser contracts and build. 6.4.2 is the minimum fix for this specific advisory. Check the [Vite support table](https://vite.dev/releases) when choosing the target. Add ongoing advisory review for both ecosystems.

### Medium — Conversation selection can leave the wrong transcript visible

frontend/src/hooks/useChat.ts:54–94 updates the selected ID before fetching history. For a nonempty ID, it keeps the existing messages. On fetch failure it sets an error and re-enables input. The old transcript can remain paired with the new ID. The selection counter protects against late responses but cannot fix that state. Deletion also leaves the selection counter unchanged.

Commit the ID and transcript together or clear the transcript while loading and disable sending until success. Test selecting B from A with a failed history request, and deleting B during the request. Assert no stale transcript or late update appears.

### Medium — Workspace search limits the answer but not the work

backend/app/ai/tools/workspace.py:218–249 collects all candidate paths before scanning them. The 200-match stop and 4,000-character output cap do little for a large tree with no matches. Walk lazily, enforce file and byte budgets, check cancellation and report partial results. Benchmark a synthetic large tree and verify the search exits within budget.

## Standards

1. **High, staging — MCP approval configuration.** backend/app/ai/mcp/manager.py:580–601 and adapter.py:136–149 coerce configuration to integers before checking membership. Boolean and fractional values can resolve to Tier 1. This matters for malformed operator configuration. Enforce CODING_STANDARDS.md §5.2 with one strict validator that defaults invalid values to Tier 2 or rejects startup. Test valid tiers, booleans, fractions, missing values and unsupported integers.
2. **Medium, staging — Tool output bounds.** adapter.py:166–186 truncates success but returns rejection feedback and exception strings directly. Apply the §5.2 limit at every return, before graph ingestion. Test long errors and feedback. Return a concise user-safe error and retain diagnostic details in controlled logs.
3. **Medium, staging — Two terminal-event contracts.** frontend/AGENTS.md requires the shared SSE parser. frontend/src/services/chatService.ts:115–127 delegates to separate readers. stream.ts:61 rejects data after completion, while lines 99–117 continue dispatching it. A local synthetic stream containing done followed by a token invoked the token callback and resolved successfully. Share framing and terminal validation, retain legacy start metadata, and test duplicate completion and late tokens on both paths.
4. **Medium, staging — Tool status can be misleading.** The provider call ID in services/chat.py:364–371 differs from the approval ID generated by ai/mcp/adapter.py:150. Resume can use the latter at chat.py:383–394. frontend/src/utils/chatReducers.ts:9–14,45–85 matches by ID and infers failure from text. A reducer probe produced one running action and a second completed action for an MCP error. Even with matching IDs, the MCP error prefix fails the text check. Preserve a stable call ID alongside the approval ID and carry explicit outcome and rejection states. Test a single terminal row for success, failure and rejection. This supports DESIGN.md's tool transparency requirement.

The duplicate tier parsing is a maintainability judgment. Centralizing it makes the default easier to verify.

## Spec

1. **High, both — Approval recovery after reload.** The personal agent spec line 9 says cards are “restored via `GET /chat/{conversation_id}/approval`”. The interrupted path persists the prompt and settles without an assistant reply (backend/app/services/chat.py:197,418–439). The hook attaches pending data to the last history row (main:72–73, staging:79–82). frontend/src/components/chat/MessageBubble.tsx:64–80 returns early for user rows, before the approval UI. Render a dedicated pending card keyed by action ID, including when history is empty. Test reload, approve and reject against realistic persisted history.
2. **High for shared deployment, both — Operational isolation only.** The spec line 12 and ADR 0002 limit host tools to “dev / single-operator” use. backend/app/ai/graph/agent.py:18–25 includes workspace tools unconditionally. Staging's mcp/manager.py:567–573,604–609 excludes the development mock but still supports configured host processes. The operator must enforce deployment scope. Default host tools off in shared environments and test the exposed tool catalog. Require isolated per-user execution before enabling them for multiple tenants.
3. **Medium, staging — Stale retries.** ADR 0003 line 12 specifies “rejects already-resolved approvals with `409`”. The server commits the decision before streaming (services/chat.py:270–271). The hook restores the pending card after pre-stream errors (useChat.ts:277–285), including a conflict or loss of the committed response. Re-fetch authoritative state before retry. Test two tabs resolving the same action and a dropped response after commit.

Standards has four findings, led by tier validation. Spec has three, led by deployment isolation and lost approval cards.

## Modern syntax, maintainability and tooling

The codebase mixes current idioms with some older conventions. A wholesale rewrite would distract from observable reliability gaps.

* **React and TypeScript.** The frontend lock resolves React 19.2.4, TypeScript 5.8.3 and Tailwind 4.2.1. The createRoot and StrictMode entry point, automatic JSX transform, ES modules and bundler module resolution fit this stack. React StrictMode controls runtime development checks. TypeScript strictness is configured independently.
* **Reproduced on both branches.** The lint script is only `tsc --noEmit`. The tsconfig omits strict checking. Running `tsc --noEmit --strict` with the installed compiler produced TS7016 at frontend/src/main.tsx:2 for react-dom/client. Add matching React and React DOM type declarations as direct dev dependencies, enable [TypeScript strict mode](https://www.typescriptlang.org/tsconfig/strict.html), rerun the compiler and fix any newly visible errors. Keep a separate typecheck script and add actual linting for hook dependencies, unsafe casts and unhandled promises.
* **Python.** ConfigDict, asyncio.timeout, async context managers, explicit migration and hashed locks are good foundations. The Python 3.12 target allows incremental conversion of Optional[int] in backend/app/ai/tools/workspace.py:112 and Optional[List[str]] in graph/agent.py to int | None and list[str] | None. Older annotations remain valid. Run schema and tool-contract tests whenever introspected annotations change. Both test runs warned about Passlib reading the deprecated argon2.__version__. Track upstream compatibility and test verification of existing password hashes before replacing a hashing dependency.
* **Boundaries.** Keep the provider factory and the separation between database settlement and inference. The streaming loop in backend/app/services/chat.py currently interprets model metadata, correlates actions, constructs transport payloads and settles reservations. Extract an invocation usage tracker and a tool-event mapper first, each with fixture-based tests. Retain the transaction owner and cancellation cleanup while refactoring.
* **CI.** The Windows test fixture registers temporary directory cleanup at exit (backend/tests/conftest.py:7–10). Staging printed WinError 32 on suite.db after all assertions passed. Close sessions and dispose pooled connections before cleanup, then repeat on Windows. Investigate a leaked handle if it persists. Treat this as a teardown issue until reproduced in the application.

## Verification evidence

Fresh archives of the fetched commits were tested outside the checkout with hash-checked dev dependencies, Python 3.12.10, npm ci and Node 26.13.1. Hosted CI specifies Node 24. Both branches have the same dependency manifests and locks.

| Check | main | staging |
|---|---|---|
| SQLite pytest | 70 passed | 86 passed, cleanup exception after summary |
| Frontend unit tests | 11 passed | 14 passed |
| Stream tests | 3 passed | 6 passed |
| Configured TypeScript check and production build | Passed | Passed |
| Additional strict check | TS7016 | TS7016 |
| Browser contracts on Windows with Edge | 7 passed, 1 timed out. The isolated retry failed | 11 failed on the alternate-port run |
| scripts/verify.ps1 | Passed in full | Harness drift passed. Archive lacked Git metadata for the hook. Hook passed separately in a fresh Git clone. Application checks ran separately |

The first in-place verification attempt could not import Pydantic. Isolated installs resolved that environment problem. The additional stream and reducer probes exercised frontend functions directly. The approval reload and accounting findings are code-path analyses awaiting end-to-end regression tests.

### Browser release gate remains open

The first main run timed out navigating to chat. Its retry failed to find the expected user name in the sidebar. Staging also failed that assertion. A staging trace recorded ten requests to the chat page during one attempt. All eleven staging cases failed on the alternate port, including tests that depend on initial page load. These failures may share a startup cause. They do not establish eleven independent product defects.

The development-server retries used temporary configs with isolated loopback ports and 45-second test timeouts. Another diagnostic run blocked Google Fonts and still showed repeated navigation. Some runners stalled during teardown. The preview attempt lacked build-time test credentials and is inconclusive. Reproduce on CI's Node 24 and Playwright Chromium with one server, inspect navigation and console events before the first failed assertion, then rerun both browser suites. Require a green browser run before promotion.

### Release checklist

1. **Developer tooling and operations** — Patch Vite, restrict dev binding, confirm shared host tools are disabled and validate MCP configuration before enabling any connector.
2. **Backend** — Fix multi-call accounting and interruption consistency. Require provider-factory tests with realistic usage sequences. Check existing quota ledgers before deciding whether historical reconciliation is necessary.
3. **Client and API** — Recover approvals independently of the last message, reconcile conflicts and correlate telemetry. Require reload, duplicate-decision, post-completion and failed-history regression tests.
4. **Platform** — Run dedicated PostgreSQL tests with concurrent admission, ownership checks and migration rehearsal. Confirm the maintenance-window backup, migration, rollback and operator smoke steps in docs/OPERATIONS.md. Verify hosted checks for the exact release commit.
5. **Engineering health** — Enable strict type checking, linting and dependency monitoring. Measure workspace search bounds and fix Windows teardown. Maintain a shipped-versus-planned table per release.

**Limits.** No dedicated PostgreSQL integration, hosted CI or branch-protection verification, production migration, live identity, Groq, remote MCP or deployed infrastructure checks were performed. The advisory review was targeted. No comprehensive transitive dependency, secrets or penetration assessment was performed. Passing offline tests cannot establish absence of other defects or production readiness.
