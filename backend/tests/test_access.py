"""Document access and tenant isolation, with synthetic accounts.

Ada owns a workspace; Amy is its admin, Uma and Bob are members; Eve has only her own.
Uma's restricted document must be unreachable for Bob and Eve by every route.
"""

import pytest
from sqlalchemy import delete, select

from app import embeddings, generation
from app.generation import Draft
from app.main import app
from app.models import Document, DocumentGrant, Membership, User
from tests.conftest import emailed_token

API = "/api/v1"
SECRET = "Project Nightingale acquires the Kestrel company for nine million."
PUBLIC = "The cafeteria on the third floor opens at eight every weekday."
QUESTION = "Which company does Project Nightingale acquire?"


class Person:
    def __init__(self, client, user_id, workspace):
        self.client, self.id, self.workspace = client, user_id, workspace

    def url(self, path=""):
        return f"{self.workspace}/documents{path}"

    def upload(self, name, data, visibility="workspace"):
        return self.client.post(
            self.url(), params={"filename": name, "visibility": visibility}, content=data.encode()
        )

    def names(self):
        page = self.client.get(self.url()).json()
        assert page["total"] == len(page["items"])  # hidden documents are not even counted
        return sorted(item["filename"] for item in page["items"])

    def found(self, query=QUESTION):
        response = self.client.post(f"{self.workspace}/search", json={"query": query})
        assert response.status_code == 200, response.text
        return sorted({hit["filename"] for hit in response.json()["results"]})

    def ask(self, question=QUESTION):
        return self.client.post(f"{self.workspace}/answers", json={"question": question})

    def share(self, document_id, *people, visibility="restricted"):
        return self.client.put(
            self.url(f"/{document_id}/access"),
            json={"visibility": visibility, "user_ids": [person.id for person in people]},
        )


class Quoter:
    """Quotes the start of every passage it is shown, so citations reveal what it saw."""

    def __init__(self):
        self.before_replying = lambda: None

    def draft(self, question, history, sources):
        self.sources = sources
        self.before_replying()
        statements = [
            {"text": "Found.", "citations": [{"source": n, "quote": source.text[:40]}]}
            for n, source in enumerate(sources, 1)
        ]
        return Draft.model_validate({"answerable": True, "statements": statements})


@pytest.fixture
def model(monkeypatch):
    quoter = Quoter()
    monkeypatch.setattr(generation, "get_generator", lambda: quoter)
    # Every readable passage reaches the model, however unrelated it looks.
    monkeypatch.setattr(embeddings.get_embedder(), "relevance_threshold", -1.0)
    return quoter


@pytest.fixture
def people(make_client, register, db):
    def sign_up(name):
        client = make_client()
        email = f"{name}@example.com"
        client.headers.update(register(client, email=email, name=name.title()))
        user_id = str(db.scalar(select(User.id).where(User.email == email)))
        workspace = f"{API}/workspaces/{client.get(f'{API}/workspaces').json()[0]['id']}"
        return Person(client, user_id, workspace)

    team = {name: sign_up(name) for name in ("ada", "amy", "uma", "bob", "eve")}
    ada = team["ada"]
    for name in ("amy", "uma", "bob"):
        role = "admin" if name == "amy" else "member"
        email = f"{name}@example.com"
        invited = ada.client.post(
            f"{ada.workspace}/invitations", json={"email": email, "role": role}
        )
        assert invited.status_code == 201
        accepted = team[name].client.post(
            f"{API}/invitations/accept", json={"token": emailed_token(email, "/invite")}
        )
        assert accepted.status_code == 200
        team[name].workspace = ada.workspace
    return team


@pytest.fixture
def secret(people):
    """Uma's restricted document, beside one everyone may read."""
    assert people["uma"].upload("menu.txt", PUBLIC).status_code == 201
    response = people["uma"].upload("nightingale.txt", SECRET, "restricted")
    assert response.status_code == 201, response.text
    assert response.json()["visibility"] == "restricted"
    return response.json()["id"]


BOTH = ["menu.txt", "nightingale.txt"]


