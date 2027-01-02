"""Ingestion through a real Redis broker and a separate worker process.

Needs TEST_REDIS_URL and a platform with fork, so in practice it runs in CI. The Redis
database it points to is erased.
"""

import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
import pytest
import redis
from sqlalchemy import select

from app import connectors
from app.indexing import BATCH_SIZE
from app.models import Chunk, Document
from app.worker import enqueue
from tests import files
from tests.conftest import publishing
from tests.fakes import FakeDrive

REDIS_URL = os.environ.get("TEST_REDIS_URL")
pytestmark = pytest.mark.skipif(
    not REDIS_URL or sys.platform == "win32", reason="needs TEST_REDIS_URL and fork"
)


@pytest.fixture(autouse=True)
def broker():
    client = redis.Redis.from_url(REDIS_URL)
    client.flushdb()
    with publishing():
        yield client
    client.flushdb()


@contextmanager
def running_worker(tmp_path, app="app.worker", **env):
    log = tmp_path / "worker.log"
    with log.open("wb") as output:
        process = subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", "celery", "-A", app, "worker", "-c", "2", "-l", "info"],
            cwd=Path(__file__).parents[1],
            env=os.environ | {"TASKS_EAGER": "false"} | env,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            yield log
        finally:
            process.terminate()
            try:
                process.wait(20)
            except subprocess.TimeoutExpired:
                process.kill()
            print(log.read_text())  # shown by pytest if the test fails


def upload(client, url, name="notes.txt", data=b"hello"):
    response = client.post(url, params={"filename": name}, content=data)
    assert response.status_code == 201, response.text
    return response.json()


def wait_for(client, url, document_id, *statuses, seconds=40):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        body = client.get(f"{url}/{document_id}").json()
        if body["status"] in statuses:
            return body
        time.sleep(0.2)
    raise AssertionError(f"still {body['status']} after {seconds}s")


def test_queued_uploads_wait_for_a_worker(ada, url, tmp_path):
    pdf = upload(ada, url, "a.pdf", files.pdf("Hello"))
    scan = upload(ada, url, "scan.pdf", files.pdf(""))
    assert pdf["status"] == scan["status"] == "queued"
    with running_worker(tmp_path):
        assert wait_for(ada, url, pdf["id"], "ready", "failed")["status"] == "ready"
        assert wait_for(ada, url, scan["id"], "ready", "failed")["status"] == "failed"


def test_transient_failure_is_retried_through_the_broker(ada, url, tmp_path, db):
    document_id = upload(ada, url)["id"]
    (stored,) = Path(os.environ["STORAGE_DIR"]).rglob(document_id)
    hidden = stored.rename(tmp_path / "hidden")
    with running_worker(tmp_path) as log:
        deadline = time.monotonic() + 40
        while "Retry in" not in log.read_text() and time.monotonic() < deadline:
            time.sleep(0.05)
        hidden.rename(stored)
        assert wait_for(ada, url, document_id, "ready", "failed")["status"] == "ready"
    assert db.scalar(select(Document.attempts)) > 1


def test_task_survives_a_killed_worker_process(ada, url, tmp_path, db):
    document_id = upload(ada, url)["id"]
    marker = tmp_path / "crashed"
    with running_worker(tmp_path, "tests.crashing_worker", CRASH_MARKER=str(marker)):
        assert wait_for(ada, url, document_id, "ready", "failed")["status"] == "ready"
    assert marker.exists()
    assert db.scalar(select(Document.attempts)) == 2


def test_duplicate_deliveries_are_harmless(ada, url, tmp_path, broker, db):
    document_id = upload(ada, url)["id"]
    for _ in range(5):
        assert enqueue(UUID(document_id))
    assert broker.llen("celery") == 6
    with running_worker(tmp_path) as log:
        deadline = time.monotonic() + 40
        while log.read_text().count("succeeded in") < 6 and time.monotonic() < deadline:
            time.sleep(0.2)
        assert log.read_text().count("succeeded in") == 6
    row = db.execute(select(Document.status, Document.extracted_text, Document.attempts)).one()
    assert tuple(row) == ("ready", "hello", 1)


def test_indexing_resumes_after_a_killed_worker_process(ada, url, tmp_path, db):
    text = "\n\n".join(" ".join([f"topic{n}"] * 45) for n in range(BATCH_SIZE * 2 + 4))
    document_id = upload(ada, url, data=text.encode())["id"]
    marker = tmp_path / "crashed"
    env = {"CRASH_MARKER": str(marker), "CRASH_AFTER": "1"}
    with running_worker(tmp_path, "tests.crashing_worker", **env):
        assert wait_for(ada, url, document_id, "ready", "failed")["status"] == "ready"
    assert marker.exists()
    positions = db.scalars(select(Chunk.position).order_by(Chunk.position)).all()
    assert positions == list(range(len(positions)))
    assert len(positions) > BATCH_SIZE * 2

    search = url.replace("/documents", "/search")
    results = ada.post(search, json={"query": "topic7"}).json()["results"]
    assert "topic7 " in results[0]["excerpt"]


def test_a_connector_synchronizes_on_the_worker_and_waits_out_limits(
    ada, workspace_id, url, tmp_path, monkeypatch
):
    monkeypatch.setattr(connectors, "transport", httpx.MockTransport(FakeDrive()))
    sources = f"/api/v1/workspaces/{workspace_id}/connectors"
    started = ada.post(f"{sources}/google_drive").json()["authorize_url"]
    ada.get(
        "/api/v1/connectors/google_drive/callback",
        params={"code": "c", "state": parse_qs(urlsplit(started).query)["state"][0]},
        follow_redirects=False,
    )
    connection = ada.get(sources).json()["connections"][0]["id"]
    chosen = ada.put(f"{sources}/{connection}/selection", json={"ids": ["shared"]})
    assert chosen.status_code == 204, chosen.text
    assert ada.get(url).json()["total"] == 0  # queued, and no worker yet

    with running_worker(tmp_path, "tests.connector_worker") as log:
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            items = ada.get(url).json()["items"]
            if items and items[0]["status"] == "ready":
                break
            time.sleep(0.2)
        assert [(item["filename"], item["status"]) for item in items] == [("Plan.md", "ready")]
        assert "Retry in" in log.read_text()
    assert ada.get(sources).json()["connections"][0]["error"] is None
