"""Validate the dedicated test database before loading application settings."""
import os
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

postgres_only = pytest.mark.skipif(
    os.environ.get("GPTCRAFT_TEST_DATABASE_URL", "sqlite").startswith("sqlite"),
    reason="Checks PostgreSQL schemas and row-level security, which SQLite does not have",
)


def isolated_database_url(value: str, run_id: str) -> str:
    """Point at a schema (PostgreSQL) or sibling file (SQLite) that only this run uses."""
    if not value:
        raise pytest.UsageError("GPTCRAFT_TEST_DATABASE_URL is empty. Unset it to use a temporary SQLite file")
    try:
        url = make_url(value)
    except (ArgumentError, ValueError):
        raise pytest.UsageError("Invalid GPTCRAFT_TEST_DATABASE_URL") from None
    if url.drivername in {"sqlite", "sqlite+pysqlite"}:
        path = Path(url.database or "")
        if not path.stem.endswith("_test") or url.query:
            raise pytest.UsageError("Expected a dedicated SQLite file with a name ending in _test")
        return url.set(database=str(path.with_name(f"{path.stem}-{run_id}{path.suffix}"))).render_as_string()
    if (url.drivername not in {"postgresql", "postgresql+psycopg2"}
            or not (url.database or "").endswith("_test")
            or set(url.query) - {"sslmode", "sslrootcert"}):
        raise pytest.UsageError("Expected a dedicated PostgreSQL database ending in _test")
    return url.update_query_dict({"options": f"-csearch_path={run_id}"}).render_as_string(hide_password=False)


LEGACY_CONVERSATIONS = """CREATE TABLE conversations_legacy (
    id INTEGER NOT NULL, user_id INTEGER NOT NULL, title VARCHAR NOT NULL,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id), FOREIGN KEY(user_id) REFERENCES users (id))"""
CHECKPOINT_TABLES = ("agent_checkpoints", "agent_checkpoint_blobs", "agent_checkpoint_writes")


def downgrade_conversations(engine) -> None:
    """Return a migrated database to the older layout, where state is keyed by conversation id."""
    with engine.begin() as conn:
        for table in CHECKPOINT_TABLES:
            conn.execute(text(
                f"UPDATE {table} SET thread_id = (SELECT CAST(c.id AS VARCHAR) FROM conversations c "
                f"WHERE c.thread_id = {table}.thread_id)"))
        if engine.dialect.name == "postgresql":
            conn.execute(text("ALTER TABLE conversations DROP COLUMN thread_id"))
            return
    engine.dispose()
    raw = engine.raw_connection()
    try:
        raw.driver_connection.isolation_level = None
        raw.driver_connection.executescript(f"""PRAGMA foreign_keys = OFF;
            {LEGACY_CONVERSATIONS};
            INSERT INTO conversations_legacy SELECT id, user_id, title, created_at, updated_at FROM conversations;
            DROP TABLE conversations;
            ALTER TABLE conversations_legacy RENAME TO conversations;
            CREATE INDEX ix_conversations_id ON conversations (id);""")
    finally:
        raw.invalidate()
        raw.close()
