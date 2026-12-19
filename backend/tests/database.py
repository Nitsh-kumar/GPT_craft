"""Validate the dedicated test database before loading application settings."""
import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


def isolated_database_url(value: str, schema: str) -> str:
    if not value:
        raise pytest.UsageError("Set GPTCRAFT_TEST_DATABASE_URL to a PostgreSQL database ending in _test")
    try:
        url = make_url(value)
    except (ArgumentError, ValueError):
        raise pytest.UsageError("Invalid GPTCRAFT_TEST_DATABASE_URL") from None
    if (url.drivername not in {"postgresql", "postgresql+psycopg2"}
            or not (url.database or "").endswith("_test")
            or set(url.query) - {"sslmode", "sslrootcert"}):
        raise pytest.UsageError("Expected a dedicated PostgreSQL database ending in _test")
    return url.update_query_dict({"options": f"-csearch_path={schema}"}).render_as_string(hide_password=False)
