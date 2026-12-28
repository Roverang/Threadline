import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import ingestion, storage
from app.db import get_engine
from app.models import Document, Membership, User
from app.routers import documents
from app.storage import StorageError
from tests import files
from tests.conftest import publishing

STORED = Path(os.environ["STORAGE_DIR"])


@pytest.fixture
def bob(make_client, register):
    client = make_client()
    client.headers.update(register(client, email="bob@example.com", name="Bob"))
    return client


@pytest.fixture
def add_bob(bob, workspace_id, db):
    """Make Bob a plain member of Ada's workspace."""
    bob_id = db.scalar(select(User.id).where(User.email == "bob@example.com"))
    db.add(Membership(workspace_id=UUID(workspace_id), user_id=bob_id, role="member"))
    db.commit()
    return bob


@pytest.fixture
def not_run(monkeypatch):
    """Accept tasks without running them, as when no worker is up."""
    queued = []
    monkeypatch.setattr(documents, "enqueue", lambda id: queued.append(id) or True)
    return queued


def upload(client, url, name="notes.txt", data=b"hello"):
    return client.post(url, params={"filename": name}, content=data)


def stored_files():
    return [path for path in STORED.rglob("*") if path.is_file()]


@pytest.fixture(autouse=True)
def empty_storage():
    yield
    for path in stored_files():
        path.unlink()


@pytest.mark.parametrize(
    ("name", "data", "kind"),
    [
        ("report.PDF", files.pdf("Quarterly results"), "pdf"),
        ("report.docx", files.word("Quarterly results"), "docx"),
        ("report.markdown", b"# Quarterly results", "md"),
        ("report.txt", b"Quarterly results", "txt"),
    ],
)
def test_supported_files_become_ready(ada, url, db, name, data, kind):
    response = upload(ada, url, name, data)
    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["status"], body["kind"], body["filename"]) == ("ready", kind, name)
    assert (body["error"], body["size_bytes"], body["can_retry"]) == (None, len(data), False)
    assert "Quarterly results" in db.scalar(select(Document.extracted_text))
    assert ada.get(f"{url}/{body['id']}").json() == body


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("empty.txt", b""),
        ("virus.exe", b"MZ"),
        ("fake.pdf", b"not a pdf"),
        ("fake.docx", b"not a zip"),
        ("latin.txt", "café".encode("latin-1")),
        ("..", b"x"),
    ],
)
def test_invalid_files_leave_nothing_behind(ada, url, name, data):
    assert upload(ada, url, name, data).status_code == 422
    assert ada.get(url).json()["total"] == 0
    assert stored_files() == []


