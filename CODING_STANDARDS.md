# GPTCraft Coding Standards

These standards define the architectural, security, and quality judgment calls enforced during code reviews using `mattpocock-skills` (`code-review` for Standards + Spec verification, and `domain-modeling` with [`GLOSSARY.md`](GLOSSARY.md) and `docs/adr/` for domain alignment). CI and [`scripts/verify.py`](scripts/verify.py) enforce linting and type checks; this document covers conventions beyond mechanical checks.

---

## 1. Architectural Boundaries & Layering

### 1.1 Backend Separation of Concerns
- **Routes (`backend/app/api/routes/`)**: Transport layer only (HTTP parsing, dependency injection via `get_db` / `get_current_user`, status codes). **Never execute raw SQL queries, complex ORM transactions, or LLM graph invocations directly inside route functions.**
- **Services (`backend/app/services/`)**: Business logic, policy checks and LangGraph orchestration.
- **Data Access (`backend/app/db/`)**: Database session management, SQLAlchemy models ([`models.py`](backend/app/db/models.py)), explicit schema migration ([`migrate.py`](backend/app/db/migrate.py)), and atomic CRUD helpers.
- **AI Engine (`backend/app/ai/`)**: State graphs, checkpointer ([`checkpointer.py`](backend/app/ai/graph/checkpointer.py)), prompts, tools, MCP client manager, and provider factory ([`llm.py`](backend/app/ai/llm.py)).

### 1.2 Frontend Component Hierarchy
- **Pages (`frontend/src/pages/`)**: Thin route containers composing layouts, hooks, and section components (< 250 lines).
- **Custom Hooks (`frontend/src/hooks/`)**: Encapsulate non-trivial state, network subscriptions, abort handling, and event listeners.
- **Components (`frontend/src/components/`)**: Reusable UI primitives and isolated widgets (`ApprovalCard`, `TelemetryDrawer`, `PersonalizationModal`, etc.) that explicitly handle `loading`, `error`, and `empty` states.

---

## 2. Cross-Stack Contract Conventions

### 2.1 Casing, Contracts, and TypeScript Sync
- Follow the authoritative contract summary in [`docs/OPERATIONS.md`](docs/OPERATIONS.md) rather than duplicating endpoint or payload tables here.
- **Internal Python**: Models, internal methods, and database columns use `snake_case`. Pydantic aliases (`auth.py`, `chat.py`, `memory.py`) must match the documented external contract.
- **TypeScript Sync**: Whenever changing [`backend/app/schemas/auth.py`](backend/app/schemas/auth.py), [`backend/app/schemas/chat.py`](backend/app/schemas/chat.py), or [`backend/app/schemas/memory.py`](backend/app/schemas/memory.py), simultaneously update [`frontend/src/types/index.ts`](frontend/src/types/index.ts), client services, and HTTP/SSE tests.

---

## 3. Security

### 3.1 Actions on the Computer
- Built-in host tools ([`workspace.py`](backend/app/ai/tools/workspace.py)) and local `stdio` MCP servers ([`manager.py`](backend/app/ai/mcp/manager.py)) stay off unless `GPTCRAFT_SINGLE_OPERATOR=true`. A change must not add another way to turn them on.
- An approved action runs once and is exactly the one that was shown. In the desktop app, one broker decides about every action ([ADR 0009](docs/adr/0009-one-permission-broker.md), not built yet). Reject code that would let the agent approve itself.
- The app enforces limits on folders and data. Never rely on the model to follow them.

### 3.2 Secrets
- Provider keys (`GROQ_API_KEY`), signing secrets (`SECRET_KEY`) and database credentials must **never** appear in frontend bundles, `VITE_*` variables, logs, client error payloads or Git.
- The desktop app will keep a user's cloud key in the key store of the operating system, never in the database or a settings file.

### 3.3 Dependencies
- Users of the app install nothing. A new dependency needs a ready-made build for every supported system. `scripts/check_deps.py` checks this for Python.

### 3.4 Hosted Version Only
- **Ownership**: Every read, mutation, approval, memory operation, checkpoint access or stream verifies `user_id == current_user.id`. The application connects as the database owner, which bypasses row-level security, so these checks are the protection.
- **Row-level security**: [`migrate.py`](backend/app/db/migrate.py) enables it on all internal PostgreSQL tables, without policies for browser access.
- **Disabled accounts**: `AuthService.get_user_by_token` verifies `user.is_active` and raises `403`.
- **Plans and quotas**: `free` -> `super` -> `hyper` (legacy `pro` has the `super` quotas). Feature and model gates return explicit errors (`403`, `422`), never `500`. Token reservation, settlement and burst limits run on the server through [`crud_token.py`](backend/app/db/crud_token.py). Public plan changes stay disabled.