@pytest.mark.parametrize("name", ["uma", "ada", "amy"])
def test_uploader_owner_and_admin_can_read(people, secret, model, name):
    person = people[name]
    assert person.names() == BOTH
    assert person.found() == BOTH
    assert "nightingale.txt" in {c["filename"] for c in person.ask().json()["citations"]}
    assert person.client.get(person.url(f"/{secret}/file")).content == SECRET.encode()


def test_another_member_meets_no_trace_of_it(people, secret, model):
    bob = people["bob"]
    assert bob.names() == ["menu.txt"]
    assert bob.found() == ["menu.txt"]
    answer = bob.ask()
    assert "Nightingale" not in answer.text and "nightingale" not in answer.text
    assert {source.filename for source in model.sources} == {"menu.txt"}  # never sent to it
    assert {c["filename"] for c in answer.json()["citations"]} == {"menu.txt"}
    # A follow-up that repeats the secret's words still finds nothing of it.
    follow_up = bob.client.post(
        f"{bob.workspace}/answers",
        json={"question": "And the price?", "history": [{"question": QUESTION, "answer": ""}]},
    )
    assert "Nightingale" not in follow_up.text


def test_every_document_route_hides_it(people, secret):
    """Walks all routes, so one added later is covered as well."""
    bob = people["bob"]
    workspace_id = bob.workspace.rsplit("/", 1)[1]
    checked = 0
    for path, operations in app.openapi()["paths"].items():
        if "{document_id}" not in path:
            continue
        url = path.replace("{workspace_id}", workspace_id).replace("{document_id}", secret)
        for method in operations:
            body = {"visibility": "workspace", "user_ids": [bob.id]}
            response = bob.client.request(method, url, json=body)
            assert response.status_code == 404, (method, path, response.text)
            assert response.json() == {"detail": "Document not found"}
            checked += 1
    assert checked >= 6


def test_outsiders_reach_nothing_of_the_workspace(people, secret, db):
    """Every route below a workspace, including any added later."""
    ada, eve = people["ada"], people["eve"]
    ids = {
        "{workspace_id}": ada.workspace.rsplit("/", 1)[1],
        "{document_id}": secret,
        "{user_id}": ada.id,
        "{invitation_id}": ada.id,
        "{connection_id}": ada.id,
        "{provider}": "google_drive",
    }
    body = {
        "name": "x", "query": QUESTION, "question": QUESTION, "role": "member",
        "email": "eve@example.com", "visibility": "workspace", "user_ids": [eve.id],
    }  # fmt: skip
    checked = 0
    for path, operations in app.openapi()["paths"].items():
        if "{workspace_id}" not in path:
            continue
        url = path
        for name, value in ids.items():
            url = url.replace(name, value)
        assert "{" not in url, f"give this test an id for {path}"
        for method in operations:
            response = eve.client.request(
                method, url, json=body, params={"filename": "intruder.txt"}
            )
            assert response.status_code == 404, (method, path, response.text)
            assert "nightingale" not in response.text.lower()
            checked += 1
    assert checked >= 16
    assert len(db.scalars(select(Document.id)).all()) == 2
    assert len(db.scalars(select(Membership).where(Membership.user_id == eve.id)).all()) == 1


def test_another_tenant_cannot_name_it_through_their_own_workspace(people, secret, model):
    eve = people["eve"]
    for path in (f"/{secret}", f"/{secret}/file", f"/{secret}/access"):
        assert eve.client.get(eve.url(path)).status_code == 404
    assert eve.share(secret, eve).status_code == 404
    assert eve.found() == []
    assert eve.ask().json()["citations"] == []


def test_sharing_and_withdrawing(people, secret, model):
    uma, bob = people["uma"], people["bob"]
    assert uma.share(secret, bob).json() == {"visibility": "restricted", "user_ids": [bob.id]}
    assert bob.names() == BOTH and bob.found() == BOTH
    assert bob.client.get(bob.url(f"/{secret}/file")).status_code == 200
    # Reading does not include deciding who else reads, or deleting.
    assert bob.client.get(bob.url(f"/{secret}")).json()["can_share"] is False
    assert bob.share(secret, visibility="workspace").status_code == 403
    assert bob.client.get(bob.url(f"/{secret}/access")).status_code == 403
    assert bob.client.delete(bob.url(f"/{secret}")).status_code == 403

    assert uma.share(secret).json()["user_ids"] == []
    assert bob.names() == ["menu.txt"] and bob.found() == ["menu.txt"]

    assert people["amy"].share(secret, visibility="workspace").status_code == 200
    assert bob.names() == BOTH


