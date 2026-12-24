# Backend instructions

Python 3.14 with uv. Run `uv sync --locked` from `backend/`. The desktop app will start this same code as a child process ([ADR 0006](../docs/adr/0006-tauri-shell-with-python-child-process.md)), so keep it free of assumptions about a server, a terminal or the current folder.

## Structure and contracts

- Routes (`app/api/routes/`) handle HTTP only. Services (`app/services/`) hold rules and orchestration. `app/db/` owns transactions. `app/ai/` owns the graph, tools, MCP and the model factory ([`app/ai/llm.py`](app/ai/llm.py)).
- No database transaction may stay open during a model call.
- The contracts are in [`docs/OPERATIONS.md`](../docs/OPERATIONS.md#contracts) and `app/schemas/`. When one changes, update [`frontend/src/types/index.ts`](../frontend/src/types/index.ts), the clients and the tests with it.

## Database

- SQLite on the desktop, PostgreSQL for the hosted version ([ADR 0008](../docs/adr/0008-sqlite-on-the-desktop.md)). Changes to `app/db/`, checkpoints or accounting must pass on both.
- Only `uv run --locked python -m app.db.migrate` creates or changes tables. Importing or starting the app never does.
- App memory ([`app/services/memory.py`](app/services/memory.py)) uses SQL and fixed rules, not Mem0.

## Tools and approvals

- [`app/ai/tools/workspace.py`](app/ai/tools/workspace.py) has read tools (Tier 1) and edit and command tools (Tier 2). MCP tools count as Tier 2 unless configured otherwise. The built-in tools and local `stdio` MCP servers exist only with `GPTCRAFT_SINGLE_OPERATOR=true`.
- Keep the limits: paths inside the workspace folder, 4,000 characters of output, a 30-second default per command, no interactive input. A command ends together with the programs it started that can be found, which is not all of them ([`process.py`](app/ai/tools/process.py)).
- Tier 2 actions pause the graph, are stored, and continue only through `POST /chat/approval`. An approval runs once, and only for the action shown. Its outcome is recorded by [`app/services/actions.py`](app/services/actions.py), also when nobody is listening any more. Never report that nothing happened unless that is certain. Read [ADR 0003](../docs/adr/0003-hitl-interruption-and-approval-protocol.md) before changing this. In the desktop app, [one broker](../docs/adr/0009-one-permission-broker.md) will replace it.

## Tests

- `uv run --locked python -m pytest -q` uses a temporary SQLite file. For PostgreSQL set `GPTCRAFT_TEST_DATABASE_URL` to a database whose name ends in `_test`. The [check command](../AGENTS.md#check-command) runs both when podman is available.
- Replace the model with the fakes in [`tests/fakes.py`](tests/fakes.py). Tests never use the network or real credentials.

## Hosted version only

- Every query for conversations, messages, approvals, memories and checkpoints checks `user_id`. Inactive users get `403`. The application connects as the database owner, which row-level security does not restrict, so these checks are the protection.
- JSON and streaming replies use the same quota reservation and settlement (`TokenUsageCRUD`, `ChatService`). Quota days and rate limits use UTC.
- Follow the runbook in [`docs/OPERATIONS.md`](../docs/OPERATIONS.md#migration-before-deployment) before a deployment.
