import pytest
from pydantic import ValidationError
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.db.base import Base
from app.db.migrate import migrate
from app.db.models import Conversation, Plans
from app.db.session import build_engine, engine
from tests.database import isolated_database_url, postgres_only


def test_database_required_even_in_debug(monkeypatch):
    monkeypatch.delenv("DATABASE_URL")
    with pytest.raises(ValidationError, match="database_url"):
        Settings(_env_file=None, debug=True)


@pytest.mark.parametrize("url", [
    "sqlite://", "sqlite:///:memory:", "sqlite:///file:x?mode=memory&uri=true",
    "mysql://localhost/db", "postgresql://host", "",
])
def test_reject_invalid_database(url):
    with pytest.raises(ValidationError, match="SQLite"):
        Settings(_env_file=None, database_url=url)


@pytest.mark.parametrize("url", ["sqlite:///./app.db", "sqlite:////var/lib/app.db", "sqlite+pysqlite:///app.db"])
def test_sqlite_file_url_is_kept_as_written(url):
    assert Settings(_env_file=None, database_url=url).database_url == url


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


@postgres_only
def test_postgres_schema_is_private_to_suite():
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT current_schema()")).startswith("gptcraft_")
        assert conn.scalar(text("SELECT current_database()")).endswith("_test")


def test_sqlite_test_file_is_private_to_suite():
    url = isolated_database_url("sqlite:///data/app_test.db", "run1")
    assert url.endswith("app_test-run1.db")


@pytest.fixture
def sqlite_file(tmp_path):
    file_engine = build_engine(f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
    yield file_engine
    file_engine.dispose()


def test_every_sqlite_connection_is_configured(sqlite_file):
    with sqlite_file.connect() as one, sqlite_file.connect() as two:
        for conn in (one, two):
            assert conn.scalar(text("PRAGMA foreign_keys")) == 1
            assert conn.scalar(text("PRAGMA journal_mode")) == "wal"
            assert conn.scalar(text("PRAGMA busy_timeout")) >= 5000


def test_sqlite_enforces_foreign_keys(sqlite_file):
    Base.metadata.create_all(sqlite_file)
    with pytest.raises(IntegrityError), sqlite_file.begin() as conn:
        conn.execute(Conversation.__table__.insert().values(user_id=999, title="No such user"))


def test_sqlite_migration_creates_and_upgrades_a_file(sqlite_file):
    migrate(sqlite_file)
    with sqlite_file.begin() as conn:
        conn.execute(text("ALTER TABLE agent_approvals DROP COLUMN model_used"))
        conn.execute(Plans.__table__.update().where(Plans.id == 1).values(description="Edited"))
    migrate(sqlite_file)
    assert "model_used" in {c["name"] for c in inspect(sqlite_file).get_columns("agent_approvals")}
    with sqlite_file.connect() as conn:
        assert conn.scalar(Plans.__table__.select().with_only_columns(Plans.description).where(Plans.id == 1)) == "Edited"
