from datetime import UTC, datetime, timedelta

import jwt
import pytest
from sqlalchemy import select, update

from app.config import get_settings
from app.models import AuthSession, User
from app.sessions import COOKIE_NAME
from tests.conftest import PASSWORD

AUTH = "/api/v1/auth"


def age_rotation(db):
    """Move the last rotation out of the window that tolerates concurrent refreshes."""
    db.execute(update(AuthSession).values(rotated_at=datetime.now(UTC) - timedelta(minutes=1)))
    db.commit()


def refresh_with(make_client, cookie):
    return make_client().post(f"{AUTH}/refresh", headers={"Cookie": f"{COOKIE_NAME}={cookie}"})


def test_register_signs_in_and_hashes_password(client, register, db):
    headers = register(client, email="Ada@Example.com")
    assert client.get(f"{AUTH}/me", headers=headers).json()["email"] == "ada@example.com"
    assert db.scalar(select(User.password_hash)).startswith("$argon2id$")


def test_session_cookie_is_hardened(client):
    response = client.post(
        f"{AUTH}/register",
        json={"email": "ada@example.com", "name": "Ada", "password": PASSWORD},
    )
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "secure" in cookie
    assert "samesite=lax" in cookie
    assert f"path={AUTH}" in cookie


def test_refresh_secret_is_not_stored(client, register, db):
    register(client)
    secret = client.cookies[COOKIE_NAME].split(".")[1]
    assert secret not in db.scalar(select(AuthSession.current_hash))


def test_duplicate_email_is_rejected_case_insensitively(client, register):
    register(client)
    response = client.post(
        f"{AUTH}/register",
        json={"email": "ADA@example.com", "name": "Other", "password": PASSWORD},
    )
    assert response.status_code == 409


@pytest.mark.parametrize(
    "change",
    [{"password": "short"}, {"email": "nope"}, {"name": "   "}, {"name": "a\u0000b"}],
)
def test_register_validates_input(client, change):
    body = {"email": "ada@example.com", "name": "Ada", "password": PASSWORD} | change
    assert client.post(f"{AUTH}/register", json=body).status_code == 422


def test_login(client, make_client, register):
    register(client)
    other = make_client()
    good = other.post(f"{AUTH}/login", json={"email": "ADA@example.com", "password": PASSWORD})
    assert good.status_code == 200
    assert other.post(f"{AUTH}/refresh").status_code == 200


def test_login_failures_are_indistinguishable(client, register):
    register(client)
    wrong = client.post(f"{AUTH}/login", json={"email": "ada@example.com", "password": "x"})
    unknown = client.post(f"{AUTH}/login", json={"email": "bob@example.com", "password": "x"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def _token(**overrides):
    now = datetime.now(UTC)
    claims = {
        "sub": "00000000-0000-0000-0000-000000000000",
        "iss": "threadline",
        "aud": "threadline-api",
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }
    return claims | overrides


def test_bad_access_tokens_are_rejected(client, register, db):
    register(client)
    sub = str(db.scalar(select(User.id)))
    secret = get_settings().jwt_secret.get_secret_value()
    past = datetime.now(UTC) - timedelta(minutes=1)

    def status(token):
        return client.get(f"{AUTH}/me", headers={"Authorization": f"Bearer {token}"}).status_code

    sid = str(db.scalar(select(AuthSession.id)))
    assert status(jwt.encode(_token(sub=sub, sid=sid), secret, "HS256")) == 200  # control
    assert status(jwt.encode(_token(sub=sub), secret, "HS256")) == 401  # bound to no session
    assert status(jwt.encode(_token(sub=sub, sid="x"), secret, "HS256")) == 401
    assert status(jwt.encode(_token(sub=sub), "x" * 32, "HS256")) == 401
    assert status(jwt.encode(_token(sub=sub, exp=past), secret, "HS256")) == 401
    assert status(jwt.encode(_token(sub=sub, aud="threadline-oauth"), secret, "HS256")) == 401
    assert status(jwt.encode(_token(sub=sub), None, "none")) == 401
    assert status(jwt.encode(_token(), secret, "HS256")) == 401  # no such user
    assert client.get(f"{AUTH}/me").status_code == 401


def test_refresh_rotates_the_cookie(client, register):
    register(client)
    before = client.cookies[COOKIE_NAME]
    response = client.post(f"{AUTH}/refresh")
    assert response.status_code == 200
    assert client.cookies[COOKIE_NAME] != before
    headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
    assert client.get(f"{AUTH}/me", headers=headers).status_code == 200


def test_reused_refresh_secret_revokes_the_session(client, make_client, register, db):
    register(client)
    stolen = client.cookies[COOKIE_NAME]
    client.post(f"{AUTH}/refresh")
    age_rotation(db)

    assert refresh_with(make_client, stolen).status_code == 401
    assert client.post(f"{AUTH}/refresh").status_code == 401


def test_concurrent_refresh_conflicts_without_revoking(client, make_client, register):
    register(client)
    before = client.cookies[COOKIE_NAME]
    client.post(f"{AUTH}/refresh")

    assert refresh_with(make_client, before).status_code == 409
    assert client.post(f"{AUTH}/refresh").status_code == 200


def test_expired_session_cannot_refresh(client, register, db):
    register(client)
    db.execute(update(AuthSession).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    db.commit()
    assert client.post(f"{AUTH}/refresh").status_code == 401


@pytest.mark.parametrize("cookie", ["", "garbage", "00000000-0000-0000-0000-000000000000.x"])
def test_malformed_session_cookie(make_client, cookie):
    assert refresh_with(make_client, cookie).status_code == 401


def test_logout_revokes_the_session(client, make_client, register):
    register(client)
    cookie = client.cookies[COOKIE_NAME]
    assert client.post(f"{AUTH}/logout").status_code == 204
    assert COOKIE_NAME not in client.cookies
    assert refresh_with(make_client, cookie).status_code == 401


def test_logout_without_a_session(client):
    assert client.post(f"{AUTH}/logout").status_code == 204
