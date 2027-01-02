import os
import tempfile
from pathlib import Path

# Settings are read from the environment on import, so this precedes the app imports.
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://threadline:threadline@localhost:5433/threadline_test"
)
if not TEST_DATABASE_URL.endswith("_test"):
    raise RuntimeError("Tests erase their database; its name must end in _test")
os.environ |= {
    "DATABASE_URL": TEST_DATABASE_URL,
    "JWT_SECRET": "test-secret-that-is-at-least-32-characters",
    "PUBLIC_URL": "https://threadline.example.com",
    "TASKS_EAGER": "true",
    # Only test_worker.py talks to this; everything else runs tasks inline.
    "REDIS_URL": os.environ.get("TEST_REDIS_URL", "redis://localhost:1/0"),
    "STORAGE_BACKEND": "local",
    "STORAGE_DIR": tempfile.mkdtemp(prefix="threadline-test-"),
    "TASK_RETRY_SECONDS": "1",
    "MAX_UPLOAD_MB": "1",
    "EMBEDDING_PROVIDER": "mock",
    "EMBEDDING_DIMENSIONS": "768",
    "CHUNK_CHARACTERS": "400",
    "CHUNK_OVERLAP": "50",
    "GENERATION_PROVIDER": "mock",
    "ANSWERS_PER_MINUTE": "50",
    "GOOGLE_CLIENT_ID": "test-client",
    "GOOGLE_CLIENT_SECRET": "test-client-secret",
    "EMAIL_BACKEND": "memory",
    "CONNECTOR_ENCRYPTION_KEYS": "dGVzdC1rZXktdGVzdC1rZXktdGVzdC1rZXktdGVzdC0=",
    "GOOGLE_DRIVE_CLIENT_ID": "drive-client",
    "GOOGLE_DRIVE_CLIENT_SECRET": "drive-secret",
    "SLACK_CLIENT_ID": "slack-client",
    "SLACK_CLIENT_SECRET": "slack-secret",
    "NOTION_CLIENT_ID": "notion-client",
    "NOTION_CLIENT_SECRET": "notion-secret",
}

import re
import shutil
from contextlib import contextmanager

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app import ingestion, limits, mail
from app.db import get_engine
from app.main import app
from app.models import Base
from app.worker import celery_app

PASSWORD = "correct horse battery"


@pytest.fixture(scope="session")
def alembic_config() -> Config:
    return Config(Path(__file__).parents[1] / "alembic.ini")


@pytest.fixture(scope="session")
def database(alembic_config):
    """Needs PostgreSQL with pgvector. Tests that do not use this fixture run without either."""
    url = get_engine().url
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
        connection.execute(text(f'CREATE DATABASE "{url.database}"'))
        # Deliberately not UTC, so code that assumes the server zone is UTC fails here.
        connection.execute(
            text(f"ALTER DATABASE \"{url.database}\" SET timezone TO 'Asia/Kolkata'")
        )
    admin.dispose()
    command.upgrade(alembic_config, "head")
    yield
    get_engine().dispose()
    shutil.rmtree(os.environ["STORAGE_DIR"], ignore_errors=True)


@pytest.fixture(autouse=True)
def clean_tables(request):
    yield
    if "database" not in request.fixturenames:
        return
    # DELETE is much faster than TRUNCATE for a handful of rows.
    with get_engine().begin() as connection:
        for table in reversed(Base.metadata.sorted_tables):
            connection.execute(table.delete())


@pytest.fixture(autouse=True)
def fresh_process_state():
    """Rate limits and sent mail belong to one test."""
    limits.get_limiter.cache_clear()
    mail.outbox.clear()


def emailed_token(address: str, path: str) -> str:
    """The secret in the latest link to `path` that was sent to an address."""
    for message in reversed(mail.outbox):
        found = re.search(rf"{path}#token=([\w-]+)", message.get_content())
        if message["To"] == address and found:
            return found[1]
    raise AssertionError(f"no {path} link was sent to {address}")


@pytest.fixture
def db(database):
    with Session(get_engine()) as session:
        yield session


@pytest.fixture
def make_client(database):
    """Each client has its own cookie jar, like a separate browser."""
    return lambda: TestClient(app, base_url="https://threadline.example.com")


@pytest.fixture
def client(make_client):
    return make_client()


@pytest.fixture
def register():
    def _register(
        client: TestClient, email: str = "ada@example.com", name: str = "Ada", verify: bool = True
    ) -> dict:
        response = client.post(
            "/api/v1/auth/register", json={"email": email, "name": name, "password": PASSWORD}
        )
        assert response.status_code == 201, response.text
        headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
        if verify:
            token = emailed_token(email.lower(), "/verify-email")
            confirmed = client.post(
                "/api/v1/auth/verify-email", json={"token": token}, headers=headers
            )
            assert confirmed.status_code == 200, confirmed.text
        return headers

    return _register


@pytest.fixture
def ada(client, register):
    client.headers.update(register(client))
    return client


@pytest.fixture
def workspace_id(ada):
    return ada.get("/api/v1/workspaces").json()[0]["id"]


@pytest.fixture
def url(workspace_id):
    return f"/api/v1/workspaces/{workspace_id}/documents"


@pytest.fixture
def lock_lost(monkeypatch):
    """Let runs of the same document overlap, as if their lock's connection had dropped."""

    @contextmanager
    def always(db, document_id):
        yield True

    monkeypatch.setattr(ingestion, "_exclusive", always)


@contextmanager
def publishing():
    """Send tasks to the broker instead of running them inline."""
    celery_app.conf.task_always_eager = False
    try:
        yield
    finally:
        celery_app.conf.task_always_eager = True
