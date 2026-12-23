---
name: gptcraft-dev
description: >-
  Start, configure, or debug the local development environment for the GPTCraft
  Personal Agent monorepo (FastAPI backend on port 8000 and React/Vite frontend
  on port 3000). Use this skill when the user asks to run the app, bootstrap the
  local environment, or add full-stack features across FastAPI, LangGraph, and React.
---

# GPTCraft Development & Full-Stack Workflow Skill

Refer to `docs/OPERATIONS.md` as the canonical reference for runtime versions (uv with Python 3.14, Node 24), dependency management, database migrations, accounting rules, API/SSE contracts, and verification commands.

## Quickest start: everything in podman

Needs podman and Python, but no `.env` files. Tried on a Mac so far:

```sh
python scripts/dev_podman.py up      # add --llm-url http://127.0.0.1:1234/v1 for a model on this computer
python scripts/dev_podman.py open    # opens the app signed in; the sign-in forms need Supabase
python scripts/dev_podman.py down
```

## 1. Environment Bootstrap

To run the servers directly, and if `.env` files or dependencies are not yet initialized:

```powershell
# Backend setup (Windows PowerShell / pwsh)
cd backend
uv sync --locked
if (!(Test-Path .env)) { Copy-Item .env.example .env }
uv run --locked python -m app.db.migrate

# Frontend setup
cd ../frontend
if (!(Test-Path node_modules)) { npm ci }
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

The same uv commands work on POSIX. Use `npm ci` in `frontend/`. Never commit secrets or local databases.

## 2. Starting Development Servers

Always run explicit schema migration before starting the backend (application import does not create tables or seed plans):

- **Backend API (`http://localhost:8000`, Swagger UI at `/docs`)**:
  ```powershell
  cd backend
  uv run --locked python -m app.db.migrate
  uv run --locked python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
  ```
- **Frontend UI (`http://localhost:3000`)**:
  ```powershell
  cd frontend
  npm run dev
  ```
- Or launch both on Windows with `scripts/dev.ps1` (after the first migration).

## 3. Adding a Full-Stack Feature or AI Tool

1. **AI / LangGraph Layer (`backend/app/ai/`)**:
   - Add new workspace tools in `backend/app/ai/tools/` and bind them in `backend/app/ai/graph/agent.py`.
   - Extend `AgentState` in `backend/app/ai/graph/state.py` if additional state keys are required.
2. **Database & Service Layer (`backend/app/db/`, `backend/app/services/`)**:
   - Update models in `backend/app/db/models.py`, explicit migrations in `backend/app/db/migrate.py`, and CRUD helpers in `backend/app/db/`.
   - Update `ChatService`, `AuthService`, or `MemoryService` in `backend/app/services/`. (Runtime user memory and preferences live in SQLAlchemy `UserPreferences` and `UserMemory` via `backend/app/services/memory.py`, never Mem0.)
3. **API & Schema Contract (`backend/app/schemas/`, `backend/app/api/routes/`)**:
   - Update Pydantic models and FastAPI routes, preserving existing casing contracts (camelCase for auth, quota, memory preferences/memories, and Agent Studio SSE envelopes; snake_case for legacy conversation/chat/SSE metadata per `docs/OPERATIONS.md`).
   - Add or update offline tests in `backend/tests/` using the documented provider factory fakes.
4. **Frontend Sync (`frontend/src/`)**:
   - Mirror schema updates in `frontend/src/types/index.ts`.
   - Update API clients in `frontend/src/services/chatService.ts`, `authService.ts`, or `memoryService.ts`.
   - Route streaming responses through `frontend/src/utils/sseParser.ts` (`parseSseBuffer`) to handle both typed Agent Studio envelopes and conversational frames.
   - Update hooks (`frontend/src/hooks/useChat.ts`, `useQuota.ts`) and UI components (`frontend/src/components/`).
5. **Verify**: run `python scripts/verify.py` from the repository root. Tests use a temporary SQLite file, and PostgreSQL too when podman works. See the `gptcraft-verify` skill.
