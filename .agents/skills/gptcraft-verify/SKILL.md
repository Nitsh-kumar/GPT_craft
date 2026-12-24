---
name: gptcraft-verify
description: >-
  Run the checks of the GPTCraft monorepo with one command on Mac, Windows or
  Linux: backend tests on SQLite and PostgreSQL, frontend checks and build,
  browser tests, documents, dependencies and secrets. Use this skill before
  completing any feature, bugfix, or refactor, or when the user asks to test or
  validate the repo.
---

# GPTCraft Verification Skill

From the repository root, with Python 3.11 or newer, uv and Node 24 installed:

```sh
cd frontend && npm ci && npx playwright install chromium && cd ..   # once per checkout
python scripts/verify.py                                            # everything
python scripts/verify.py --only backend,frontend                    # some parts
```

- Exit code 0 means passed, 1 failed, 2 a required part could not run, 130 interrupted. Report every "not run" part; it is never a pass.
- The tests do not need PostgreSQL: they use a temporary SQLite file. They also run on PostgreSQL when podman works or `GPTCRAFT_TEST_DATABASE_URL` names a database ending in `_test`. Add `--require-postgres` before a release or after database changes.
- The browser tests need port 3000 to be free.
- Check a work package's owned paths with `python scripts/check_ownership.py --issue <number>`.

After changing `.agents/`, also run the harness checks (PowerShell 7):

```powershell
pwsh -File scripts/check-harness.ps1
pwsh -File scripts/test-session-hook.ps1
```

For one test, run `uv run --locked python -m pytest -q <file>` in `backend/`, or the matching script from `frontend/package.json` in `frontend/`. See `docs/OPERATIONS.md` for details.
