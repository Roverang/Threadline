import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.config import get_settings

ALGORITHM = "HS256"
ISSUER = "threadline"
ACCESS_AUDIENCE = "threadline-api"

_hasher = PasswordHasher()
# Verified when the account is unknown, so response time does not reveal which emails exist.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        _hasher.verify(password_hash or _DUMMY_HASH, password)
    except (VerificationError, InvalidHashError):
        return False
    return password_hash is not None


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def hash_secret(secret: str) -> str:
    # The input is 256 bits of randomness, so a fast hash is sufficient.
    return hashlib.sha256(secret.encode()).hexdigest()


def sign_token(claims: dict, *, audience: str, lifetime: timedelta) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {**claims, "iss": ISSUER, "aud": audience, "iat": now, "exp": now + lifetime},
        get_settings().jwt_secret.get_secret_value(),
        algorithm=ALGORITHM,
    )


def read_token(token: str, *, audience: str) -> dict | None:
    try:
        return jwt.decode(
            token,
            get_settings().jwt_secret.get_secret_value(),
            algorithms=[ALGORITHM],
            audience=audience,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "aud", "iss"]},
        )
    except jwt.InvalidTokenError:
        return None


def create_access_token(user_id: UUID, session_id: UUID | None) -> str:
    """Bound to a sign-in session, so ending the session ends the token. Only demonstration
    visitors, who have no session, get a token without one."""
    claims = {"sub": str(user_id)}
    if session_id is not None:
        claims["sid"] = str(session_id)
    lifetime = timedelta(minutes=get_settings().access_token_minutes)
    return sign_token(claims, audience=ACCESS_AUDIENCE, lifetime=lifetime)


def read_access_token(token: str) -> tuple[UUID, UUID | None] | None:
    """The user and session a token was issued to."""
    claims = read_token(token, audience=ACCESS_AUDIENCE)
    try:
        if not claims:
            return None
        session_id = UUID(claims["sid"]) if "sid" in claims else None
        return UUID(claims["sub"]), session_id
    except (KeyError, ValueError, TypeError, AttributeError):
        return None


def pseudonym(kind: str, value: str) -> str:
    """Names a person or network in rate limit keys without storing the address itself."""
    key = get_settings().jwt_secret.get_secret_value().encode()
    return hmac.new(key, f"{kind}:{value}".encode(), "sha256").hexdigest()[:32]
