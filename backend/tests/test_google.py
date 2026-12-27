"""Google sign-in with Google's HTTP endpoints stubbed; no real credentials are involved."""

import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import func, select

from app import google
from app.config import get_settings
from app.models import OAuthAccount, User

AUTH = "/api/v1/auth"
HOME = "https://threadline.example.com/"
FAILED = "https://threadline.example.com/login?error=google_failed"


@pytest.fixture
def stub_google(monkeypatch):
    claims = {"sub": "g-1", "email": "Ada@Example.com", "email_verified": True, "name": "Ada"}
    sent = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == google.TOKEN_URL:
            sent.update({k: v[0] for k, v in parse_qs(request.content.decode()).items()})
            if sent["code"] != "good":
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"access_token": "at"})
        assert request.headers["authorization"] == "Bearer at"
        return httpx.Response(200, json=claims)

    real = google.fetch_profile
    monkeypatch.setattr(
        google,
        "fetch_profile",
        lambda code, verifier: real(code, verifier, httpx.MockTransport(handler)),
    )
    return claims, sent


def begin(client):
    response = client.get(f"{AUTH}/google/start", follow_redirects=False)
    assert response.status_code == 302
    return {k: v[0] for k, v in parse_qs(urlsplit(response.headers["location"]).query).items()}


def finish(client, state, code="good"):
    response = client.get(
        f"{AUTH}/google/callback", params={"code": code, "state": state}, follow_redirects=False
    )
    assert response.status_code == 302
    return response.headers["location"]


def test_sign_in_creates_account_then_reuses_it(client, make_client, stub_google, db):
    _, sent = stub_google
    query = begin(client)
    assert finish(client, query["state"]) == HOME
    assert client.post(f"{AUTH}/refresh").json()["user"]["email"] == "ada@example.com"

    challenge = base64.urlsafe_b64encode(hashlib.sha256(sent["code_verifier"].encode()).digest())
    assert query["code_challenge"] == challenge.rstrip(b"=").decode()

    again = make_client()
    assert finish(again, begin(again)["state"]) == HOME
    assert db.scalar(select(func.count()).select_from(User)) == 1


def test_state_must_match_the_browser_that_started(client, make_client, stub_google, db):
    state = begin(client)["state"]
    assert finish(client, "wrong") == FAILED
    assert finish(make_client(), state) == FAILED
    assert db.scalar(select(func.count()).select_from(User)) == 0


def test_rejected_code(client, stub_google):
    assert finish(client, begin(client)["state"], code="bad") == FAILED


def test_unverified_google_email_is_refused(client, stub_google):
    stub_google[0]["email_verified"] = False
    assert finish(client, begin(client)["state"]) == FAILED


def test_existing_password_account_is_not_linked(client, make_client, register, stub_google, db):
    register(make_client(), email="ada@example.com")
    location = finish(client, begin(client)["state"])
    assert location == "https://threadline.example.com/login?error=account_exists"
    assert db.scalar(select(func.count()).select_from(OAuthAccount)) == 0
    assert client.post(f"{AUTH}/refresh").status_code == 401


def test_disabled_without_credentials(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "google_client_id", None)
    assert client.get(f"{AUTH}/providers").json() == {"google": False}
    assert client.get(f"{AUTH}/google/start").status_code == 404
