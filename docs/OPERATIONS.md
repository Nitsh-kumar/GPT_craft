# Operations and verification

This document is the source of truth for setup, contracts, database migration, accounting, checks and deployment.

GPTCraft is becoming an installed desktop app, which has no build or release steps yet ([status](PROJECT_STATUS.md)). Sections about deployment, accounts, quotas and Vercel apply to the **hosted version only**. Commands work on Mac, Windows and Linux unless a section says otherwise.

## Runtime and installation

Use uv with Python 3.14 (see [`.python-version`](../backend/.python-version)) and Node 24.

### Development setup

Run the following from the repo root after configuring `backend/.env`. uv selects Python 3.14 and creates `backend/.venv`.

```powershell
cd backend
uv sync --locked
uv run --locked python -m app.db.migrate
```

From `frontend/`, install Node dependencies cleanly from the lockfile:

```powershell
cd frontend
npm ci
```

### Development in containers

`uv run --no-project --python 3.14 scripts/dev_podman.py up` builds and starts the web app, backend and PostgreSQL in podman. `status`, `open` and `down` manage them, and `--llm-url` connects a model server on this computer. `open` signs in to a throwaway account; signing in on the page itself does not work, because the Supabase address is invented.

### Production runtime setup (hosted version)

Ship `backend/` including [`pyproject.toml`](../backend/pyproject.toml), [`uv.lock`](../backend/uv.lock), and [`.python-version`](../backend/.python-version). From `backend/` run `uv sync --locked --no-dev` to install runtime packages only. Keep `--no-dev` on production `uv run` commands.

### Dependency updates

From `backend/` use `uv add <package>` for runtime dependencies or `uv add --dev <package>` for test tools. Use `uv lock --upgrade-package <package>` for targeted upgrades or `uv lock --upgrade` for all compatible upgrades. Review the lockfile changes, run `uv sync --locked` and full-stack verification, then commit both project metadata and lockfile changes. uv records SHA-256 artifact hashes in the lockfile.

## Hosted version: deployment

The hosted version is a FastAPI/Uvicorn backend, PostgreSQL 16+ with Row-Level Security (RLS), and a built Vite single-page app. It is maintained and gets no new features ([ADR 0005](adr/0005-installed-app-instead-of-hosted-service.md)).

### Topology and reverse proxy

1. **Backend ASGI service**: Run `uv run --locked --no-dev python -m uvicorn app.main:app` from `backend/` using the production runtime environment. Keep provider keys and signing secrets strictly on the backend.
2. **Database (PostgreSQL + RLS)**: Connect using privileged **backend database owner** credentials. Application code must check `user_id` ownership before accessing tenant data. Checkpoint storage relies on the caller to authorize the conversation ID. PostgreSQL RLS is enabled on all internal tables with no public browser Data API policies. The owner bypasses RLS, so these settings alone do not enforce tenant isolation for application queries.
3. **Frontend SPA**: Build static assets from `frontend/`:
   ```bash
   cd frontend
   npm ci
   npm run typecheck
   npm run lint
   npm run build
   ```
   Serve `frontend/dist/` from your reverse proxy (Nginx, Caddy, Envoy, or CDN). Route `/auth/*`, `/chat`, `/chat/*`, `/memory`, `/memory/*`, `/health`, `/docs`, and `/openapi.json` to the FastAPI ASGI service, and fall back unmatched `GET`/`HEAD` requests to `index.html`.
4. **Streaming & disconnect forwarding**: Disable proxy response buffering for `text/event-stream` (`X-Accel-Buffering: no` is set on SSE responses in [`backend/app/api/routes/chat.py`](../backend/app/api/routes/chat.py)) and ensure the reverse proxy forwards client disconnects to Uvicorn so [`CancellableStreamingResponse`](../backend/app/api/streaming.py) triggers upstream cancellation and quota settlement.

### Environment configuration

