# SQLite on the desktop, PostgreSQL only for the hosted version

**Status:** Accepted, 24 December 2026. SQLite support is in the backend. The desktop data folder is not built yet.

## Context
People who install an app cannot be asked to run a database server. The hosted version has many users at once and relies on PostgreSQL features.

## Decision
1. The desktop app stores its data in one SQLite file. PostgreSQL and its driver are not part of the app.
2. The hosted version uses PostgreSQL. Row-level security exists there only.
3. Both share the same models and the same migration command. Changes to `backend/app/db/`, checkpoints or accounting must pass the backend tests on both databases.
4. `DATABASE_URL` has no default, so a hosted deployment that forgets it fails to start instead of writing to a local file.

## Evidence
- The backend tests run on both databases, locally and in CI. Tests of PostgreSQL schemas and row-level security are skipped on SQLite.
- Every SQLite connection turns on foreign keys, write-ahead logging and a 15-second wait for locks, see [`session.py`](../../backend/app/db/session.py).

## What would change it
Nothing known today. A measured case where waiting for SQLite's single writer delays a chat would reopen it.
