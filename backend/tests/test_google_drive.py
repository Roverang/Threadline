"""Google Drive synchronization and the access it grants, against tests.fakes.FakeDrive.

Ada owns a workspace; Uma and Bob are members. Uma connects her Drive.
"""

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
import pytest
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import select, update

from app import connectors, embeddings, generation, sync
from app.access import readable
from app.models import Connection, Document, User
from app.storage import get_storage
from app.worker import enqueue
from tests.conftest import emailed_token
from tests.fakes import FakeDrive, reply

API = "/api/v1"
PLAN = "Project Nightingale acquires the Kestrel company for nine million."
MENU = "The cafeteria on the third floor opens at eight every weekday."


@pytest.fixture
def drive(monkeypatch):
    fake = FakeDrive("uma@example.com")
    monkeypatch.setattr(connectors, "transport", httpx.MockTransport(fake))
    return fake


@pytest.fixture
def model(monkeypatch):
    """Cites every passage it is shown, so citations reveal what reached the model."""

    class Quoter:
        def draft(self, question, history, sources):
            statements = [
                {"text": "Found.", "citations": [{"source": n, "quote": source.text[:40]}]}
                for n, source in enumerate(sources, 1)
            ]
            return generation.Draft.model_validate({"answerable": True, "statements": statements})

    monkeypatch.setattr(generation, "get_generator", Quoter)
    monkeypatch.setattr(embeddings.get_embedder(), "relevance_threshold", -1.0)


class Person:
    def __init__(self, client, user_id, workspace):
        self.client, self.id, self.workspace = client, user_id, workspace

    def names(self):
        page = self.client.get(f"{self.workspace}/documents").json()
        assert page["total"] == len(page["items"])
        return sorted(item["filename"] for item in page["items"])

    def document(self, name):
        items = self.client.get(f"{self.workspace}/documents").json()["items"]
        return next(item for item in items if item["filename"] == name)

    def found(self, query="Which company is acquired?"):
        response = self.client.post(f"{self.workspace}/search", json={"query": query})
        return sorted({hit["filename"] for hit in response.json()["results"]})

    def cited(self):
        response = self.client.post(
            f"{self.workspace}/answers", json={"question": "Which company is acquired?"}
        )
        assert response.status_code == 200, response.text
        return sorted({citation["filename"] for citation in response.json()["citations"]})

    def connect(self, provider="google_drive"):
        started = self.client.post(f"{self.workspace}/connectors/{provider}")
        assert started.status_code == 200, started.text
        state = parse_qs(urlsplit(started.json()["authorize_url"]).query)["state"][0]
        done = self.client.get(
            f"{API}/connectors/{provider}/callback",
            params={"code": "code", "state": state},
            follow_redirects=False,
        )
        return done.headers["location"]

    def connections(self):
        return self.client.get(f"{self.workspace}/connectors").json()["connections"]

    def connection(self):
        return next(found for found in self.connections() if found["mine"])

    def url(self, path=""):
        return f"{self.workspace}/connectors/{self.connection()['id']}{path}"

    def select(self, *ids):
        response = self.client.put(self.url("/selection"), json={"ids": list(ids)})
        assert response.status_code == 204, response.text

    def sync(self):
        response = self.client.post(self.url("/sync"))
        assert response.status_code == 202, response.text


@pytest.fixture
def people(make_client, register, db):
    found = {}
    for name in ("ada", "uma", "bob"):
        client = make_client()
        client.headers.update(register(client, f"{name}@example.com", name.title()))
        user_id = client.get(f"{API}/auth/me").json()["id"]
        found[name] = Person(client, user_id, None)
    ada = found["ada"]
    workspace = ada.client.get(f"{API}/workspaces").json()[0]["id"]
    ada.workspace = f"{API}/workspaces/{workspace}"
    for name in ("uma", "bob"):
        person = found[name]
        ada.client.post(f"{ada.workspace}/invitations", json={"email": f"{name}@example.com"})
        token = emailed_token(f"{name}@example.com", "/invite")
        accepted = person.client.post(f"{API}/invitations/accept", json={"token": token})
        assert accepted.status_code == 200, accepted.text
        person.workspace = ada.workspace
    return found


