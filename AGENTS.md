# GPTCraft agent instructions

GPTCraft is becoming a personal assistant that people install on a Mac or Windows PC. It uses models on their own computer, and the cloud only when they choose it. Today this repository holds the web version: a FastAPI/LangGraph/SQLAlchemy backend and a React/TypeScript/Vite frontend. The desktop app reuses both and is not built yet.

Read [`docs/PROJECT_STATUS.md`](docs/PROJECT_STATUS.md) first: it separates what works from what is planned. The direction is decided in ADRs [0005](docs/adr/0005-installed-app-instead-of-hosted-service.md) to [0009](docs/adr/0009-one-permission-broker.md).

## Check command

```text
uv run --no-project --python 3.14 scripts/verify.py
```

Run it from the repository root before finishing. It is the same on Mac, Windows and Linux. `--only backend,docs` runs some parts, `--help` lists them. A part reported as "not run" has not passed: say so in your report.

## Rules for every change

- Read [`backend/AGENTS.md`](backend/AGENTS.md) or [`frontend/AGENTS.md`](frontend/AGENTS.md) before changing that stack. Run backend commands from `backend/` and frontend commands from `frontend/`.
- **Users install nothing.** A new dependency needs a ready-made build for Apple silicon Macs and Windows. Setup for the user never gets longer.
- **Secrets:** Provider keys and signing secrets never reach the interface, logs, error messages or Git. Commit `.env.example` templates only, never credentials or local databases.
- **Actions on the computer:** Built-in file and command tools and local `stdio` MCP servers stay off unless `GPTCRAFT_SINGLE_OPERATOR=true`. Actions that need approval run only after the user approves exactly that action.
- **Public repository:** Describe behaviour, not attacks. Leave out personal data and local paths.
- Provider errors stay errors, without substitute replies. Tests use the fakes described in [`backend/AGENTS.md`](backend/AGENTS.md).
- Work on one feature at a time and finish it, including its checks, before the next. Leave unrelated refactoring out.
- When you change routes, schemas, events, tools, migrations, dependencies or scripts, update `docs/PROJECT_STATUS.md`, [`docs/OPERATIONS.md`](docs/OPERATIONS.md) or the ADR status in the same pull request.

## Hosted version only

The hosted version stays working and secure, and gets no new features. These rules do not apply to the desktop app:

- Every read and write checks that the data belongs to the signed-in user.
- Plans are `free`, `super` and `hyper`. Public plan changes stay disabled.
- Built-in host tools and local `stdio` MCP servers are never enabled on a shared server.
- Before deploying, follow the maintenance window in [`docs/OPERATIONS.md`](docs/OPERATIONS.md).

## Where to look

- [`docs/OPERATIONS.md`](docs/OPERATIONS.md): setup, HTTP and event contracts, migration, hosted deployment.
- [`CODING_STANDARDS.md`](CODING_STANDARDS.md): review rules. [`DESIGN.md`](DESIGN.md): visual system. [`GLOSSARY.md`](GLOSSARY.md): terms. `docs/adr/`: decisions, which win over other documents.
- [`docs/agents/issue-tracker.md`](docs/agents/issue-tracker.md) and [`docs/agents/triage-labels.md`](docs/agents/triage-labels.md): issues, work packages and labels.
- `.agents/` holds the Antigravity setup and `.claude/` the Claude Code setup. Mem0 ([`.agents/scripts/mem0_helper.ps1`](.agents/scripts/mem0_helper.ps1)) is a manual developer memory. The app never uses it, and it is no source for decisions.
