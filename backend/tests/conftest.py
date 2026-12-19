"""Run offline provider tests in a fresh schema on a dedicated PostgreSQL database."""
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.schema import CreateSchema, DropSchema

from tests.database import isolated_database_url

_schema = f"gptcraft_{uuid4().hex}"
test_url = isolated_database_url(os.environ.get("GPTCRAFT_TEST_DATABASE_URL", ""), _schema)
os.environ.update(DATABASE_URL=test_url, SECRET_KEY="offline-test-secret", GROQ_API_KEY="",
                  SUPABASE_URL="", SUPABASE_JWT_SECRET="", SUPABASE_ANON_KEY="",
                  GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="", LANGSMITH_TRACING="false",
                  LANGCHAIN_TRACING_V2="false")

from app.core.config import get_settings
from app.db.base import Base
from app.db.session import engine

from app.main import app, seed_default_plan
from fastapi.testclient import TestClient


@pytest.fixture(scope="session")
def isolated_schema():
    # Create the schema before the application engine discovers its default schema.
    admin = create_engine(engine.url)
    try:
        with admin.begin() as conn:
            if conn.scalar(text("SELECT current_database()")) != admin.url.database:
                raise pytest.UsageError("Unexpected PostgreSQL test database")
            conn.execute(CreateSchema(_schema))
        try:
            with engine.connect() as conn:
                if conn.scalar(text("SELECT current_schema()")) != _schema:
                    raise pytest.UsageError("Unexpected PostgreSQL test schema")
            yield
        finally:
            engine.dispose()
            with admin.begin() as conn:
                conn.execute(DropSchema(_schema, cascade=True))
    finally:
        admin.dispose()


@pytest.fixture(autouse=True)
def reset_database(monkeypatch, isolated_schema):
    monkeypatch.setenv("GPTCRAFT_SINGLE_OPERATOR", "true")
    for key in ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()
    Base.metadata.create_all(engine)
    seed_default_plan()
    yield
    Base.metadata.drop_all(engine)


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def registered(client):
    def register(email="alice@example.com"):
        response = client.post("/auth/register", json={"name": "Alice", "email": email,
                                                       "password": "password123"})
        assert response.status_code == 201
        data = response.json()
        headers = {"Authorization": f"Bearer {data['accessToken']}"}
        assert client.get("/chat/quota", headers=headers).status_code == 200
        return data, headers
    return register


@pytest.fixture
def provider(monkeypatch):
    import importlib
    from tests.fakes import ProviderFake
    fake = ProviderFake()
    monkeypatch.setattr(importlib.import_module("app.ai.graph.agent"), "get_llm", lambda **kwargs: fake)
    return fake


@pytest.fixture
def agent_provider(monkeypatch):
    import importlib
    from tests.fakes import AgentToolFake
    state = {"failure": None}

    def factory(**kwargs):
        return AgentToolFake(
            mode=(kwargs.get("mode") or "standard").lower(),
            model_name=kwargs.get("model_id") or "openai/gpt-oss-20b",
            failure=state["failure"],
        )

    monkeypatch.setattr(importlib.import_module("app.ai.graph.agent"), "get_llm", factory)
    return state