def test_size_limit(ada, url):
    limit = 1024 * 1024
    assert upload(ada, url, data=b"x" * limit).status_code == 201
    assert upload(ada, url, data=b"x" * (limit + 1)).status_code == 413

    def undeclared():  # chunked, so there is no Content-Length to check up front
        for _ in range(limit // 65536 + 1):
            yield b"y" * 65536

    assert upload(ada, url, data=undeclared()).status_code == 413
    assert ada.get(url).json()["total"] == 1


def test_client_names_never_reach_the_filesystem(ada, url, workspace_id):
    body = upload(ada, url, "../../../escape.txt").json()
    assert body["filename"] == "escape.txt"
    assert stored_files() == [STORED / workspace_id / body["id"]]


def test_duplicates_are_rejected_by_content(ada, url):
    upload(ada, url, "original.txt", b"same")
    again = upload(ada, url, "renamed.txt", b"same")
    assert again.status_code == 409
    assert "original.txt" in again.json()["detail"]
    assert upload(ada, url, "original.txt", b"different").status_code == 201
    assert len(stored_files()) == 2


def test_simultaneous_duplicates(ada, url, monkeypatch):
    """Both requests pass the first check; the database constraint stops the second."""
    upload(ada, url, "original.txt", b"same")
    real, calls = documents._duplicate, []

    def miss_first(*args):
        calls.append(args)
        return None if len(calls) == 1 else real(*args)

    monkeypatch.setattr(documents, "_duplicate", miss_first)
    assert upload(ada, url, "racer.txt", b"same").status_code == 409
    assert len(calls) == 2
    assert len(stored_files()) == 1


def test_same_file_in_two_workspaces(ada, url, bob):
    theirs = bob.get("/api/v1/workspaces").json()[0]["id"]
    assert upload(ada, url).status_code == 201
    assert upload(bob, f"/api/v1/workspaces/{theirs}/documents").status_code == 201


def test_listing_is_paged_newest_first(ada, url):
    for number in range(3):
        upload(ada, url, f"{number}.txt", str(number).encode())
    page = ada.get(url, params={"limit": 2}).json()
    assert page["total"] == 3
    assert [item["filename"] for item in page["items"]] == ["2.txt", "1.txt"]
    rest = ada.get(url, params={"limit": 2, "offset": 2}).json()
    assert [item["filename"] for item in rest["items"]] == ["0.txt"]
    assert ada.get(url, params={"limit": 101}).status_code == 422


def test_outsiders_cannot_reach_documents(ada, url, bob, make_client):
    document_id = upload(ada, url).json()["id"]
    one = f"{url}/{document_id}"
    for client, expected in ((bob, 404), (make_client(), 401)):
        assert upload(client, url, data=b"intruder").status_code == expected
        assert client.get(url).status_code == expected
        assert client.get(one).status_code == expected
        assert client.post(f"{one}/retry").status_code == expected
        assert client.delete(one).status_code == expected
    assert ada.get(url).json()["total"] == 1
    assert len(stored_files()) == 1


def test_documents_cannot_be_reached_through_another_workspace(ada, url, bob):
    """Bob is authorized for the workspace in the path, but the document is not in it."""
    document_id = upload(ada, url).json()["id"]
    theirs = bob.get("/api/v1/workspaces").json()[0]["id"]
    one = f"/api/v1/workspaces/{theirs}/documents/{document_id}"
    assert bob.get(one).status_code == 404
    assert bob.post(f"{one}/retry").status_code == 404
    assert bob.delete(one).status_code == 404
    assert ada.get(f"{url}/{document_id}").status_code == 200


def test_delete_removes_row_and_file(ada, url):
    document_id = upload(ada, url).json()["id"]
    assert ada.delete(f"{url}/{document_id}").status_code == 204
    assert ada.get(f"{url}/{document_id}").status_code == 404
    assert stored_files() == []
    assert upload(ada, url).status_code == 201  # no longer a duplicate


def test_members_delete_only_their_own(ada, url, add_bob):
    adas = upload(ada, url, data=b"ada").json()["id"]
    bobs = upload(add_bob, url, data=b"bob").json()["id"]
    assert add_bob.get(f"{url}/{adas}").json()["can_delete"] is False
    assert add_bob.delete(f"{url}/{adas}").status_code == 403
    assert add_bob.delete(f"{url}/{bobs}").status_code == 204
    assert ada.delete(f"{url}/{adas}").status_code == 204


def test_failed_file_deletion_keeps_the_document(ada, url, monkeypatch):
    document_id = upload(ada, url).json()["id"]

    def refuse(self, key):
        raise StorageError

    monkeypatch.setattr(storage.LocalStorage, "delete", refuse)
    assert ada.delete(f"{url}/{document_id}").status_code == 503
    assert ada.get(f"{url}/{document_id}").status_code == 200


def test_unreadable_document_fails_without_retries(ada, url, db):
    body = upload(ada, url, "scan.pdf", files.pdf("")).json()
    assert (body["status"], body["can_retry"]) == ("failed", True)
    assert "No text was found" in body["error"]
    assert db.scalar(select(Document.attempts)) == 1


def fail_opens(monkeypatch, times):
    real, calls = storage.LocalStorage.open, []

    def flaky(self, key):
        calls.append(key)
        if len(calls) <= times:
            raise StorageError("unavailable")
        return real(self, key)

    monkeypatch.setattr(storage.LocalStorage, "open", flaky)
    return calls


def test_transient_failures_are_retried(ada, url, monkeypatch):
    calls = fail_opens(monkeypatch, times=2)
    assert upload(ada, url).json()["status"] == "ready"
    assert len(calls) == 3


def test_retries_are_limited_then_the_user_can_retry(ada, url, monkeypatch):
    calls = fail_opens(monkeypatch, times=ingestion.MAX_ATTEMPTS)
    body = upload(ada, url).json()
    assert (body["status"], body["can_retry"]) == ("failed", True)
    assert "unavailable" not in body["error"]  # internals stay in the log
    assert len(calls) == ingestion.MAX_ATTEMPTS

    retried = ada.post(f"{url}/{body['id']}/retry").json()
    assert (retried["status"], retried["error"]) == ("ready", None)
    assert ada.post(f"{url}/{body['id']}/retry").status_code == 409


def test_time_limit_is_a_failure(ada, url, monkeypatch):
    def slow(kind, file):
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(ingestion, "extract", slow)
    body = upload(ada, url).json()
    assert body["status"] == "failed"
    assert "too long" in body["error"]


@pytest.mark.skipif("TEST_REDIS_URL" in os.environ, reason="a broker is reachable")
def test_unreachable_broker_is_reported(ada, url):
    started = time.monotonic()
    with publishing():
        body = upload(ada, url).json()
    assert time.monotonic() - started < 20
    assert (body["status"], body["can_retry"]) == ("failed", True)

    assert ada.post(f"{url}/{body['id']}/retry").json()["status"] == "ready"


def test_stuck_documents_can_be_retried(ada, url, db, not_run):
    body = upload(ada, url).json()
    assert (body["status"], body["can_retry"]) == ("queued", False)
    assert ada.post(f"{url}/{body['id']}/retry").status_code == 409

    db.execute(update(Document).values(updated_at=datetime.now(UTC) - timedelta(hours=1)))
    db.commit()
    assert ada.get(f"{url}/{body['id']}").json()["can_retry"] is True
    assert ada.post(f"{url}/{body['id']}/retry").json()["can_retry"] is False
    assert not_run == [UUID(body["id"])] * 2


def test_repeated_delivery_processes_once(ada, url, db, not_run):
    document_id = UUID(upload(ada, url).json()["id"])
    for _ in range(3):
        ingestion.process(db, document_id)
    assert db.scalar(select(Document.attempts)) == 1


def test_duplicate_waits_while_a_run_is_active(ada, url, db, not_run, monkeypatch):
    document_id = UUID(upload(ada, url).json()["id"])
    real = ingestion.extract

    def interrupted_by_duplicates(kind, file):
        for _ in range(ingestion.MAX_ATTEMPTS + 1):
            with Session(get_engine()) as other, pytest.raises(ingestion.RetryLater):
                ingestion.process(other, document_id)
        return real(kind, file)

    monkeypatch.setattr(ingestion, "extract", interrupted_by_duplicates)
    ingestion.process(db, document_id)
    row = db.execute(select(Document.status, Document.attempts)).one()
    assert tuple(row) == ("ready", 1)


def test_superseded_run_cannot_overwrite_the_result(ada, url, db, not_run, lock_lost, monkeypatch):
    document_id = UUID(upload(ada, url).json()["id"])
    runs = []

    def overlapping(kind, file):
        runs.append(kind)
        if len(runs) == 1:  # while the first run is busy, a second one starts and finishes
            ingestion.process(db, document_id)
            raise StorageError("the first run then fails")
        return "from the second run"

    monkeypatch.setattr(ingestion, "extract", overlapping)
    ingestion.process(db, document_id)
    row = db.execute(select(Document.status, Document.extracted_text)).one()
    assert tuple(row) == ("ready", "from the second run")


def test_file_that_kills_its_worker_is_given_up_on(ada, url, db, not_run):
    """Each delivery dies mid-run, so the document is left claimed and is delivered again."""
    document_id = UUID(upload(ada, url).json()["id"])
    for _ in range(ingestion.MAX_ATTEMPTS):
        assert ingestion._claim(db, document_id) is not None
    ingestion.process(db, document_id)
    assert ada.get(f"{url}/{document_id}").json()["status"] == "failed"


def test_deleted_while_processing(ada, url, db, not_run, monkeypatch):
    document_id = UUID(upload(ada, url).json()["id"])

    def delete_first(kind, file):
        file.close()
        assert ada.delete(f"{url}/{document_id}").status_code == 204
        return "text"

    monkeypatch.setattr(ingestion, "extract", delete_first)
    ingestion.process(db, document_id)
    ingestion.process(db, uuid4())  # never existed
    assert db.scalar(select(func.count()).select_from(Document)) == 0
