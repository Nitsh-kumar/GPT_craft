import pytest
from pydantic import ValidationError
from sqlalchemy import text

from app.core.config import Settings
from app.db.session import engine
from tests.database import isolated_database_url


def test_database_required_even_in_debug(monkeypatch):
    monkeypatch.delenv("DATABASE_URL")
    with pytest.raises(ValidationError, match="database_url"):
        Settings(_env_file=None, debug=True)


@pytest.mark.parametrize("url", ["sqlite:///app.db", "mysql://localhost/db", "postgresql://host", ""])
def test_reject_invalid_database(url):
    with pytest.raises(ValidationError, match="PostgreSQL"):
        Settings(_env_file=None, database_url=url)


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+psycopg2"])
def test_postgres_driver_and_connection_options(scheme):
    suffix = "://user:pw%40host@localhost/db?sslmode=require"
    settings = Settings(_env_file=None, database_url=scheme + suffix)
    assert settings.database_url == "postgresql+psycopg2" + suffix


@pytest.mark.parametrize("url", [
    "", "invalid", "sqlite:///test.db", "postgresql://localhost/latest",
    "postgresql://localhost/app?application_name=test",
    "postgresql://localhost/app_test?dbname=app",
])
def test_reject_unsafe_test_database(url):
    with pytest.raises(pytest.UsageError):
        isolated_database_url(url, "unused")


def test_postgres_schema_is_private_to_suite():
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT current_schema()")).startswith("gptcraft_")
        assert conn.scalar(text("SELECT current_database()")).endswith("_test")
