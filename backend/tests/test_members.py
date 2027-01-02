"""Invitations and membership: who may let whom in, and who may throw them out."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select, update

from app import mail
from app.models import Invitation, Membership, User
from tests.conftest import emailed_token

API = "/api/v1"
ADA, BOB, EVE = "ada@example.com", "bob@example.com", "eve@example.com"


class Person:
    def __init__(self, client, headers, db, email):
        self.client, self.email = client, email
        client.headers.update(headers)
        self.id = str(db.scalar(select(User.id).where(User.email == email)))

    def get(self, path):
        return self.client.get(f"{API}{path}")

    def post(self, path, **body):
        return self.client.post(f"{API}{path}", json=body)

    def patch(self, path, **body):
        return self.client.patch(f"{API}{path}", json=body)

    def delete(self, path):
        return self.client.delete(f"{API}{path}")


@pytest.fixture
def sign_up(make_client, register, db):
    def _sign_up(email, verify=True):
        client = make_client()
        headers = register(client, email=email, name=email.split("@")[0].title(), verify=verify)
        return Person(client, headers, db, email)

    return _sign_up


@pytest.fixture
def ada(sign_up):
    return sign_up(ADA)


@pytest.fixture
def team(ada):
    return f"/workspaces/{ada.get('/workspaces').json()[0]['id']}"


def invite(person, team, email, role="member"):
    return person.post(f"{team}/invitations", email=email, role=role)


def accept(person):
    return person.post("/invitations/accept", token=emailed_token(person.email, "/invite"))


@pytest.fixture
def join(ada, team, sign_up):
    """Ada, the owner, brings someone in."""

    def _join(email, role="member"):
        person = sign_up(email)
        assert invite(ada, team, email, role).status_code == 201
        assert accept(person).status_code == 200
        return person

    return _join


def roles(person, team):
    return {m["email"]: m["role"] for m in person.get(f"{team}/members").json()}


def test_invite_preview_and_accept(ada, team, sign_up, db):
    response = invite(ada, team, "BOB@example.com", "admin")
    assert response.status_code == 201
    token = emailed_token(BOB, "/invite")
    assert token not in response.text  # the sender never sees it
    assert token != db.scalar(select(Invitation.token_hash))
    assert [i["email"] for i in ada.get(f"{team}/invitations").json()] == [BOB]

    bob = sign_up(BOB)
    assert bob.get(f"{team}/documents").status_code == 404  # invited is not yet a member
    assert bob.post("/invitations/preview", token=token).json() == {
        "workspace_name": "Ada's workspace",
        "email": BOB,
        "role": "admin",
    }
    assert accept(bob).json()["role"] == "admin"
    assert roles(bob, team) == {ADA: "owner", BOB: "admin"}
    assert accept(bob).status_code == 404  # used up
    assert ada.get(f"{team}/invitations").json() == []


def test_only_the_invited_address_can_accept(ada, team, sign_up):
    invite(ada, team, BOB)
    token = emailed_token(BOB, "/invite")
    eve = sign_up(EVE)
    assert eve.post("/invitations/accept", token=token).status_code == 403
    assert eve.get(f"{team}/documents").status_code == 404
    assert sign_up(BOB).post("/invitations/accept", token=token).status_code == 200


def test_accepting_confirms_the_address(ada, team, sign_up):
    invite(ada, team, BOB)
    bob = sign_up(BOB, verify=False)
    assert accept(bob).status_code == 200
    assert bob.get("/auth/me").json()["email_verified"] is True
    assert bob.get(f"{team}/documents").status_code == 200


def test_a_replaced_withdrawn_or_expired_invitation_is_dead(ada, team, sign_up, db):
    bob = sign_up(BOB)
    invite(ada, team, BOB)
    first = emailed_token(BOB, "/invite")
    second_id = invite(ada, team, BOB).json()["id"]
    assert bob.post("/invitations/accept", token=first).status_code == 404

    assert ada.delete(f"{team}/invitations/{second_id}").status_code == 204
    assert accept(bob).status_code == 404

    invite(ada, team, BOB)
    db.execute(update(Invitation).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    db.commit()
    assert accept(bob).status_code == 404
    assert ada.get(f"{team}/invitations").json() == []


def test_roles_limit_who_can_invite(ada, team, join):
    admin = join(BOB, "admin")
    member = join(EVE)
    assert invite(member, team, "x@example.com").status_code == 403
    assert member.get(f"{team}/invitations").status_code == 403
    assert invite(admin, team, "x@example.com").status_code == 201
    assert invite(admin, team, "y@example.com", "admin").status_code == 403
    assert invite(ada, team, "y@example.com", "owner").status_code == 422
    assert invite(ada, team, BOB).status_code == 409

    offer = invite(ada, team, "z@example.com", "admin").json()["id"]
    assert admin.delete(f"{team}/invitations/{offer}").status_code == 403


def test_an_invitation_lapses_with_its_sender(ada, team, join, sign_up):
    admin = join(BOB, "admin")
    invite(admin, team, EVE)
    eve = sign_up(EVE)
    assert ada.patch(f"{team}/members/{admin.id}", role="member").status_code == 200
    assert accept(eve).status_code == 404


def test_removing_someone_voids_the_invitations_they_sent(ada, team, join, sign_up, db):
    admin = join(BOB, "admin")
    invite(admin, team, "spare@example.com")
    assert ada.delete(f"{team}/members/{admin.id}").status_code == 204
    assert db.scalar(select(Invitation.id)) is None
    assert admin.get(f"{team}/documents").status_code == 404
    assert admin.get("/workspaces").json()[0]["name"] == "Bob's workspace"


def test_only_owners_change_roles(ada, team, join):
    admin = join(BOB, "admin")
    member = join(EVE)
    for actor in (admin, member):
        assert actor.patch(f"{team}/members/{member.id}", role="admin").status_code == 403
        assert actor.patch(f"{team}/members/{actor.id}", role="owner").status_code == 403
    assert ada.patch(f"{team}/members/{member.id}", role="admin").json()["role"] == "admin"


def test_admins_remove_only_members(ada, team, join):
    admin = join(BOB, "admin")
    other = join(EVE, "admin")
    member = join("m@example.com")
    assert member.delete(f"{team}/members/{admin.id}").status_code == 403
    assert admin.delete(f"{team}/members/{other.id}").status_code == 403
    assert admin.delete(f"{team}/members/{ada.id}").status_code == 403
    assert admin.delete(f"{team}/members/{member.id}").status_code == 204


def test_anyone_may_leave_but_an_owner_stays(ada, team, join):
    member = join(BOB)
    assert member.delete(f"{team}/members/{member.id}").status_code == 204
    assert ada.delete(f"{team}/members/{ada.id}").status_code == 409
    assert ada.patch(f"{team}/members/{ada.id}", role="member").status_code == 409


def test_two_owners_cannot_both_step_down_at_once(ada, team, join, db):
    other = join(BOB, "admin")
    ada.patch(f"{team}/members/{other.id}", role="owner")
    workspace_id = UUID(team.rsplit("/", 1)[1])
    for _ in range(3):
        db.execute(update(Membership).values(role="owner"))
        db.commit()
        with ThreadPoolExecutor(2) as pool:
            codes = pool.map(
                lambda p: p.patch(f"{team}/members/{p.id}", role="member").status_code,
                [ada, other],
            )
            assert sorted(codes) == [200, 409]
        owners = select(Membership).where(
            Membership.workspace_id == workspace_id, Membership.role == "owner"
        )
        assert len(db.scalars(owners).all()) == 1
        db.rollback()


def test_outsiders_cannot_touch_membership(ada, team, sign_up):
    eve = sign_up(EVE)
    own = f"/workspaces/{eve.get('/workspaces').json()[0]['id']}"
    offer = invite(ada, team, BOB).json()["id"]
    assert eve.get(f"{team}/invitations").status_code == 404
    assert invite(eve, team, EVE).status_code == 404
    assert eve.delete(f"{team}/members/{ada.id}").status_code == 404
    assert eve.patch(f"{team}/members/{ada.id}", role="member").status_code == 404
    # Nor through their own workspace, naming ids that belong to another.
    assert eve.delete(f"{own}/invitations/{offer}").status_code == 404
    assert eve.delete(f"{own}/members/{ada.id}").status_code == 404
    assert roles(ada, team) == {ADA: "owner"}


def test_unverified_accounts_cannot_invite(sign_up, ada, team):
    assert invite(sign_up(BOB, verify=False), team, EVE).status_code == 403


def test_invitations_are_limited(ada, team):
    mail.outbox.clear()
    codes = [invite(ada, team, f"p{n}@example.com").status_code for n in range(31)]
    assert codes == [201] * 30 + [429]
    assert len(mail.outbox) == 30