@pytest.fixture
def uma(people, drive):
    """Uma, with her Drive connected and one folder chosen."""
    person = people["uma"]
    assert person.connect().endswith("?connection=done")
    return person


def run(db, person):
    sync.run(db, UUID(person.connection()["id"]), enqueue)


# --- connecting -----------------------------------------------------------------------------


def test_credentials_are_stored_encrypted(uma, db):
    stored = db.scalar(select(Connection.credentials))
    assert "drive-access" not in stored and "drive-refresh" not in stored
    connection = uma.connection()
    assert (connection["account"], connection["status"]) == ("uma@example.com", "active")
    listed = uma.client.get(f"{uma.workspace}/connectors").text
    assert "drive-refresh" not in listed and stored not in listed


def test_the_authorization_request_asks_for_read_only_access(people, drive):
    uma = people["uma"]
    url = uma.client.post(f"{uma.workspace}/connectors/google_drive").json()["authorize_url"]
    query = parse_qs(urlsplit(url).query)
    assert query["scope"] == ["https://www.googleapis.com/auth/drive.readonly"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["redirect_uri"] == [
        "https://threadline.example.com/api/v1/connectors/google_drive/callback"
    ]


def test_a_callback_needs_the_browser_that_started(people, drive, make_client, db):
    uma = people["uma"]
    url = uma.client.post(f"{uma.workspace}/connectors/google_drive").json()["authorize_url"]
    state = parse_qs(urlsplit(url).query)["state"][0]
    callback = f"{API}/connectors/google_drive/callback"
    other = make_client().get(
        callback, params={"code": "c", "state": state}, follow_redirects=False
    )
    assert other.headers["location"] == "https://threadline.example.com/"
    wrong = uma.client.get(callback, params={"code": "c", "state": "x"}, follow_redirects=False)
    assert wrong.headers["location"].endswith("?connection=failed")
    assert db.scalar(select(Connection.id)) is None


def test_signing_out_before_returning_connects_nothing(people, drive, db):
    uma = people["uma"]
    url = uma.client.post(f"{uma.workspace}/connectors/google_drive").json()["authorize_url"]
    uma.client.post(f"{API}/auth/logout-all")
    done = uma.client.get(
        f"{API}/connectors/google_drive/callback",
        params={"code": "c", "state": parse_qs(urlsplit(url).query)["state"][0]},
        follow_redirects=False,
    )
    assert done.headers["location"].endswith("?connection=failed")
    assert db.scalar(select(Connection.id)) is None


def test_another_account_cannot_take_over_a_connection(uma, drive):
    drive.account = "other@example.com"
    assert uma.connect().endswith("?connection=other-account")
    assert uma.connection()["account"] == "uma@example.com"


def test_only_chosen_folders_are_imported(uma, drive):
    drive.add_folder("private", "Private")
    drive.add("f1", "Plan", PLAN)
    drive.add("f2", "Diary", MENU, parent="private")
    offered = uma.client.get(uma.url("/resources")).json()
    assert {found["name"] for found in offered} == {"Shared folder", "Private"}
    assert uma.names() == []  # nothing until chosen
    uma.select("shared")
    assert uma.names() == ["Plan.md"]
    assert uma.document("Plan.md")["source"] == "google_drive"


def test_only_offered_folders_can_be_chosen(uma):
    response = uma.client.put(uma.url("/selection"), json={"ids": ["somebody-elses"]})
    assert response.status_code == 422


def test_subfolders_and_unreadable_formats(uma, drive):
    drive.add_folder("sub", "Deeper", parent="shared")
    drive.add("f1", "notes.txt", PLAN, parent="sub", mime="text/plain")
    drive.add("f2", "photo.png", "x", mime="image/png")
    drive.add("f3", "Budget", "a,b\n1,2", mime="application/vnd.google-apps.spreadsheet")
    uma.select("shared")
    assert uma.names() == ["Budget.csv.txt", "notes.txt"]


# --- who may read ---------------------------------------------------------------------------


def test_the_workspace_owner_does_not_bypass_the_source(people, uma, drive, model):
    """Neither listing, search, answers, status nor download."""
    ada = people["ada"]
    drive.add("f1", "Plan", PLAN)  # Uma is not allowed to share it, so its readers are unknown
    uma.select("shared")
    assert uma.names() == uma.found() == uma.cited() == ["Plan.md"]
    assert ada.names() == ada.found() == ada.cited() == []
    plan = uma.document("Plan.md")
    url = f"{ada.workspace}/documents/{plan['id']}"
    for response in (
        ada.client.get(url),
        ada.client.get(f"{url}/file"),
        ada.client.get(f"{url}/access"),
        ada.client.put(f"{url}/access", json={"visibility": "workspace", "user_ids": []}),
        ada.client.post(f"{url}/retry"),
        ada.client.delete(url),
    ):
        assert response.status_code == 404, response.request.url
    assert uma.client.get(f"{uma.workspace}/documents/{plan['id']}/file").text == PLAN


def test_readers_are_taken_from_the_source(people, uma, drive, model):
    ada, bob = people["ada"], people["bob"]
    drive.add("f1", "Plan", PLAN, readers=["BOB@example.com"])
    drive.add("f2", "Menu", MENU, readers=["uma@example.com"])
    uma.select("shared")
    assert bob.names() == bob.found() == bob.cited() == ["Plan.md"]
    assert ada.names() == []
    assert uma.names() == ["Menu.md", "Plan.md"]


@pytest.mark.parametrize(
    "permission, visible",
    [
        ({"type": "domain", "domain": "example.com", "allowFileDiscovery": True}, True),
        ({"type": "anyone", "allowFileDiscovery": True}, True),
        # Reachable only by someone who has the link.
        ({"type": "domain", "domain": "example.com", "allowFileDiscovery": False}, False),
        ({"type": "anyone"}, False),
        ({"type": "domain", "domain": "elsewhere.example", "allowFileDiscovery": True}, False),
        # Group members cannot be listed with this scope.
        ({"type": "group", "emailAddress": "bob@example.com"}, False),
        ({"type": "user", "emailAddress": "bob@example.com", "deleted": True}, False),
        ({"type": "user", "emailAddress": "bob@example.com", "view": "published"}, False),
        (
            {"type": "user", "emailAddress": "bob@example.com", "expirationTime": "2020-01-01Z"},
            False,
        ),
    ],
)
def test_permission_kinds(people, uma, drive, permission, visible):
    drive.add("f1", "Plan", PLAN, readers=[permission])
    uma.select("shared")
    assert people["bob"].names() == (["Plan.md"] if visible else [])


def test_shared_drive_permissions_are_listed_separately(people, uma, drive):
    drive.add("f1", "Plan", PLAN, driveId="team")
    drive.add("f2", "Menu", MENU, driveId="team")
    drive.permissions["f1"] = [{"type": "user", "emailAddress": "bob@example.com"}]
    uma.select("shared")  # f2's permissions are refused to Uma, so it stays hers alone
    assert people["bob"].names() == ["Plan.md"]
    assert uma.names() == ["Menu.md", "Plan.md"]


def test_an_unverified_address_grants_nothing(people, uma, drive, db):
    drive.add("f1", "Plan", PLAN, readers=["bob@example.com"])
    uma.select("shared")
    db.execute(update(User).where(User.email == "bob@example.com").values(email_verified_at=None))
    db.commit()
    bob_id = db.scalar(select(User.id).where(User.email == "bob@example.com"))
    assert db.scalars(select(Document.id).where(readable(bob_id))).all() == []


def test_access_ends_when_the_source_withdraws_it(people, uma, drive, model):
    bob = people["bob"]
    drive.add("f1", "Plan", PLAN, readers=["bob@example.com"])
    uma.select("shared")
    assert bob.names() == ["Plan.md"]
    fetched = drive.calls["content"]
    drive.files["f1"]["permissions"] = []
    uma.sync()
    assert bob.names() == bob.found() == bob.cited() == []
    assert drive.calls["content"] == fetched  # permissions need no download


def test_new_readers_wait_for_current_content(people, uma, drive, db, monkeypatch):
    """A file can be cleaned up and then shared. The old text must not reach the new reader."""
    bob = people["bob"]
    drive.add("f1", "First", PLAN, readers=[])
    drive.add("f2", "Second", MENU, readers=[])
    uma.select("shared")
    for file_id in ("f1", "f2"):
        drive.edit(file_id, f"Safe to share, {file_id}.")
        drive.files[file_id]["permissions"] = [{"type": "user", "emailAddress": "bob@example.com"}]
    monkeypatch.setattr(sync, "BUDGET_SECONDS", 0)
    with pytest.raises(sync.Later):
        run(db, uma)  # only one of the two has been fetched
    assert len(bob.names()) == 1 and len(uma.names()) == 2
    run(db, uma)
    assert len(bob.names()) == 2


def test_a_file_that_may_no_longer_be_downloaded_is_removed(uma, drive):
    drive.add("f1", "Plan", PLAN)
    uma.select("shared")
    drive.edit("f1", MENU)
    drive.fail(r"/export$", reply({"error": {"errors": [{"reason": "cannotDownload"}]}}, 403))
    uma.sync()
    assert uma.names() == []


def test_reconnecting_shows_nothing_until_access_is_confirmed(uma, drive, db):
    drive.add("f1", "Plan", PLAN)
    uma.select("shared")
    drive.refresh_revoked = True
    drive.fail(r"/files$", reply({"error": {}}, 401))
    uma.sync()
    drive.refresh_revoked = False
    drive.fail(r"/files$", reply({}, 503), times=sync.MAX_FAILURES)
    uma.connect()  # the synchronization that follows cannot reach Drive
    assert uma.connection()["status"] == "active"
    assert uma.names() == []


def test_an_unconfirmed_source_hides_its_documents(uma, drive, db):
    drive.add("f1", "Plan", PLAN)
    uma.select("shared")
    db.execute(update(Connection).values(confirmed_at=datetime.now(UTC) - timedelta(hours=25)))
    db.commit()
    assert uma.names() == uma.found() == []
    uma.sync()
    assert uma.names() == ["Plan.md"]


def test_imports_cannot_be_shared_or_deleted_here(uma, drive):
    drive.add("f1", "Plan", PLAN)
    uma.select("shared")
    plan = uma.document("Plan.md")
    assert not plan["can_delete"] and not plan["can_share"]
    url = f"{uma.workspace}/documents/{plan['id']}"
    assert uma.client.delete(url).status_code == 403
    access = {"visibility": "workspace", "user_ids": []}
    assert uma.client.put(f"{url}/access", json=access).status_code == 403


def test_an_upload_may_repeat_an_import(uma, drive):
    drive.add("f1", "Plan", PLAN)
    uma.select("shared")
    response = uma.client.post(
        f"{uma.workspace}/documents", params={"filename": "mine.md"}, content=PLAN.encode()
    )
    assert response.status_code == 201


def test_the_same_file_from_two_accounts_is_found_once(people, uma, drive):
    bob = people["bob"]
    drive.add("f1", "Plan", PLAN, readers=["uma@example.com", "bob@example.com"])
    uma.select("shared")
    drive.account = "bob@example.com"
    bob.connect()
    bob.select("shared")
    results = uma.client.post(f"{uma.workspace}/search", json={"query": "Kestrel"}).json()
    assert len(results["results"]) == 1


# --- keeping in step ------------------------------------------------------------------------


def test_updates_renames_and_deletions(uma, drive, db):
    drive.add("f1", "Plan", PLAN)
    drive.add("f2", "Menu", MENU)
    uma.select("shared")
    menu = db.scalar(select(Document).where(Document.external_id == "f2"))
    fetched = drive.calls["content"]
    uma.sync()
    assert drive.calls["content"] == fetched  # unchanged files are not downloaded again

    drive.edit("f1", "The acquisition of Heron was approved instead.")
    drive.files["f1"]["name"] = "Revised plan"
    del drive.files["f2"]
    uma.sync()
    assert uma.names() == ["Revised plan.md"]
    texts = uma.client.post(f"{uma.workspace}/search", json={"query": "acquisition"}).json()
    assert "Kestrel" not in str(texts) and "Heron" in str(texts)
    with pytest.raises(Exception, match="could not read"):
        get_storage().open(menu.storage_key)


def test_a_file_that_cannot_be_imported_is_reported(uma, drive):
    drive.add("f1", "empty.txt", "", mime="text/plain")
    drive.add("f2", "Plan", PLAN)
    uma.select("shared")
    assert uma.names() == ["Plan.md"]
    assert uma.connection()["warning"].startswith("1 could not be imported")


def test_an_incomplete_listing_deletes_nothing(uma, drive, db):
    drive.add_folder("sub", "Deeper", parent="shared")
    drive.add("f1", "Plan", PLAN, parent="sub")
    uma.select("shared")
    drive.fail(r"/files$", reply({"files": [], "incompleteSearch": True}))
    with pytest.raises(sync.Later):
        run(db, uma)
    assert uma.names() == ["Plan.md"]
    run(db, uma)
    assert uma.names() == ["Plan.md"] and uma.connection()["error"] is None


def test_rate_limits_are_waited_out(uma, drive, db):
    drive.add("f1", "Plan", PLAN)
    uma.select("shared")
    drive.edit("f1", MENU)
    drive.fail(r"/export$", reply({}, 429, headers={"Retry-After": "17"}))
    with pytest.raises(sync.Later) as caught:
        run(db, uma)
    assert caught.value.countdown == 17
    assert uma.connection()["syncing"] and "slow down" in uma.connection()["error"]
    run(db, uma)
    assert uma.connection() | {"error": None, "syncing": False} == uma.connection()


def test_repeated_failures_give_up_until_the_next_time(uma, drive, db):
    uma.select("shared")
    drive.fail(r"/files$", reply({}, 503), times=sync.MAX_FAILURES)
    for _ in range(sync.MAX_FAILURES - 1):
        with pytest.raises(sync.Later):
            run(db, uma)
    run(db, uma)
    connection = uma.connection()
    assert not connection["syncing"] and "failed repeatedly" in connection["error"]


def test_a_large_import_continues_where_it_stopped(uma, drive, db, monkeypatch):
    monkeypatch.setattr(sync, "BUDGET_SECONDS", 0)
    uma.select("shared")
    for number in range(3):
        drive.add(f"f{number}", f"Note {number}", f"{MENU} Number {number}.")
    for _ in range(2):
        with pytest.raises(sync.Later):
            run(db, uma)
    run(db, uma)
    assert len(uma.names()) == 3
    assert drive.calls["content"] == 3  # nothing was downloaded twice


def test_an_expired_access_token_is_refreshed(uma, drive, db):
    drive.add("f1", "Plan", PLAN)
    drive.fail(r"/files$", reply({"error": {}}, 401))
    uma.select("shared")
    assert uma.names() == ["Plan.md"]
    assert drive.calls["refresh_token"] == 1


def test_revoked_access_hides_everything_until_reconnected(uma, drive, db):
    drive.add("f1", "Plan", PLAN)
    uma.select("shared")
    drive.refresh_revoked = True
    drive.fail(r"/files$", reply({"error": {}}, 401))
    uma.sync()
    connection = uma.connection()
    assert (connection["status"], connection["syncing"]) == ("revoked", False)
    assert uma.names() == uma.found() == []
    assert db.scalar(select(Connection.credentials)) is None
    assert uma.client.post(uma.url("/sync")).status_code == 409

    drive.refresh_revoked = False
    uma.connect()
    assert uma.names() == ["Plan.md"]


def test_only_connections_not_attempted_lately_are_due(uma, db):
    connection_id = UUID(uma.connection()["id"])
    assert sync.due(db) == [connection_id]
    assert sync.due(db) == []  # queued a moment ago
    db.execute(update(Connection).values(queued_at=datetime.now(UTC) - timedelta(hours=2)))
    db.commit()
    assert sync.due(db) == [connection_id]


def test_source_titles_are_not_paths(uma, drive):
    drive.add("f1", "Q1/Q2 plan", PLAN)
    uma.select("shared")
    assert uma.names() == ["Q1-Q2 plan.md"]


def test_a_listing_that_outlasts_the_task_is_not_repeated_for_ever(uma, db, monkeypatch):
    uma.select("shared")

    def too_slow(*args):
        raise SoftTimeLimitExceeded

    monkeypatch.setattr(connectors.REGISTRY["google_drive"], "items", too_slow)
    for _ in range(sync.MAX_FAILURES - 1):
        with pytest.raises(sync.Later):
            run(db, uma)
    run(db, uma)
    assert not uma.connection()["syncing"]


# --- ending it ------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["uma", "ada"])
def test_disconnecting_removes_everything(people, uma, drive, db, who):
    drive.add("f1", "Plan", PLAN)
    uma.select("shared")
    key = db.scalar(select(Document)).storage_key
    url = uma.url()
    assert people[who].client.delete(url).status_code == 204
    db.expire_all()
    assert db.scalar(select(Connection.id)) is None and db.scalar(select(Document.id)) is None
    assert drive.revoked == ["drive-refresh"]
    with pytest.raises(Exception, match="could not read"):
        get_storage().open(key)


def test_removing_the_member_removes_what_they_connected(people, uma, drive, db):
    drive.add("f1", "Plan", PLAN, readers=["bob@example.com"])
    uma.select("shared")
    ada = people["ada"]
    assert ada.client.delete(f"{ada.workspace}/members/{uma.id}").status_code == 204
    db.expire_all()
    assert db.scalar(select(Connection.id)) is None and db.scalar(select(Document.id)) is None
    assert people["bob"].names() == []


def test_a_shared_authorization_is_not_revoked_for_others(people, uma, drive):
    bob = people["bob"]
    bob.connect()  # the same Google account
    assert uma.client.delete(uma.url()).status_code == 204
    assert drive.revoked == []


def test_others_cannot_use_or_see_a_connection(people, uma, drive, make_client, register):
    ada, bob = people["ada"], people["bob"]
    url = uma.url()
    assert bob.connections() == []
    for client, expected in ((bob.client, 404), (ada.client, 403)):
        assert client.get(f"{url}/resources").status_code == expected
        assert client.put(f"{url}/selection", json={"ids": []}).status_code == expected
        assert client.post(f"{url}/sync").status_code == expected
    assert bob.client.delete(url).status_code == 404
    assert [found["owner"] for found in ada.connections()] == ["Uma"]

    eve = make_client()
    eve.headers.update(register(eve, "eve@example.com", "Eve"))
    own = eve.get(f"{API}/workspaces").json()[0]["id"]
    elsewhere = url.replace(url.split("/")[4], own)
    assert eve.get(url.rsplit("/", 2)[0] + "/connectors").status_code == 404
    assert eve.delete(elsewhere).status_code == 404
