"""Email verification, password reset, sign-in limits and ending sessions."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app import limits, mail
from app.config import Settings, get_settings
from app.models import EmailToken, User
from app.sessions import COOKIE_NAME
from tests.conftest import PASSWORD, emailed_token

AUTH = "/api/v1/auth"
NEW_PASSWORD = "a different long password"
ADA = "ada@example.com"


def login(client, password=PASSWORD, email=ADA, **kwargs):
    return client.post(f"{AUTH}/login", json={"email": email, "password": password}, **kwargs)


def reset(client, token, password=NEW_PASSWORD):
    return client.post(f"{AUTH}/reset-password", json={"token": token, "password": password})


def forgot(client, email=ADA):
    return client.post(f"{AUTH}/forgot-password", json={"email": email})


def test_unverified_accounts_can_use_no_workspace(client, register, db):
    headers = register(client, verify=False)
    me = client.get(f"{AUTH}/me", headers=headers).json()
    assert me["email_verified"] is False
    workspace_id = db.scalar(select(User.id))  # any id: refused before it is looked up
    for method, path in [
        ("GET", "/workspaces"),
        ("POST", "/workspaces"),
        ("GET", f"/workspaces/{workspace_id}"),
        ("GET", f"/workspaces/{workspace_id}/documents"),
        ("POST", f"/workspaces/{workspace_id}/search"),
        ("POST", f"/workspaces/{workspace_id}/answers"),
    ]:
        body = {"name": "x", "query": "x", "question": "x"}
        response = client.request(method, f"/api/v1{path}", json=body, headers=headers)
        assert response.status_code == 403, (method, path, response.text)


def test_the_emailed_link_confirms_the_address_once(client, register, db):
    headers = register(client, verify=False)
    token = emailed_token(ADA, "/verify-email")
    assert token not in db.scalar(select(EmailToken.token_hash))

    confirm = lambda: client.post(  # noqa: E731
        f"{AUTH}/verify-email", json={"token": token}, headers=headers
    )
    assert confirm().json()["email_verified"] is True
    assert client.get("/api/v1/workspaces", headers=headers).status_code == 200
    assert db.scalar(select(EmailToken.token_hash)) is None
    assert confirm().status_code == 200  # a second click is harmless


def test_a_link_confirms_only_its_own_signed_in_account(client, make_client, register, db):
    """Someone who registers another person's address gains nothing if that person clicks."""
    register(client, verify=False)
    token = emailed_token(ADA, "/verify-email")
    assert make_client().post(f"{AUTH}/verify-email", json={"token": token}).status_code == 401

    bob = register(make_client(), email="bob@example.com", verify=False)
    wrong = client.post(f"{AUTH}/verify-email", json={"token": token}, headers=bob)
    assert wrong.status_code == 400
    assert db.scalar(select(User.email_verified_at).where(User.email == ADA)) is None