- **Backend ([`backend/.env.example`](../backend/.env.example), [`backend/app/core/config.py`](../backend/app/core/config.py))**:
  - `DATABASE_URL`: Required, with no default, so a deployment that forgets it fails to start. Hosted deployments use a PostgreSQL URL (`postgres://` and `postgresql://` normalize to `postgresql+psycopg2://` in [`backend/app/core/config.py`](../backend/app/core/config.py)). A single-user installation may name a SQLite file such as `sqlite:///./app.db`; foreign keys, WAL and a 15-second busy timeout are set on every connection. In-memory SQLite URLs are rejected. Back up a SQLite file with the application stopped, or include its `-wal` file.
  - `SECRET_KEY`: Strong random signing key. Startup validation (`validate_runtime_secret_key`) rejects placeholder secrets whenever `DEBUG=False`.
  - `GROQ_API_KEY`: Provider API key (server-side only).
  - `FRONTEND_URL`: Allowed frontend origin for CORS and OAuth redirects.
  - `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_JWT_SECRET`: Optional Supabase Auth JWKS/JWT verification settings (`backend/app/core/security.py`).
  - `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`: Optional Google OAuth settings (`backend/app/api/routes/google_oauth.py`).
  - Accounting and timeout defaults: `MAX_OUTPUT_TOKENS=1024` (`1..4096`), `GENERATION_TIMEOUT_SECONDS=60` (`1..90`), `CHAT_BURST_LIMIT=10` (`1..100`). `GPTCRAFT_COMMAND_TIMEOUT=30` limits each approved command, at most `GENERATION_TIMEOUT_SECONDS`.
- **Frontend ([`frontend/.env.example`](../frontend/.env.example))**:
  - Leave `VITE_API_BASE_URL` unset for same-origin reverse-proxy deployments, or set it to the backend origin when hosted separately.
  - Only public `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` may be exposed in Vite builds; never expose service-role keys or `GROQ_API_KEY`.

### Safety gates on shared servers

- **Host workspace tools are dev / single-operator gated**: Built-in tools in [`backend/app/ai/tools/workspace.py`](../backend/app/ai/tools/workspace.py) operate directly on the host filesystem/workspace root (`GPTCRAFT_WORKSPACE_ROOT`). Do **not** enable them on a shared server. No per-user sandbox exists or is planned.
- **Host `stdio` MCP servers are dev / single-operator gated**: [`MCPManager`](../backend/app/ai/mcp/manager.py) spawns local subprocesses for `stdio` entries in [`backend/mcp_servers.json`](../backend/mcp_servers.json). The file comes from `MCP_SERVERS_CONFIG_PATH` or the installed backend, never from the workspace; a missing chosen file is an error. A server receives basic system variables and its own `env` block. It starts in an empty temporary folder that is deleted afterwards, unless `cwd` is set. This is not a sandbox: a server runs as your user and can open any file whose path it knows, including the backend's `.env`. Keep them disabled on a shared server; `MCPManager` also automatically refuses to spawn the development mock server (`app.ai.mcp.mock_server`) when `GPTCRAFT_ENV`, `APP_ENV`, `ENVIRONMENT`, or `ENV` is `prod` or `production`.

## Migration before deployment

Every installation runs the migration command. The maintenance window is for the hosted version.

Application import and startup no longer create tables or seed data. Current schema tables include `plans`, `users`, `oauth_accounts`, `user_daily_limit`, `conversations`, `messages`, `daily_quotas`, `quota_reservations`, `generation_details`, `user_preferences`, `user_memories`, `agent_approvals`, `agent_checkpoints`, `agent_checkpoint_blobs`, and `agent_checkpoint_writes`.

Stop chat traffic, back up the database, and run [`backend/app/db/migrate.py`](../backend/app/db/migrate.py) with **backend database owner** credentials before promoting a release:

```text
cd backend
uv run --locked --no-dev python -m app.db.migrate
```

