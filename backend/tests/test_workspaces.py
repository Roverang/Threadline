from uuid import UUID, uuid4

from sqlalchemy import select

from app.models import Membership, User

URL = "/api/v1/workspaces"


def test_registration_creates_a_first_workspace(client, register):
    headers = register(client)
    (workspace,) = client.get(URL, headers=headers).json()
    assert workspace["name"] == "Ada's workspace"
    assert workspace["role"] == "owner"


def test_create_and_read(client, register):
    headers = register(client)
    created = client.post(URL, json={"name": "  Acme  "}, headers=headers)
    assert created.status_code == 201
    assert created.json()["name"] == "Acme"
    assert client.get(f"{URL}/{created.json()['id']}", headers=headers).json() == created.json()
    assert len(client.get(URL, headers=headers).json()) == 2


def test_other_tenants_are_invisible(client, make_client, register):
    ada = register(client)
    bob = register(make_client(), email="bob@example.com", name="Bob")
    (theirs,) = client.get(URL, headers=ada).json()

    assert theirs["id"] not in [w["id"] for w in client.get(URL, headers=bob).json()]
    for path in (theirs["id"], f"{theirs['id']}/members"):
        foreign = client.get(f"{URL}/{path}", headers=bob)
        missing = client.get(f"{URL}/{path.replace(theirs['id'], str(uuid4()))}", headers=bob)
        assert foreign.status_code == missing.status_code == 404
        assert foreign.json() == missing.json()


def test_members_lists_only_this_workspace(client, make_client, register, db):
    ada = register(client)
    bob = register(make_client(), email="bob@example.com", name="Bob")
    register(make_client(), email="eve@example.com", name="Eve")
    workspace_id = client.get(URL, headers=ada).json()[0]["id"]
    bob_id = db.scalar(select(User.id).where(User.email == "bob@example.com"))
    db.add(Membership(workspace_id=UUID(workspace_id), user_id=bob_id, role="member"))
    db.commit()

    members = client.get(f"{URL}/{workspace_id}/members", headers=bob).json()
    assert [(m["name"], m["role"]) for m in members] == [("Ada", "owner"), ("Bob", "member")]


def test_authentication_is_required(client):
    assert client.get(URL).status_code == 401
    assert client.post(URL, json={"name": "x"}).status_code == 401
    assert client.get(f"{URL}/{uuid4()}").status_code == 401
