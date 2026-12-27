"""Google sign-in: authorization code flow with PKCE."""

import base64
import hashlib
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx

from app.config import get_settings

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"


class GoogleError(Exception):
    pass


@dataclass(frozen=True)
class GoogleProfile:
    subject: str
    email: str
    name: str


def redirect_uri() -> str:
    return f"{get_settings().public_url}/api/v1/auth/google/callback"


def authorize_url(state: str, verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    params = {
        "client_id": get_settings().google_client_id,
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


def fetch_profile(
    code: str, verifier: str, transport: httpx.BaseTransport | None = None
) -> GoogleProfile:
    settings = get_settings()
    try:
        with httpx.Client(timeout=10, transport=transport) as client:
            token = client.post(
                TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "code_verifier": verifier,
                    "client_id": settings.google_client_id,
                    "client_secret": settings.google_client_secret.get_secret_value(),
                    "redirect_uri": redirect_uri(),
                },
            )
            token.raise_for_status()
            info = client.get(
                USERINFO_URL,
                headers={"Authorization": f"Bearer {token.json()['access_token']}"},
            )
            info.raise_for_status()
            claims = info.json()
            if claims.get("email_verified") is not True:
                raise GoogleError("Google has not verified this email address")
            email = claims["email"].lower()
            return GoogleProfile(
                subject=claims["sub"],
                email=email,
                name=(claims.get("name") or email.split("@")[0])[:100],
            )
    except (httpx.HTTPError, KeyError, ValueError) as error:
        raise GoogleError("Google sign-in failed") from error