def test_only_members_can_be_given_access(people, secret, db):
    assert people["uma"].share(secret, people["bob"], people["eve"]).status_code == 422
    assert db.scalar(select(DocumentGrant.user_id)) is None


def test_leaving_ends_access_and_rejoining_does_not_restore_it(people, secret, model, db):
    ada, uma, bob = people["ada"], people["uma"], people["bob"]
    uma.share(secret, bob)
    for person in (uma, bob):
        gone = ada.client.delete(f"{ada.workspace}/members/{person.id}")
        assert gone.status_code == 204
        assert person.client.get(person.url()).status_code == 404
        assert person.ask().status_code == 404
    assert db.scalar(select(DocumentGrant.user_id)) is None

    for name, person in (("uma", uma), ("bob", bob)):
        email = f"{name}@example.com"
        ada.client.post(f"{ada.workspace}/invitations", json={"email": email})
        person.client.post(
            f"{API}/invitations/accept", json={"token": emailed_token(email, "/invite")}
        )
        assert person.names() == ["menu.txt"]
    assert ada.names() == BOTH  # the documents themselves stayed


def test_a_duplicate_of_a_hidden_document_says_nothing_about_it(people, secret):
    bob = people["bob"]
    response = bob.upload("guess.txt", SECRET)
    assert response.status_code == 201, response.text  # exactly as for any new file
    assert "nightingale" not in response.text
    # What one can read is still not stored twice, by content.
    again = people["ada"].upload("copy.txt", PUBLIC)
    assert again.status_code == 409 and "menu.txt" in again.json()["detail"]
    assert bob.upload("again.txt", SECRET).status_code == 409


def test_access_withdrawn_while_answering_discards_the_answer(people, secret, model):
    uma, bob = people["uma"], people["bob"]
    uma.share(secret, bob)
    model.before_replying = lambda: uma.share(secret)
    response = bob.ask()
    assert response.status_code == 409
    assert "Nightingale" not in response.text


def test_removal_while_searching_returns_nothing(people, secret, monkeypatch, db):
    """The rule is read with the results, not when the request arrived."""
    bob = people["bob"]
    embedder = embeddings.get_embedder()
    real = embedder.embed_query

    def removed_meanwhile(text):
        db.execute(delete(Membership).where(Membership.user_id == bob.id))
        db.commit()
        return real(text)

    monkeypatch.setattr(embedder, "embed_query", removed_meanwhile)
    assert bob.found() == []


def test_removal_during_an_upload_adds_nothing(people, monkeypatch, db):
    from app.routers import documents

    bob = people["bob"]
    storage = documents.get_storage()
    real = storage.put

    def removed_meanwhile(key, file):
        real(key, file)
        db.execute(delete(Membership).where(Membership.user_id == bob.id))
        db.commit()

    monkeypatch.setattr(storage, "put", removed_meanwhile)
    assert bob.upload("late.txt", "too late").status_code == 404
    assert db.scalar(select(Document.id)) is None


def test_downgrading_will_not_expose_restricted_documents(people, secret, db, alembic_config):
    from alembic import command

    db.rollback()
    with pytest.raises(RuntimeError, match="would become visible"):
        command.downgrade(alembic_config, "0005")


def test_upgrading_keeps_existing_documents_visible(ada, url, db, alembic_config):
    from alembic import command
    from sqlalchemy import text

    ada.post(url, params={"filename": "old.txt"}, content=b"from before permissions")
    db.rollback()
    command.downgrade(alembic_config, "0003")
    command.upgrade(alembic_config, "head")
    assert db.execute(text("SELECT filename, visibility FROM documents")).all() == [
        ("old.txt", "workspace")
    ]
    assert db.scalar(text("SELECT count(*) FROM users WHERE email_verified_at IS NULL")) == 1