- **Idempotency & backfill**: Rerunning on an upgraded database preserves existing allowances, reservations, approvals, and checkpoints. The same command creates or upgrades a PostgreSQL database or a SQLite file. On PostgreSQL only, `migrate.py` runs `ALTER TABLE ... ENABLE ROW LEVEL SECURITY` via SQLAlchemy `DDL` (`rls_enable_statements`) across all 15 internal tables (`RLS_PROTECTED_MODELS`) with zero public browser policies. It imports the smallest non-negative remaining allowance from duplicate legacy `user_daily_limit` rows, backfills `daily_quotas.requests_used` from retained `user` messages (deleted historical messages cannot be recovered, so historical request counts are a lower bound), adds `agent_approvals.model_used` and the columns for the outcome of an action (`outcome`, `result`, `run_parameters`, `tool_call_id`, `message_id`) if missing, marks actions approved before that as `unknown`, and seeds the canonical `free`, `super`, and `hyper` plans (`seed_default_plan`).
- **Conversation identity**: The migration adds `conversations.thread_id`, a value that is never reused and that ties running replies, checkpoints and approvals to one conversation. Agent state saved by an older release was kept under the conversation id, which could be reused, so it is not carried over: messages and history are unchanged, the next reply is given the stored messages as context, and tool results from earlier turns are no longer included. Approvals open at that moment are retired without running and must be requested again. State belonging to conversations that no longer exist is deleted. On SQLite it also rebuilds the `conversations` table once so that ids of deleted conversations are not given out again. The rebuild is a single transaction: if it is interrupted the file is unchanged and the command can be run again. It stops without changes if the table has columns this version does not know. Copy the file first. Simultaneous migrations of one SQLite file wait for each other, using an empty `-migrate` file beside it.
- **Maintenance window & rollback**: Keep traffic stopped across migration and promotion; mixing old and new accounting code can reset or lose usage. Legacy `user_daily_limit` remains intact for rollback, but on rollback you must stop traffic again and reconcile legacy counters against `daily_quotas` / `quota_reservations` before re-enabling the prior version.

## Accounting policy (hosted version)

Implementation lives in [`backend/app/services/chat.py`](../backend/app/services/chat.py) and [`backend/app/db/crud_token.py`](../backend/app/db/crud_token.py):

- **Canonical plans**: `free` (5,000 tokens / 50 requests per UTC day), `super` (50,000 tokens / 500 requests), and `hyper` (500,000 tokens / 5,000 requests), with legacy `pro` mapped to `super` quotas in [`backend/app/ai/llm.py`](../backend/app/ai/llm.py). Public plan mutation via `POST /auth/plan` is disabled (`403 Forbidden`) in [`backend/app/services/auth.py`](../backend/app/services/auth.py) pending verified billing.
- **UTC daily allowance & admission**: Each UTC day has one durable `DailyQuota` row per User, independent of Conversation deletion. Admission (`prompt_bound` + `TokenUsageCRUD.reserve`) reserves a realistic token estimate for the system prompt, user personalization instructions, retrieved memories, tool definitions, the messages and tool results that will be sent, and `max_output_tokens`. Before every model call of a turn, `TurnBudget` raises the reservation to what earlier calls really used plus the estimate for the next one. If little quota is left, the longest answer is shortened to no less than 512 tokens; below that the request fails with `402`, and a running agent turn ends with an `error` event with status `402`. Actual use can exceed the allowance by the estimation error of the calls running at that moment.
- **Request and burst slots**: Accepted attempts consume one daily request slot and one fixed-minute UTC burst slot (default `chat_burst_limit = 10` per minute), including provider failures and cancellations. Rejected admissions (`402` token exhaustion, `429` daily/burst limit with `Retry-After`, `409` duplicate `request_id`) do not consume slots.
- **Settlement & expiration**:
  - On success, observed `total_tokens` settles once and unused reserved tokens are returned. Missing provider usage retains the full reservation and sets `usage_estimated=true`.
  - On failure or cancellation, finished model calls are charged as reported, or as estimated if the provider reported nothing. The running call is charged as estimated if it had produced output, and is free otherwise. Partial prose is never persisted as a complete reply. Transactions lock rows in the order conversation, approval, reservation, quota.
  - An unexpected provider overrun records actual usage and `unfunded_tokens`, drains `tokens_remaining` to zero, and never clips reported usage.
  - Duplicate UUID `request_id` returns `409`. Pending reservations expire 120 seconds after creation (`expires_at = epoch + 120`); subsequent admission marks expired pending reservations `"expired"` without refunding unobserved completions. Reconcile expired records manually when auditing provider spend.
