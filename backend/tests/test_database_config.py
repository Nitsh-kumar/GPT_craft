import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.db.base import Base
from app.db.migrate import migrate
from app.db.models import AgentCheckpointBlob, Conversation, Message, Plans, User
from app.db.session import build_engine, engine
from tests.database import downgrade_conversations, isolated_database_url, postgres_only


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


@pytest.fixture
def older_sqlite_file(sqlite_file):
    """A file from a release that could give a deleted conversation's id to a new one."""
    migrate(sqlite_file)
    with sqlite_file.begin() as conn:
        conn.execute(User.__table__.insert().values(id=1, name="Al", email="al@example.com", plan_id=1))
        for number in (1, 2, 5):
            conn.execute(Conversation.__table__.insert().values(
                id=number, user_id=1, title=f"Chat {number}", thread_id=str(number)))
            conn.execute(Message.__table__.insert().values(conversation_id=number, role="user", content=f"m{number}"))
    downgrade_conversations(sqlite_file)
    with sqlite_file.begin() as conn:
        conn.execute(text("CREATE INDEX custom_title ON conversations (title)"))
    return sqlite_file


def snapshot(sqlite_engine):
    with sqlite_engine.connect() as conn:
        return {
            "rows": conn.execute(text(
                "SELECT id, user_id, title, created_at, updated_at FROM conversations ORDER BY id")).all(),
            "messages": conn.execute(text("SELECT * FROM messages ORDER BY id")).all(),
            "schema": conn.execute(text("SELECT type, name, sql FROM sqlite_master ORDER BY name")).all(),
        }


def test_older_sqlite_file_stops_reusing_ids_without_losing_anything(older_sqlite_file):
    before = snapshot(older_sqlite_file)
    migrate(older_sqlite_file)
    after = snapshot(older_sqlite_file)
    assert (after["rows"], after["messages"]) == (before["rows"], before["messages"])
    migrate(older_sqlite_file)
    assert snapshot(older_sqlite_file) == after

    schema = inspect(older_sqlite_file)
    assert {"custom_title", "ix_conversations_id"} <= {i["name"] for i in schema.get_indexes("conversations")}
    assert [f["referred_table"] for f in schema.get_foreign_keys("conversations")] == ["users"]
    for table in ("messages", "agent_approvals", "user_memories"):
        assert "conversations" in {f["referred_table"] for f in schema.get_foreign_keys(table)}
    with older_sqlite_file.connect() as conn:
        assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
        assert conn.scalar(text("PRAGMA foreign_keys")) == 1
        conn.execute(text("DELETE FROM messages WHERE conversation_id = 5"))
        conn.execute(text("DELETE FROM conversations WHERE id = 5"))
        new = conn.execute(Conversation.__table__.insert().values(user_id=1, title="New", thread_id="t"))
        assert new.inserted_primary_key[0] == 6
        with pytest.raises(IntegrityError):
            conn.execute(Conversation.__table__.insert().values(user_id=999, title="No such user", thread_id="u"))


def test_id_deleted_before_the_upgrade_is_not_reused_while_its_state_remains(older_sqlite_file):
    with older_sqlite_file.begin() as conn:
        conn.execute(AgentCheckpointBlob.__table__.insert().values(
            thread_id="9", checkpoint_ns="", channel="messages", version="1", blob_type="empty"))
    migrate(older_sqlite_file)
    with older_sqlite_file.begin() as conn:
        new = conn.execute(Conversation.__table__.insert().values(user_id=1, title="New", thread_id="t"))
        assert new.inserted_primary_key[0] == 10


def test_interrupted_sqlite_upgrade_changes_nothing_and_can_be_repeated(older_sqlite_file):
    before = snapshot(older_sqlite_file)
    with older_sqlite_file.begin() as conn:  # Makes the last step, the rename, fail.
        conn.execute(text("CREATE VIEW broken AS SELECT missing FROM conversations"))
    with pytest.raises(Exception, match="broken"):
        migrate(older_sqlite_file)
    with older_sqlite_file.begin() as conn:
        assert conn.scalar(text("PRAGMA foreign_keys")) == 1
        conn.execute(text("DROP VIEW broken"))
    assert snapshot(older_sqlite_file) == before
    migrate(older_sqlite_file)
    assert snapshot(older_sqlite_file)["rows"] == before["rows"]


def test_upgrade_remembers_ids_already_used_by_a_file_that_counts_them(sqlite_file):
    migrate(sqlite_file)
    with sqlite_file.begin() as conn:
        conn.execute(User.__table__.insert().values(id=1, name="Al", email="al@example.com", plan_id=1))
        conn.execute(Conversation.__table__.insert().values(id=7, user_id=1, title="Old", thread_id="7"))
        conn.execute(text("DELETE FROM conversations"))
        conn.execute(text("DROP INDEX ix_conversations_thread_id"))
        create = conn.scalar(text("SELECT sql FROM sqlite_master WHERE name = 'conversations'"))
        assert "AUTOINCREMENT" in create
        conn.execute(text("ALTER TABLE conversations DROP COLUMN thread_id"))
    migrate(sqlite_file)
    with sqlite_file.begin() as conn:
        new = conn.execute(Conversation.__table__.insert().values(user_id=1, title="New", thread_id="t"))
        assert new.inserted_primary_key[0] == 8


@pytest.mark.parametrize("state", ["new", "older"])
def test_simultaneous_sqlite_migrations_wait_for_each_other(tmp_path, monkeypatch, state, request):
    path = tmp_path / "app.db"
    if state == "older":
        request.getfixturevalue("older_sqlite_file").dispose()
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{path.as_posix()}")
    processes = [
        subprocess.Popen([sys.executable, "-m", "app.db.migrate"], cwd=Path(__file__).parents[1],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for _ in range(5)
    ]
    outputs = [process.communicate(timeout=60)[0] for process in processes]
    assert [process.returncode for process in processes] == [0] * 5, outputs
    assert not any("Failed" in output for output in outputs)
    with build_engine(f"sqlite:///{path.as_posix()}").connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM plans")) == 3
        assert conn.scalar(text("SELECT count(*) FROM conversations")) == (3 if state == "older" else 0)
