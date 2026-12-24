"""Explicit, repeatable pre-deploy schema creation and legacy quota import.

Run with application traffic stopped: python -m app.db.migrate
No quota is reset on subsequent runs. Legacy tables are retained for rollback.
"""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, time, timedelta
from uuid import uuid4

from sqlalchemy import DDL, String, cast, delete, exists, func, inspect, or_, select, text, update
from sqlalchemy.schema import CreateIndex, CreateTable
from app.ai.llm import PLAN_QUOTAS
from app.db.base import Base
from app.db.models import (
    AgentApproval,
    AgentCheckpoint,
    AgentCheckpointBlob,
    AgentCheckpointWrite,
    Conversation,
    DailyQuota,
    GenerationDetails,
    Message,
    OAuthAccount,
    Plans,
    QuotaReservation,
    User,
    UserDailyLimit,
    UserMemory,
    UserPreferences,
)
from app.db.crud_chat import RETIRED_BY_UPGRADE
from app.db.crud_token import insert_once, utc_now
from app.db.session import engine, SessionLocal

RLS_PROTECTED_MODELS = (
    Plans,
    User,
    OAuthAccount,
    UserDailyLimit,
    Conversation,
    Message,
    DailyQuota,
    QuotaReservation,
    GenerationDetails,
    UserPreferences,
    UserMemory,
    AgentApproval,
    AgentCheckpoint,
    AgentCheckpointBlob,
    AgentCheckpointWrite,
)


def rls_enable_statements(dialect) -> list[str]:
    """Build idempotent PostgreSQL ALTER TABLE statements enabling RLS without policies."""
    preparer = dialect.identifier_preparer
    return [
        f'ALTER TABLE {preparer.format_table(model.__table__)} ENABLE ROW LEVEL SECURITY'
        for model in RLS_PROTECTED_MODELS
    ]


MIGRATION_WAIT_SECONDS = 60


@contextmanager
def _one_migration_at_a_time(bind):
    """Make simultaneous migrations of one SQLite file take turns.

    The lock is held on an empty file beside the database, because switching a new
    database to WAL cannot wait. The system releases it if the process dies.
    """
    if bind.dialect.name != "sqlite":
        yield
        return
    lock = sqlite3.connect(
        f"{bind.url.database}-migrate", timeout=MIGRATION_WAIT_SECONDS, isolation_level=None)
    try:
        lock.execute("BEGIN EXCLUSIVE")
        yield
    finally:
        lock.close()


def _discard_unverified_agent_state(bind) -> None:
    """Give older conversations fresh agent state and delete state nobody owns.

    Older releases kept state under the conversation id, which could pass from a deleted
    conversation to a new one, so the state may hold text from both. It is not carried
    over. The next turn rebuilds the context from the conversation's stored messages.
    """
    with bind.begin() as conn:
        older = list(conn.scalars(select(Conversation.id).where(or_(
            Conversation.thread_id.is_(None),
            Conversation.thread_id == cast(Conversation.id, String),
        ))))
        for conversation_id in older:
            conn.execute(update(AgentApproval).where(
                AgentApproval.conversation_id == conversation_id, AgentApproval.status == "pending",
            ).values(status=RETIRED_BY_UPGRADE))
            conn.execute(update(Conversation).where(Conversation.id == conversation_id).values(
                thread_id=uuid4().hex, updated_at=Conversation.updated_at))
        for model in (AgentCheckpointWrite, AgentCheckpointBlob, AgentCheckpoint):
            conn.execute(delete(model).where(
                ~exists().where(Conversation.thread_id == model.thread_id)))


def _upgrade_postgres_conversations(bind) -> None:
    with bind.begin() as conn:
        conn.execute(text("ALTER TABLE conversations ADD COLUMN IF NOT EXISTS thread_id VARCHAR"))
        for index in Conversation.__table__.indexes:
            conn.execute(CreateIndex(index, if_not_exists=True))