- **HITL approval resumption**: `ChatService.prepare_approval` reserves tokens against the bound of the checkpointed messages that will be sent (plus feedback/modified parameters) and preserves the original `model_used` from `AgentApproval`. The decision and the reservation are saved in one transaction, so a card stays open after a `402` or `429` and a refused decision (`409`) uses no quota. On `interrupt()`, the turn settles usage incurred up to the pause and emits `done` with `status: "interrupted"`.
- **Defaults**: `max_output_tokens = 1024`, `generation_timeout_seconds = 60` (`ge=1, le=90`), `chat_burst_limit = 10`. Settings live in [`backend/.env.example`](../backend/.env.example) and [`backend/app/core/config.py`](../backend/app/core/config.py).

## Contracts

Keep backend Pydantic schemas, route payloads, and TypeScript client types synchronized across [`backend/app/schemas/auth.py`](../backend/app/schemas/auth.py), [`backend/app/schemas/chat.py`](../backend/app/schemas/chat.py), [`backend/app/schemas/memory.py`](../backend/app/schemas/memory.py), and [`frontend/src/types/index.ts`](../frontend/src/types/index.ts). Legacy `CraftMode` values (`standard`, `architect`, `code`, `brainstorm`, `agent`) and `/chat` endpoints are **v1 compatibility identifiers**. The desktop app will not show modes.

### HTTP and SSE contract table

