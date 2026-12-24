# GitHub Copilot Instructions — GPTCraft Monorepo

You are assisting with development on **GPTCraft**, a production AI chat platform built with FastAPI + LangGraph + SQLAlchemy on the backend and React 19 + TypeScript + Vite + Tailwind CSS v4 on the frontend.

---

## 1. Monorepo Working Directory Discipline

- **Backend**: Python FastAPI service in `backend/`. Run its commands there through uv, for example `uv run --locked python -m pytest -q`. Migrations: `uv run --locked python -m app.db.migrate`.
- **Frontend**: React 19 SPA in `frontend/`. Commands (`npm run dev`, `npm run build`, `npm run lint`) must be run with working directory `frontend/`.
- User tier hierarchy is `free` -> `super` -> `hyper`.
- Auth endpoints (`/auth/login`, `/auth/register`) return camelCase (`accessToken`, `tokenType`, `user`).

---

## 2. Integrated Agent Skills

The repository includes modular skills in `.github/skills/` that specify procedures and tooling workflows:

1. **`keploy`** ([`.github/skills/keploy/SKILL.md`](./skills/keploy/SKILL.md)):
   - **Purpose**: Automated API test generation, network interaction recording, and dependency mock stubbing.
   - **Trigger**: When recording API traffic, replaying tests without external dependencies, or verifying breaking API changes.

2. **`mitmproxy`** ([`.github/skills/mitmproxy/SKILL.md`](./skills/mitmproxy/SKILL.md)):
   - **Purpose**: Interactive SSL/TLS intercepting proxy, packet manipulation, and API security testing.
   - **Trigger**: When inspecting, modifying, or fuzzing REST/WebSocket traffic, writing custom Python proxy addons (`mitmdump -s`), or auditing for OWASP API flaws.

3. **`trivy`** ([`.github/skills/trivy/SKILL.md`](./skills/trivy/SKILL.md)):
   - **Purpose**: Comprehensive security scanner for CVE vulnerabilities, exposed secrets, IaC misconfigurations, and SBOM generation.
   - **Trigger**: When scanning filesystems, dependencies (`backend/uv.lock`, `package.json`), Dockerfiles, or container images for security risks.

---

## 3. Verification & Quality Gates

Before finalizing changes or declaring work complete:
- Run `python scripts/verify.py` from the repository root on Mac, Windows or Linux (first `npm ci` in `frontend/`). Use `--only backend,frontend` for some parts.
- Tests do not need PostgreSQL. They use a temporary SQLite file, and PostgreSQL too when podman works.
- Report parts shown as "not run". They did not pass.
- Ensure no secret keys (`GROQ_API_KEY`, `SECRET_KEY`, etc.) are exposed to frontend client bundles.