def _rebuild_sqlite_conversations(cursor, dialect) -> None:
    """Copy conversations into a table that never reuses ids. Runs inside a transaction."""
    old_columns = [row[1] for row in cursor.execute("PRAGMA table_info(conversations)").fetchall()]
    unknown = set(old_columns) - set(Conversation.__table__.columns.keys())
    if unknown:
        raise RuntimeError(f"conversations has unexpected columns: {', '.join(sorted(unknown))}")
    dependents = cursor.execute(
        "SELECT sql FROM sqlite_master WHERE tbl_name = 'conversations' "
        "AND type IN ('index', 'trigger') AND sql IS NOT NULL").fetchall()
    violations = set(cursor.execute("PRAGMA foreign_key_check").fetchall())
    rows = cursor.execute("SELECT count(*) FROM conversations").fetchone()
    # State left by a conversation deleted earlier also marks its id as used.
    used = [n for (n,) in cursor.execute("SELECT id FROM conversations").fetchall()]
    for model in (AgentCheckpoint, AgentCheckpointBlob, AgentCheckpointWrite):
        threads = cursor.execute(f"SELECT DISTINCT thread_id FROM {model.__tablename__}").fetchall()
        used += [int(t) for (t,) in threads if t.isascii() and t.isdigit() and len(t) < 18]

    create = str(CreateTable(Conversation.__table__).compile(dialect=dialect))
    cursor.execute(create.replace("CREATE TABLE conversations", "CREATE TABLE conversations_new", 1))
    names = ", ".join(old_columns)
    cursor.execute(f"INSERT INTO conversations_new ({names}) SELECT {names} FROM conversations")
    used += [n for (n,) in cursor.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = 'conversations'").fetchall()]
    cursor.execute("DROP TABLE conversations")
    cursor.execute("ALTER TABLE conversations_new RENAME TO conversations")
    for (sql,) in dependents:
        cursor.execute(sql)
    cursor.execute("DELETE FROM sqlite_sequence WHERE name IN ('conversations', 'conversations_new')")
    cursor.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('conversations', ?)", (max(used, default=0),))
    if (cursor.execute("SELECT count(*) FROM conversations").fetchone() != rows
            or set(cursor.execute("PRAGMA foreign_key_check").fetchall()) != violations):
        raise RuntimeError("conversations could not be copied completely")


def _upgrade_sqlite_conversations(bind) -> None:
    """Follow SQLite's documented table rebuild: all of it is applied, or none of it."""
    connection = bind.raw_connection()
    try:
        # Take over transaction control: the driver would otherwise start its own, and
        # foreign keys can only be switched off outside a transaction.
        connection.driver_connection.isolation_level = None
        cursor = connection.driver_connection.cursor()
        cursor.execute("PRAGMA foreign_keys = OFF")
        cursor.execute("BEGIN IMMEDIATE")
        try:
            sql = cursor.execute("SELECT sql FROM sqlite_master WHERE name = 'conversations'").fetchone()[0]
            columns = {row[1] for row in cursor.execute("PRAGMA table_info(conversations)").fetchall()}
            if "AUTOINCREMENT" not in sql.upper() or "thread_id" not in columns:
                _rebuild_sqlite_conversations(cursor, bind.dialect)
            for index in Conversation.__table__.indexes:
                cursor.execute(str(CreateIndex(index, if_not_exists=True).compile(dialect=bind.dialect)))
            cursor.execute("COMMIT")
        except BaseException:
            if connection.driver_connection.in_transaction:
                cursor.execute("ROLLBACK")
            raise
    finally:
        connection.invalidate()  # Never return a connection without foreign keys to the pool.


def migrate(bind=engine):
    with _one_migration_at_a_time(bind):
        _migrate(bind)


def _migrate(bind):
    Base.metadata.create_all(bind)
    inspector = inspect(bind)
    approval_columns = {col["name"] for col in inspector.get_columns("agent_approvals")}
    if "model_used" not in approval_columns:
        with bind.begin() as conn:
            conn.execute(text("ALTER TABLE agent_approvals ADD COLUMN model_used VARCHAR"))
    outcome_columns = {"outcome": "VARCHAR", "result": "TEXT", "run_parameters": "TEXT",
                       "tool_call_id": "VARCHAR", "message_id": "INTEGER"}
    with bind.begin() as conn:
        for name, kind in outcome_columns.items():
            if name not in approval_columns:
                conn.execute(text(f"ALTER TABLE agent_approvals ADD COLUMN {name} {kind}"))
        if "outcome" not in approval_columns:
            # Older releases did not record whether an approved action finished.
            conn.execute(update(AgentApproval).where(AgentApproval.status.in_(("approve", "modify")))
                         .values(outcome="unknown", updated_at=AgentApproval.updated_at))
    if bind.dialect.name == "postgresql":
        _upgrade_postgres_conversations(bind)
    else:
        _upgrade_sqlite_conversations(bind)
    _discard_unverified_agent_state(bind)
    with SessionLocal(bind=bind) as db:
        if bind.dialect.name == "postgresql":  # SQLite has no roles or row security.
            # These tables are internal to the privileged backend, never browser
            # Data API resources. Owners bypass RLS; public roles get no policies.
            for stmt in rls_enable_statements(bind.dialect):
                db.execute(DDL(stmt))
        # Include users without legacy daily rows: deleted/absent quota rows must
        # not erase request usage still evidenced by conversation history.
        today = utc_now().date()
        legacy = db.execute(select(UserDailyLimit.user_id, UserDailyLimit.date,
                                   func.min(UserDailyLimit.daily_limit))
                            .group_by(UserDailyLimit.user_id, UserDailyLimit.date)).all()
        imported = {(user_id, day): max(0, remaining) for user_id, day, remaining in legacy}
        for user_id, plan in db.execute(select(User.id, Plans.name).join(Plans, User.plan_id == Plans.id)):
            imported.setdefault((user_id, today), PLAN_QUOTAS.get(plan, PLAN_QUOTAS['free'])['tokens'])
        for (user_id, day), remaining in imported.items():
            if db.get(User, user_id) is None:
                continue
            start = datetime.combine(day, time.min)
            used = db.scalar(select(func.count(Message.id)).join(Conversation)
                             .where(Conversation.user_id == user_id, Message.role == 'user',
                                    Message.created_at >= start,
                                    Message.created_at < start + timedelta(days=1)))
            insert_once(db, DailyQuota, dict(user_id=user_id, date=day, tokens_remaining=remaining,
                        requests_used=used, burst_window=0, burst_count=0), ['user_id', 'date'])
        db.commit()
    from app.main import seed_default_plan
    seed_default_plan(bind)
    print('Schema and legacy quota import complete. Existing reservations/quotas preserved.')


if __name__ == '__main__':
    migrate()
