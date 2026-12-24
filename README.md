# GPTCraft

GPTCraft is becoming a personal assistant that you install on your Mac or Windows PC. It will check your computer, pick a model that runs well on it, and set itself up. Your conversations will stay on your computer unless you choose a cloud model. Later it will also work with your files, and ask before it changes anything.

> [!IMPORTANT]
> **There is no installer yet.** What you can run today is the web version, from source, for development. It sends messages to Groq in the cloud. The desktop app and built-in local models are planned. See [what works today](docs/PROJECT_STATUS.md).

## Run it for development

You need [uv](https://docs.astral.sh/uv/) and Node 24. uv installs Python 3.14 by itself.

**1. Backend.** From `backend/`, install and create your settings file:

```shell
uv sync --locked
cp .env.example .env
```

Edit `.env`:

- `DATABASE_URL=sqlite:///./app.db` is enough on your own computer. The hosted version uses PostgreSQL.
- `SECRET_KEY` must be a long random text. The example value is refused.
- `GROQ_API_KEY` is your own key. Without one the app starts, but chat answers "AI provider is not configured".
- Leave the `SUPABASE_` lines empty if you do not have a project.

Create the tables, then start the server:

```shell
uv run --locked python -m app.db.migrate
uv run --locked python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

**2. Frontend.** In a second terminal, from `frontend/`:

```shell
npm ci
cp .env.example .env
```

Set `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` in `.env` to your Supabase project. Without a project, the example values open the page, but its sign-in form does not work. Then run `npm run dev` and open `http://localhost:3000`.

**3. Sign in.** The sign-in page needs a real Supabase project. Without one, create an account with `POST /auth/register` at `http://localhost:8000/docs`, copy the `accessToken` from the answer, and open `http://localhost:3000/auth-success#token=<accessToken>`.

File and command tools are off. They act on your real files, so read [the defaults](docs/OPERATIONS.md#agent-runtime-defaults) before you turn them on.

## Check your changes

From the repository root, on Mac, Windows or Linux:

```shell
uv run --no-project --python 3.14 scripts/verify.py
```

It runs every test and check, and says clearly when one could not run. PostgreSQL tests need [podman](https://podman.io) or a test database. Browser tests need `npx playwright install chromium` in `frontend/` once, and port 3000 free. Use `--only backend,docs` to run some parts.

## What is where

| Path | Content |
|---|---|
| `backend/` | Python agent and API: FastAPI, LangGraph, SQLAlchemy |
| `frontend/` | Interface: React 19, TypeScript, Vite, Tailwind CSS |
| `scripts/` | Checks and development helpers |
| `evals/` | Tests of how well local models do the agent's work |
| `docs/` | [Status](docs/PROJECT_STATUS.md), [operations](docs/OPERATIONS.md) and [decisions](docs/adr/) |
| `api/`, `vercel.json` | Deployment of the hosted version |
| `.agents/`, `.claude/` | Setup for coding agents |

Working on the code: [`AGENTS.md`](AGENTS.md) has the rules for people and agents, [`CODING_STANDARDS.md`](CODING_STANDARDS.md) the review rules, [`GLOSSARY.md`](GLOSSARY.md) the terms, [`DESIGN.md`](DESIGN.md) the visual system.

## Why an installed app

An assistant that works with personal files should run where the files are. The reasons, the evidence and what would change our mind are in the decision records, starting with [ADR 0005](docs/adr/0005-installed-app-instead-of-hosted-service.md). The hosted version stays maintained but gets no new features. To run it, follow [operations](docs/OPERATIONS.md#hosted-version-deployment).
