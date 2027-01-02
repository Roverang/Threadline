"""Slack synchronization and the access it grants, against tests.fakes.FakeSlack."""

import time
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select

from app import connectors, sync
from app.models import Document
from app.storage import get_storage
from app.worker import enqueue
from tests.fakes import FakeSlack, reply
from tests.test_google_drive import people  # noqa: F401 (the same three accounts)


@pytest.fixture
def slack(monkeypatch):
    fake = FakeSlack()
    fake.add_user("U1", "uma@example.com", real_name="Uma Flores")
    fake.add_user("U2", "bob@example.com", real_name="Bob Stone")
    fake.add_user("U3", "ada@example.com")
    fake.add_user("G1", "guest@example.com", is_restricted=True)
    monkeypatch.setattr(connectors, "transport", httpx.MockTransport(fake))
    return fake


@pytest.fixture
def uma(people, slack):  # noqa: F811
    person = people["uma"]
    assert person.connect("slack").endswith("?connection=done")
    return person


def text_of(db, name):
    document = db.scalar(select(Document).where(Document.filename.startswith(name)))
    with get_storage().open(document.storage_key) as file:
        return file.read().decode()


def month():
    return f"{datetime.now(UTC):%Y-%m}"


def test_asks_for_read_scopes_only(people, slack):  # noqa: F811
    uma = people["uma"]
    url = uma.client.post(f"{uma.workspace}/connectors/slack").json()["authorize_url"]
    scopes = parse_qs(urlsplit(url).query)["scope"][0].split(",")
    assert all(scope.split(":")[1].split(".")[0] in ("read", "history") for scope in scopes)


def test_a_channel_becomes_a_document_per_month(uma, slack, db):
    slack.add_channel("C1", "plans", ["U1", "U2"])
    now = time.time()
    parent = slack.post(
        "C1", "U1", "Ship <@U2>&apos;s change &amp; tell <#C2|ops>", now - 60, reply_count=1
    )
    slack.replies["C1", parent["ts"]] = [
        {"user": "U2", "text": "See <https://example.com/x|the note>", "ts": f"{now - 30:.6f}"}
    ]
    slack.post("C1", "U2", "has joined", now - 20, subtype="channel_join")
    uma.select("C1")
    assert uma.names() == [f"#plans {month()}.md"]
    text = text_of(db, "#plans")
    assert "Uma Flores" in text and "Ship @Bob Stone's change & tell #ops" in text
    assert "> See the note (https://example.com/x)" in text and "joined" not in text


def test_new_edited_and_deleted_messages(uma, slack, db):
    slack.add_channel("C1", "plans", ["U1"])
    message = slack.post("C1", "U1", "The Kestrel deal closes Friday.", time.time() - 60)
    uma.select("C1")
    uma.sync()
    assert uma.connection()["error"] is None
    message["text"] = "The Heron deal closes Friday."
    slack.post("C1", "U1", "Confirmed.", time.time() - 30)
    uma.sync()
    assert "Heron" in text_of(db, "#plans") and "Confirmed" in text_of(db, "#plans")
    assert "Kestrel" not in str(
        uma.client.post(f"{uma.workspace}/search", json={"query": "deal"}).json()
    )
    slack.messages["C1"].clear()
    uma.sync()
    assert uma.names() == []


def test_private_channels_are_for_their_members(people, uma, slack):  # noqa: F811
    slack.add_channel("C1", "secret", ["U1", "U2"], private=True)
    slack.post("C1", "U1", "Private plan.", time.time() - 60)
    uma.select("C1")
    assert people["bob"].names() == [f"#secret {month()}.md"]
    assert people["ada"].names() == []  # the workspace owner is not in the channel

    slack.channels["C1"]["members"] = ["U1"]
    uma.sync()
    assert people["bob"].names() == []


def test_public_channels_are_for_full_members(people, uma, slack, db):  # noqa: F811
    slack.users["U2"]["is_restricted"] = True  # Bob is a guest, and not in the channel
    slack.add_channel("C1", "general", ["U1"])
    slack.post("C1", "U1", "Hello all.", time.time() - 60)
    uma.select("C1")
    assert len(people["ada"].names()) == 1
    assert people["bob"].names() == []


def test_the_person_connecting_gets_no_access_of_their_own(people, slack):  # noqa: F811
    ada = people["ada"]
    ada.connect("slack")
    slack.add_channel("C1", "secret", ["U1"], private=True)
    slack.post("C1", "U1", "Private plan.", time.time() - 60)
    offered = ada.client.get(ada.url("/resources")).json()
    assert offered == []  # not even the name of a private channel she is not in
    assert ada.client.put(ada.url("/selection"), json={"ids": ["C1"]}).status_code == 422


def test_an_address_unknown_to_slack_may_choose_nothing(people, slack):  # noqa: F811
    del slack.users["U1"]
    uma = people["uma"]
    uma.connect("slack")
    response = uma.client.get(uma.url("/resources"))
    assert response.status_code == 502 and "uma@example.com" in response.json()["detail"]


def test_leaving_the_channel_out_or_removing_the_bot(uma, slack):
    slack.add_channel("C1", "plans", ["U1"])
    slack.post("C1", "U1", "A plan.", time.time() - 60)
    uma.select("C1")
    slack.channels["C1"]["is_member"] = False
    uma.sync()
    assert uma.names() == []


def test_rate_limits(uma, slack, db):
    slack.add_channel("C1", "plans", ["U1"])
    slack.post("C1", "U1", "A plan.", time.time() - 60)
    uma.select("C1")
    slack.fail(r"conversations\.history", reply({"ok": False, "error": "ratelimited"}, 429,
               headers={"Retry-After": "30"}))  # fmt: skip
    with pytest.raises(sync.Later) as caught:
        sync.run(db, UUID(uma.connection()["id"]), enqueue)
    assert caught.value.countdown == 30
    assert len(uma.names()) == 1  # what was imported stays


def test_removing_the_app_revokes_the_connection(uma, slack):
    slack.add_channel("C1", "plans", ["U1"])
    slack.post("C1", "U1", "A plan.", time.time() - 60)
    uma.select("C1")
    slack.token_error = "token_revoked"
    uma.sync()
    assert uma.connection()["status"] == "revoked"
    assert uma.names() == []


def test_disconnecting_revokes_the_token(uma, slack):
    assert uma.client.delete(uma.url()).status_code == 204
    assert slack.revoked == ["slack-bot"]
