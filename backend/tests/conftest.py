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
    "GOOGLE_CLIENT_ID": "test-client",
    "GOOGLE_CLIENT_SECRET": "test-client-secret",
}

import shutil
from contextlib import contextmanager

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.db import get_engine
from app.main import app
from app.models import Base
from app.worker import celery_app

PASSWORD = "correct horse battery"


@pytest.fixture(scope="session")
def alembic_config() -> Config:
    return Config(Path(__file__).parents[1] / "alembic.ini")


@pytest.fixture(scope="session", autouse=True)
def database(alembic_config):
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
def clean_tables(database):
    yield
    # DELETE is much faster than TRUNCATE for a handful of rows.
    with get_engine().begin() as connection:
        for table in reversed(Base.metadata.sorted_tables):
            connection.execute(table.delete())


@pytest.fixture
def db():
    with Session(get_engine()) as session:
        yield session


@pytest.fixture
def make_client():
    """Each client has its own cookie jar, like a separate browser."""
    return lambda: TestClient(app, base_url="https://threadline.example.com")


@pytest.fixture
def client(make_client):
    return make_client()


@pytest.fixture
def register():
    def _register(client: TestClient, email: str = "ada@example.com", name: str = "Ada") -> dict:
        response = client.post(
            "/api/v1/auth/register", json={"email": email, "name": name, "password": PASSWORD}
        )
        assert response.status_code == 201, response.text
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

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


@contextmanager
def publishing():
    """Send tasks to the broker instead of running them inline."""
    celery_app.conf.task_always_eager = False
    try:
        yield
    finally:
        celery_app.conf.task_always_eager = True
