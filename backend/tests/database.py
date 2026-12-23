"""Validate the dedicated test database before loading application settings."""
import os
from pathlib import Path

import pytest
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