---

## 4. UI Design System & Theme Compatibility

### 4.1 Semantic CSS Tokens
- Use the "Modern Studio / Precision Atelier" semantic tokens defined in [`frontend/src/index.css`](frontend/src/index.css) and documented in [`DESIGN.md`](DESIGN.md).
- **Never hardcode hex or raw Tailwind grays** for structural surfaces or primary text. Use semantic tokens (`--canvas`, `--surface`, `--raised`, `--sunken`, `--ink`, `--ink-2`, `--ink-3`, `--line`, `--line-strong`, `--accent`, `--warn`, `--danger`, `--ok`, and legacy `--ember` aliases) with accessible contrast in both light and dark modes.

---

## 5. Streaming, HITL & Tool Safety Hygiene

### 5.1 SSE Resilience & Schema Reference
- Real-time streaming endpoints use Server-Sent Events (`text/event-stream`) via [`CancellableStreamingResponse`](backend/app/api/streaming.py) and client `AbortController`. Generators must terminate cleanly without orphan background tasks on disconnect or stop requests.
- Canonical Agent Studio (`thought`, `action_call`, `approval_required`, `action_result`, `token`, `done`, `error`) and legacy v1 (`start`, `chunk`, `done`, `error`) SSE payload shapes are defined in [`docs/OPERATIONS.md`](docs/OPERATIONS.md), [`backend/app/schemas/chat.py`](backend/app/schemas/chat.py), [`backend/app/services/chat.py`](backend/app/services/chat.py), and [`frontend/src/types/index.ts`](frontend/src/types/index.ts).

### 5.2 Tool Guardrails & HITL Checkpointing
- **Output Truncation**: Truncate tool outputs to 4,000 characters (`MAX_TOOL_OUTPUT_CHARS`) before re-injecting into LLM context.
- **Path Confinement**: Confine all workspace file/command paths inside the workspace root (`resolve_workspace_path`) and reject traversal (`..`, external absolute paths).
- **Execution Timeout**: Keep the 30-second default for tool commands (`DEFAULT_COMMAND_TIMEOUT_SECONDS`) and bounded generation deadline (`generation_timeout_seconds` in [`backend/app/core/config.py`](backend/app/core/config.py), default `60`, max `90`).
- **Non-Interactive Guardrail**: Reject interactive commands (`check_interactive_command`) and run subprocesses with `stdin=subprocess.DEVNULL`.
- **HITL Checkpointing**: Tier 2 (and future Tier 3) operations must suspend via LangGraph `interrupt()`, persist via `SQLAlchemyCheckpointSaver` ([`backend/app/ai/graph/checkpointer.py`](backend/app/ai/graph/checkpointer.py)) and `AgentApproval`, and resume solely through `POST /chat/approval`.

---

## 6. Testing & Deterministic Verification

### 6.1 Offline Testing & Fixtures
- Automated tests (`backend/tests/`) must **never** call live external LLM APIs; inject offline fakes via the provider factory ([`backend/app/ai/llm.py`](backend/app/ai/llm.py)) and use isolated temporary database fixtures leaving no `.db` artifacts behind.

### 6.2 Full-Stack Verification
- Run the [check command](AGENTS.md#check-command) before completing work. Report every part that it lists as "not run".

---

## 7. Code Review Checklist

- [ ] **Architecture & Security**: Layering respected; host tools and `stdio` MCP stay off by default; no secret can reach the interface, logs or Git. Hosted code: every user-scoped query checks `user_id`.
- [ ] **Setup**: Nothing new for the user to install, and no extra step before the first message.
- [ ] **Contract & Type Sync**: Pydantic schemas, TypeScript types (`frontend/src/types/index.ts`), API clients, and HTTP/SSE tests updated together.
- [ ] **Agent Safety & HITL**: Tool guardrails (4,000-char truncation, path confinement, 30s timeout, non-interactive stdin) and `interrupt()` / `SQLAlchemyCheckpointSaver` resumption preserved.
- [ ] **Determinism**: Tests run offline with zero live credentials and pass `scripts/verify.py`.
- [ ] **Harness Sync**: Any PR changing routes, schemas, SSE payloads, tools, migrations, dependencies, or scripts updates the matching pointer doc (`docs/PROJECT_STATUS.md`, `docs/OPERATIONS.md`, or ADR status) in the same PR.
