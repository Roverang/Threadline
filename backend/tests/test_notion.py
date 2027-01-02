"""Notion synchronization and the access it grants, against tests.fakes.FakeNotion."""

from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import select

from app import connectors
from app.models import Connection, Document
from app.storage import get_storage
from tests.fakes import FakeNotion, reply
from tests.test_google_drive import people  # noqa: F401 (the same three accounts)


@pytest.fixture
def notion(monkeypatch):
    fake = FakeNotion()
    fake.add("root", "Plans", "The Kestrel company will be acquired.")
    fake.add("child", "Budget Q1/Q2", "Nine million.", parent="root")
    fake.add("other", "Diary", "Private thoughts.")
    monkeypatch.setattr(connectors, "transport", httpx.MockTransport(fake))
    return fake


@pytest.fixture
def uma(people, notion):  # noqa: F811
    person = people["uma"]
    assert person.connect("notion").endswith("?connection=done")
    return person


def test_chosen_pages_and_those_below_them(uma, notion):
    assert {page["name"] for page in uma.client.get(uma.url("/resources")).json()} == {
        "Plans",
        "Budget Q1/Q2",
        "Diary",
    }
    uma.select("root")
    assert uma.names() == ["Budget Q1-Q2.md", "Plans.md"]


def test_only_the_person_connecting_may_read(people, uma):  # noqa: F811
    uma.select("root", "other")
    assert len(uma.names()) == 3
    for other in (people["ada"], people["bob"]):
        assert other.names() == []
        assert other.found("Kestrel acquired") == []


def test_edits_trash_and_unshared_pages(uma, notion, db):
    uma.select("root", "other")
    fetched = notion.calls["content"]
    uma.sync()
    assert notion.calls["content"] == fetched

    notion.markdown["root"] = "The Heron company instead."
    notion.pages["root"]["last_edited_time"] = "2027-01-02T00:00:00+00:00"
    notion.pages["child"]["in_trash"] = True
    del notion.pages["other"]  # no longer shared with the connection
    uma.sync()
    assert uma.names() == ["Plans.md"]
    with get_storage().open(db.scalar(select(Document)).storage_key) as file:
        assert b"Heron" in file.read()


def test_a_just_edited_page_is_compared_again(uma, notion):
    notion.pages["root"]["last_edited_time"] = datetime.now(UTC).isoformat()
    uma.select("root")
    notion.markdown["root"] = "Changed within the same minute."
    uma.sync()
    assert uma.found("changed minute")


def test_a_page_missing_from_search_is_not_deleted(uma, notion):
    uma.select("root")
    notion.unsearchable.add("root")
    uma.sync()
    assert "Plans.md" in uma.names()


def test_tokens_rotate(uma, notion, db):
    uma.select("root")
    stored = db.scalar(select(Connection.credentials))
    notion.valid = "expired"  # the next request is refused once
    uma.sync()
    assert uma.connection()["error"] is None and uma.connection()["status"] == "active"
    db.expire_all()
    assert db.scalar(select(Connection.credentials)) != stored


def test_revoked(uma, notion):
    uma.select("root")
    notion.refresh_revoked = True
    notion.valid = "expired"
    uma.sync()
    assert uma.connection()["status"] == "revoked"
    assert uma.names() == []


def test_a_blocked_request_is_not_retried(uma, notion):
    uma.select("root")
    body = {"code": "rate_limited",
            "additional_data": {"rate_limit_reason": "public_api_request_blocked"}}  # fmt: skip
    notion.fail(r"/search$", reply(body, 429))
    uma.sync()
    assert uma.connection()["syncing"] is False and "refused" in uma.connection()["error"]


def test_disconnecting(uma, notion, db):
    uma.select("root")
    assert uma.client.delete(uma.url()).status_code == 204
    assert notion.revoked == 1
    assert db.scalar(select(Document.id)) is None