| Surface | Endpoints & Source | Casing | Authoritative Fields & Notes |
| --- | --- | --- | --- |
| **Auth** | `POST /auth/register`, `POST /auth/login`, `GET /auth/me`, `POST /auth/plan` ([`auth.py`](../backend/app/api/routes/auth.py), [`auth.py` schemas](../backend/app/schemas/auth.py)) | camelCase (`LoginResponse`) / standard fields (`UserResponse`) | `LoginResponse`: `accessToken`, `tokenType`, `user` (`id`, `name`, `email`, `plan`). Google OAuth routes live at `/auth/google/login` and `/auth/google/callback` ([`google_oauth.py`](../backend/app/api/routes/google_oauth.py)). `POST /auth/plan` returns `403`. |
| **Quota & Models** | `GET /chat/quota`, `GET /chat/models` ([`chat.py` routes](../backend/app/api/routes/chat.py), [`chat.py` schemas](../backend/app/schemas/chat.py)) | camelCase | `QuotaResponse`: `requestsRemaining`, `tokensRemaining`, `totalRequests`, `totalTokens`. `ModelInfoResponse`: `id`, `name`, `description`, `requiredPlan`. Matches `Quota` and `Model` in [`frontend/src/types/index.ts`](../frontend/src/types/index.ts). |
| **Memory & Preferences** | `GET/PUT /memory/preferences`, `GET/POST/DELETE /memory`, `DELETE /memory/{memory_id}` ([`memory.py` routes](../backend/app/api/routes/memory.py), [`memory.py` schemas](../backend/app/schemas/memory.py)) | camelCase (`CamelModel`) | `UserPreferencesResponse`: `userId`, `customInstructionsProfile`, `customInstructionsStyle`, `memoryEnabled`, `updatedAt`. `UserMemoryResponse`: `id`, `userId`, `category` (`general`, `tech_stack`, `project`, `preference`), `content`, `isActive`, `sourceConversationId`, `createdAt`, `updatedAt`. `MemoryListResponse`: `memories`, `total`, `memoryEnabled`. Matches [`frontend/src/types/index.ts`](../frontend/src/types/index.ts) and [`memoryService.ts`](../frontend/src/services/memoryService.ts). |
| **Legacy Chat & History (JSON)** | `POST /chat`, `GET /chat/conversations`, `GET /chat/{conversation_id}/history`, `DELETE /chat/{conversation_id}` ([`chat.py` routes](../backend/app/api/routes/chat.py), [`chat.py` schemas](../backend/app/schemas/chat.py)) | snake_case | `ChatRequest`: `message`, `conversation_id`, `model`, `mode`, `request_id`. `ChatResponse`: `response`, `tokens_used`, `tokens_remaining`, `conversation_id`, `usage_estimated`, `model_used`, `mode_used`. `ConversationResponse`: `id`, `title`, `created_at`, `updated_at`. `MessageResponse`: `id`, `role`, `content`, `created_at`, `model_used`, `mode_used`, `actions`. On a user message, `actions` lists the actions the user decided about in that turn: `action_id`, `tool_call_id`, `tool`, `tier`, `parameters` (as run), `status` (`running`, `completed`, `failed`, `rejected`, `stopped`, `not_run`, `unknown`) and `output`. Matches `ConversationResponse` and `HistoryMessage` in [`frontend/src/types/index.ts`](../frontend/src/types/index.ts), and `StoredAction` in [`actionOutcome.ts`](../frontend/src/components/chat/actionOutcome.ts). |
| **Conversational SSE (`mode != "agent"`)** | `POST /chat/stream` ([`chat.py` service](../backend/app/services/chat.py), [`stream.ts`](../frontend/src/services/stream.ts)) | snake_case | Default `data:` JSON frames with `type`: `start` (`conversation_id`, `request_id`, `model_used`, `mode_used`), `chunk` (`content`), `done` (`conversation_id`, `tokens_used`, `tokens_remaining`, `model_used`, `mode_used`, `usage_estimated`), `error` (`status`, `error`, `conversation_id`). `start` provides Conversation identity before tokens; EOF without `done` is treated as interrupted. |
| **Agent Studio SSE (`mode == "agent"`)** | `POST /chat/stream`, `POST /chat/approval` ([`chat.py` service](../backend/app/services/chat.py), [`sseParser.ts`](../frontend/src/utils/sseParser.ts), [`frontend/src/types/index.ts`](../frontend/src/types/index.ts)) | camelCase (except `usage_estimated`) | Typed `event:` frames: `start` (`conversationId`, `requestId`, `modelUsed`, `modeUsed`; first frame of `/chat/stream`, not sent by `/chat/approval`), `thought` (`thought`), `action_call` (`actionId`, `tool`, `args`, `tier`; sent once the model's reply is complete), `approval_required` (`actionId`, `tool`, `toolName`, `tier`, `parameters`, `rationale`, `diff`), `action_result` (`actionId`, `tool`, `output`), `token` (`token`), `error` (`status`, `error`, `conversationId`), and `done`. On `done`, `status` is `"interrupted"` (`actionId`, `totalSteps`, `conversationId`, `tokensUsed`, `tokensRemaining`, `modelUsed`, `modeUsed`) or `"completed"` (`totalSteps`, `conversationId`, `tokensUsed`, `tokensRemaining`, `modelUsed`, `modeUsed`, snake_case `usage_estimated`). EOF without `done` is treated as interrupted. Tool calls in a reply that did not finish normally are never run, stored or shown; the turn ends with `error`. |
| **HITL Approval REST** | `POST /chat/approval`, `GET /chat/{conversation_id}/approval` ([`chat.py` routes](../backend/app/api/routes/chat.py), [`chat.py` schemas](../backend/app/schemas/chat.py)) | camelCase | `ApprovalDecisionRequest`: `actionId`, `decision` (`approve`, `modify`, `reject`), `modifiedParams`, `feedback`. `ApprovalPendingResponse`: `actionId`, `conversationId`, `tool`, `toolName`, `tier`, `parameters`, `rationale`, `diff`, `status`. Any other `decision` returns `422`. A card that was already used, or that the conversation has moved past, returns `409`, and its `detail` says what became of the action; sending a new message retires an open card. Sending to a conversation that has been deleted returns `404`. |

### Model catalog and legacy aliases

[`backend/app/ai/llm.py`](../backend/app/ai/llm.py) exposes actual Groq model IDs:
- `openai/gpt-oss-20b` (`free` and above)
- `openai/gpt-oss-120b` (`hyper`)

Legacy aliases `llama3-8b-8192`, `gemma-7b-it`, and `mixtral-8x7b-32768` resolve to `openai/gpt-oss-20b`; `llama3-70b-8192` resolves to `openai/gpt-oss-120b`. Responses always disclose the resolved model ID, and unknown IDs are rejected with HTTP `422`. Account permissions and live provider availability still require a credentialed smoke check.

## Verification and CI checks

### Choosing the test database

Backend pytest runs on either database. With `GPTCRAFT_TEST_DATABASE_URL` unset it uses a temporary SQLite file. Set the variable to run on PostgreSQL as described below, or on a SQLite file whose name ends in `_test`; the suite works in a separate file beside it and removes that file afterwards. Tests of PostgreSQL schemas and RLS are reported as skipped on SQLite, so run both before release.

### Local PostgreSQL with Podman

Use PowerShell 7.2+ from the repository root. On Windows, start a Podman machine first. For WSL 2, set `$env:CONTAINERS_MACHINE_PROVIDER = 'wsl'`, run `podman machine init gptcraft` once, then `podman machine start gptcraft`. On Linux use rootless Podman with cgroup v2.

```powershell
./scripts/postgres.ps1 -Mode Test    # Disposable PostgreSQL and backend pytest, also used in CI
./scripts/postgres.ps1 -Mode Verify  # Disposable PostgreSQL and the full verification script
./scripts/postgres.ps1 -Mode Dev     # Set DATABASE_URL in this same shell for local development
```

Each test run creates a separate `gptcraft_test` container, sets `GPTCRAFT_TEST_DATABASE_URL` temporarily and removes the container on exit. Development uses `gptcraft-postgres`, database `gptcraft` and volume `gptcraft-pg16`. Supply a local signing secret, then run `uv run --locked python -m app.db.migrate` from `backend/` before starting the API. Run Dev again in each new shell. Stop with `podman stop gptcraft-postgres` and, for a dedicated Windows VM, `podman machine stop gptcraft`. Keep the container and volume together. The randomly generated credentials are held in container metadata, accessible to local Podman operators. Never use them for hosted environments.

PostgreSQL 16 Alpine runs with a 384 MiB memory limit, one CPU, 32 MiB shared buffers and a dynamic localhost port. The app role owns its database without cluster superuser privileges. This remains a local owner setup and does not validate restricted-role tenant isolation. On the isolated GitHub runner, CI also verifies test cleanup, fresh migration, persistence of the seeded plan across a development container restart and a repeated migration.

### Check command

```text
uv run --no-project --python 3.14 scripts/verify.py
```

Run it from the repository root after `npm ci` in `frontend/`. [`scripts/verify.py`](../scripts/verify.py) runs the backend tests on SQLite and PostgreSQL, the frontend type check, lint, tests and build, the browser tests, and checks of documents, dependencies, secrets and scripts.

- `--only backend,docs` runs some parts, `--json FILE` saves the result, `--require-postgres` refuses a result without PostgreSQL.
- Exit code 0 means passed, 1 failed, 2 that a required check could not run. PostgreSQL is optional by default. It uses `GPTCRAFT_TEST_DATABASE_URL` when set, otherwise a temporary podman container.
- It does not run the harness and session-hook checks below. The older Windows script [`scripts/verify.ps1`](../scripts/verify.ps1) runs those, the backend tests on one database and the frontend checks.

### Using an existing PostgreSQL server

Create a dedicated PostgreSQL 16+ database such as `gptcraft_test`. Give the test role permission to create schemas there. Set `GPTCRAFT_TEST_DATABASE_URL` in the shell before running the tests. Use a direct `postgresql://` connection with a database name ending in `_test` and keep credentials outside Git. The suite creates a unique schema per run, recreates tables inside it, and drops that schema on completion.

```powershell
$env:GPTCRAFT_TEST_DATABASE_URL = "postgresql://gptcraft@127.0.0.1:5432/gptcraft_test"
```

### Harness and session-hook checks

Run both Antigravity (AGY) CLI harness checks from the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/check-harness.ps1
powershell -ExecutionPolicy Bypass -File scripts/test-session-hook.ps1
```

[`scripts/test-session-hook.ps1`](../scripts/test-session-hook.ps1) validates the `.agents/hooks.json` `SessionStart` command from both the repo root and nested `backend/` directory, confirms repository/branch JSON output, and verifies that bounded Mem0 diagnostics distinguish structured/CLI failures without auto-printing raw memory facts (use `.agents/scripts/mem0_helper.ps1` for deliberate project memory lookups).

### Browser contract checks

From `frontend/`, install Chromium and run Playwright E2E tests:

```powershell
cd frontend
npx playwright install chromium
npm run test:e2e
```

On Linux CI, pass `--with-deps chromium`. The Playwright suite starts its own Vite dev server and mocks auth/chat endpoints (`frontend/e2e/app.spec.ts`); it verifies UI/contract behavior and does not prove live Supabase or Groq integration. `npx playwright test -c e2e/real` runs the screen against the real backend with a scripted model, a temporary SQLite file and a temporary folder. It uses ports 3471 to 3473 and is not part of the check command.

### GitHub Actions checks

[`.github/workflows/verify.yml`](../.github/workflows/verify.yml) runs these checks:
- **Backend (postgres)**, **Frontend**, **Browser contracts** and **Windows hook**
- **Check (Linux)** and **Check (Windows)**: the check command. Windows leaves out the browser tests and PostgreSQL.
- **Check (macOS)**: the same as Windows. Do not make it a required check, because hosted Mac machines can stay queued for a long time.
- **Trivy dependency scan**

Require all of them except Check (macOS) on both `main` and `staging`. Require an up-to-date PR and resolved conversations, block force pushes and deletions, and allow solo development without a second reviewer. Verify runs on PRs, pushes to either branch and manual dispatch. Weekly Dependabot updates for action pins target staging once the configuration reaches main.

**Trivy dependency scan** checks both lockfiles including development dependencies for fixable high and critical vulnerabilities. Update the Trivy release and Linux archive digest together. Add it to branch rules only after its first successful hosted run. Every check except Check (macOS) also gates Vercel deployment.

## Branching, staging, and promotion

Development follows a three-tier integration flow (`feature -> staging -> main`):

1. **Feature branches (`feat/...`, `fix/...`)**: Open PRs against `staging`, gated by the `Verify` GitHub Actions workflow.
2. **Staging soak**: Run the check command, the harness checks (`scripts/check-harness.ps1`, `scripts/test-session-hook.ps1`) and operator smoke checks on `staging`.
3. **Release PR (`staging -> main`)**: Open a release PR after staging soak passes.
4. **Maintenance-window promotion (hosted version)**: Stop traffic, back up the database, run `uv run --locked --no-dev python -m app.db.migrate`, promote `staging` to `main`, deploy the new backend/frontend artifacts, and run post-deploy smoke checks.

Before promotion or immediately after deploy, confirm: schema migration succeeded, all hosted CI checks passed, `GET /health` returns healthy JSON, `GET /chat/models` returns the model catalog, unauthenticated `POST /chat` returns `401` rather than SPA HTML, real sign-in and real chat work, displayed model identity matches the resolved Groq ID, quota settlement updates accurately, and Stop/disconnect cancellation halts upstream generation through the deployed proxy.

## Appendix: Optional PaaS adapters

These configurations are for the hosted version. When using serverless or edge adapters, note that local host workspace tools and local `stdio` MCP subprocesses cannot persist or be isolated between serverless calls.

### Vercel

Use Hobby only for personal, non-commercial projects within its [free limits](https://vercel.com/docs/plans/hobby). Leave both Git auto-deployments off. Choose the repository root and **Other** preset for the full-stack project. Set production application secrets in Vercel as above. Use same-origin API requests. Confirm the project, database, backup and recovery plan before approving any deployment.

1. In GitHub Settings → Environments, restrict `vercel-production` to the `main` branch and require operator approval. For a solo repository, allow the operator to approve their own runs. Set environment secrets `VERCEL_ORG_ID`, `VERCEL_PROJECT_ID` and `VERCEL_TOKEN` for that project. For protected deployment URLs set `VERCEL_AUTOMATION_BYPASS_SECRET` from [Vercel's automation settings](https://vercel.com/docs/deployment-protection/methods-to-bypass-deployment-protection/protection-bypass-automation). Keep app credentials out of Actions.
2. Follow the maintenance window above. Migrate with the exact candidate code and keep traffic stopped. After promotion to main, run **Actions → Verify → Run workflow** on main and select **Deploy main to Vercel**. Ordinary pushes, PRs and unchecked dispatches only verify. Approve the environment after confirming the SHA, migration and backup. The workflow never runs production migrations.
3. The CLI stages a production build without assigning domains. [Smoke checks](../scripts/smoke-vercel.mjs) require the SPA, healthy JSON, a nonempty model catalog and an anonymous chat rejection. Redirects and HTML returned for API routes fail verification. Promotion requires the same main SHA. If staging fails, inspect the run and Vercel deployment before retrying.
4. Check the production domain and complete the operator checks above before restoring traffic. On failure keep traffic stopped, follow the database reconciliation procedure, then restore the compatible previous deployment through Vercel Instant Rollback. Recheck the domain before reopening. A domain rollback cannot undo a database migration.

- **Root full-stack config** uses [`vercel.json`](../vercel.json) with the **Other** framework preset. It builds `frontend/` into `public/` and routes API calls to [`api/index.py`](../api/index.py). For this adapter only, prepare a clean deployment checkout before uploading it so the [Vercel Python builder](https://vercel.com/docs/functions/runtimes/python) can read the backend metadata at the deployment root. Run this from the checkout root and leave the generated copies uncommitted.

  ```powershell
  Copy-Item -LiteralPath backend/pyproject.toml, backend/uv.lock, backend/.python-version -Destination .
  ```
- **Static frontend config ([`frontend/vercel.json`](../frontend/vercel.json))**: Optional Vite SPA-only deployment configuration with SPA catch-all rewrites.
- **Held auto-deployments**: Both `vercel.json` and `frontend/vercel.json` set `"git": { "deploymentEnabled": false }` so pushes do not bypass the `staging -> main` promotion gate.

### Cloudflare Workers

- **`gpt-craft-backend`**: For Vercel-only hosting disconnect this Worker's Git build in Cloudflare → Workers & Pages → Settings → Builds. Check for existing traffic and data before retiring any Cloudflare or Railway project.

## Agent runtime defaults

Leave `GPTCRAFT_SINGLE_OPERATOR=false` on shared hosts. The default excludes built-in workspace tools from the graph and blocks registration of local stdio MCP servers. Set it to `true` only for a trusted single-operator workspace. Restart the backend after changing it. This setting grants access to the host. An approval is not a sandbox: a command can reach everything your account can. Review configured remote MCP services independently.

MCP tiers accept integer values 1, 2 and 3. Other values require approval under Tier 2. Tool error details stay out of model context. Workspace searches stop at 5,000 entries, 4 MiB of input, an oversized line, cancellation or 200 matches. The response identifies partial results.

Agent `action_result` events retain `actionId` and include `toolCallId` for correlation with the original call plus `status` (completed, rejected, failed, stopped, not_run or unknown). An approved action runs apart from the reply. When the reply is stopped, loses its connection or reaches its time limit, the action is told to stop, and its outcome is saved in `agent_approvals` before the reservation is settled. An action that the process did not live to record is reported as `unknown`.

A command runs in its own process group (a job object on Windows) and ends together with every program that can be found, also with programs it leaves in the background. **Known limit:** on a Mac and on Linux, a program that starts its own session and closes the output it inherited cannot be connected to its command any more. It goes on running after a stop, the time limit or the normal end. The stop message says that this is possible. If such a program is seen but cannot be ended, the status is `unknown`. Only a sandbox for commands will remove this limit. A command that ended by itself just before it was stopped is reported with its real result. A provider reply counts as complete if it has a finish reason or a `[DONE]` line. A reply with neither ends as an `error` event and is not saved. On interruption, `done.usage_estimated` follows the same accounting policy as completion. Usage is summed across model steps in a generation. When any step lacks usage, retain the reservation.