def test_expired_and_replaced_links_do_not_verify(client, register, db):
    headers = register(client, verify=False)
    first = emailed_token(ADA, "/verify-email")
    assert client.post(f"{AUTH}/verify-email/resend", headers=headers).status_code == 202
    second = emailed_token(ADA, "/verify-email")

    def confirm(token):
        response = client.post(f"{AUTH}/verify-email", json={"token": token}, headers=headers)
        return response.status_code

    assert first != second and confirm(first) == 400
    db.execute(update(EmailToken).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    db.commit()
    assert confirm(second) == 400


def test_resending_is_limited_and_stops_once_verified(client, register):
    headers = register(client, verify=False)
    codes = [
        client.post(f"{AUTH}/verify-email/resend", headers=headers).status_code for _ in range(4)
    ]
    assert codes == [202, 202, 202, 429]
    client.post(
        f"{AUTH}/verify-email",
        json={"token": emailed_token(ADA, "/verify-email")},
        headers=headers,
    )
    mail.outbox.clear()
    assert client.post(f"{AUTH}/verify-email/resend", headers=headers).status_code == 202
    assert mail.outbox == []


def test_a_reset_changes_the_password_and_signs_everyone_out(client, make_client, register):
    headers = register(client)
    cookie = client.cookies[COOKIE_NAME]
    other = make_client()
    assert forgot(other, "ADA@example.com").status_code == 202
    token = emailed_token(ADA, "/reset-password")
    assert reset(other, token).status_code == 204

    # Both the refresh cookie and the access token already issued are dead.
    assert client.get(f"{AUTH}/me", headers=headers).status_code == 401
    stale = make_client().post(f"{AUTH}/refresh", headers={"Cookie": f"{COOKIE_NAME}={cookie}"})
    assert stale.status_code == 401
    assert login(other).status_code == 401
    assert login(other, NEW_PASSWORD).status_code == 200
    assert reset(other, token, "yet another password").status_code == 400  # used up


def test_a_reset_takes_back_an_address_someone_else_registered(client, make_client, register):
    squatter = register(client, verify=False)
    owner = make_client()
    forgot(owner)
    assert reset(owner, emailed_token(ADA, "/reset-password")).status_code == 204
    assert client.get(f"{AUTH}/me", headers=squatter).status_code == 401
    assert login(client).status_code == 401
    assert login(owner, NEW_PASSWORD).json()["user"]["email_verified"] is True


def test_unknown_addresses_are_answered_like_known_ones(client, register):
    register(client)
    mail.outbox.clear()
    known, unknown = forgot(client), forgot(client, "nobody@example.com")
    assert (known.status_code, known.text) == (unknown.status_code, unknown.text)
    assert [message["To"] for message in mail.outbox] == [ADA]


@pytest.mark.parametrize("address", [ADA, "nobody@example.com"])
def test_reset_emails_are_limited(client, register, address):
    register(client)
    mail.outbox.clear()
    assert [forgot(client, address).status_code for _ in range(4)] == [202, 202, 202, 429]
    assert len(mail.outbox) == (3 if address == ADA else 0)


def test_reset_links_expire_and_are_not_verification_links(client, register, db):
    register(client, verify=False)
    assert reset(client, emailed_token(ADA, "/verify-email")).status_code == 400
    forgot(client)
    db.execute(update(EmailToken).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    db.commit()
    assert reset(client, emailed_token(ADA, "/reset-password")).status_code == 400
    assert reset(client, "x", "short").status_code == 422


def test_signing_out_ends_the_access_token(client, register):
    headers = register(client)
    assert client.post(f"{AUTH}/logout").status_code == 204
    assert client.get(f"{AUTH}/me", headers=headers).status_code == 401


def test_signing_out_everywhere(client, make_client, register):
    headers = register(client)
    other = make_client()
    second = {"Authorization": f"Bearer {login(other).json()['access_token']}"}
    assert client.post(f"{AUTH}/logout-all", headers=headers).status_code == 204
    assert other.get(f"{AUTH}/me", headers=second).status_code == 401
    assert other.post(f"{AUTH}/refresh").status_code == 401


@pytest.fixture
def network(monkeypatch):
    """Lets a request state its address, and holds the clock within one window."""
    monkeypatch.setattr(get_settings(), "client_ip_header", "x-client")
    monkeypatch.setattr(limits.time, "time", lambda: 1_800_000_000.0)
    return lambda address: {"headers": {"x-client": address}}


def test_guessing_one_account_is_limited(client, register, network, monkeypatch):
    monkeypatch.setattr(get_settings(), "logins_per_account_and_network", 3)
    register(client)
    here, there = network("203.0.113.1"), network("203.0.113.2")
    assert [login(client, "wrong", **here).status_code for _ in range(3)] == [401] * 3
    refused = login(client, **here)  # even the right password has to wait
    assert refused.status_code == 429
    assert int(refused.headers["Retry-After"]) > 0
    assert login(client, **there).status_code == 200  # the owner is not locked out elsewhere
    assert login(client, "wrong", email="bob@example.com", **here).status_code == 401


def test_one_network_cannot_try_many_accounts(client, network, monkeypatch):
    monkeypatch.setattr(get_settings(), "logins_per_network", 3)
    here = network("203.0.113.1")
    codes = [
        login(client, "wrong", email=f"user{n}@example.com", **here).status_code for n in range(4)
    ]
    assert codes == [401, 401, 401, 429]


def test_guesses_spread_over_networks_are_limited(client, register, network, monkeypatch):
    monkeypatch.setattr(get_settings(), "logins_per_account_per_hour", 3)
    register(client)
    codes = [login(client, "wrong", **network(f"203.0.113.{n}")).status_code for n in range(4)]
    assert codes == [401, 401, 401, 429]


def test_registration_is_limited(client, register, network, monkeypatch):
    monkeypatch.setattr(get_settings(), "registrations_per_hour", 1)
    register(client)
    response = client.post(
        f"{AUTH}/register", json={"email": "b@example.com", "name": "B", "password": PASSWORD}
    )
    assert response.status_code == 429


BASE = {"database_url": "postgresql://h/db", "jwt_secret": "x" * 32, "tasks_eager": True}


def settings(**values):
    return Settings(_env_file=None, **(BASE | {"embedding_provider": "mock"} | values))


def test_links_are_not_logged_on_a_public_site():
    with pytest.raises(ValueError, match="EMAIL_BACKEND=smtp"):
        settings(public_url="https://x.example", email_backend="console")
    assert settings(public_url="http://localhost:3000", email_backend="console")
    assert settings(public_url="https://x.example", email_backend="smtp", smtp_host="m")


def test_smtp_settings_are_checked():
    with pytest.raises(ValueError, match="SMTP_HOST"):
        settings(email_backend="smtp", smtp_host=None)
    with pytest.raises(ValueError, match="unencrypted"):
        settings(smtp_username="u", smtp_password="p", smtp_security="none")


def test_smtp_sends_over_tls_and_survives_failure(monkeypatch):
    """Against a stand-in for smtplib; no real mail server has been used."""
    calls = []

    class Server:
        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def starttls(self, context):
            calls.append(("starttls", context.check_hostname))

        def login(self, user, password):
            calls.append(("login", user, password))

        def send_message(self, message):
            calls.append(("send", message["To"]))

    current = get_settings()
    for name, value in [("email_backend", "smtp"), ("smtp_host", "mail.test")]:
        monkeypatch.setattr(current, name, value)
    monkeypatch.setattr(mail.smtplib, "SMTP", Server)
    mail.send(ADA, "Subject", "Body")
    assert calls == [("connect", "mail.test", 587), ("starttls", True), ("send", ADA)]

    def refuse(*_, **__):
        raise OSError("refused")

    monkeypatch.setattr(mail.smtplib, "SMTP", refuse)
    mail.send(ADA, "Subject", "Body")  # logged, not raised
