"""Refresh sessions: a rotating secret held in an httpOnly cookie.

Every refresh replaces the secret. Presenting an already replaced one means two parties hold
the cookie, so the session is revoked. The exception is a short window after a rotation, where
two tabs refreshing at once look identical to reuse; those get a retryable conflict instead.
"""

from datetime import UTC, datetime, timedelta
from hmac import compare_digest
from uuid import UUID

from fastapi import Response
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AuthSession
from app.security import hash_secret, new_secret

COOKIE_NAME = "threadline_session"
COOKIE_PATH = "/api/v1/auth"
RACE_WINDOW = timedelta(seconds=10)


class InvalidSession(Exception):
    pass


class RefreshConflict(Exception):
    pass


def start(db: Session, user_id: UUID) -> tuple[AuthSession, str]:
    db.execute(
        delete(AuthSession).where(
            AuthSession.user_id == user_id, AuthSession.expires_at <= datetime.now(UTC)
        )
    )
    secret = new_secret()
    session = AuthSession(
        user_id=user_id,
        current_hash=hash_secret(secret),
        expires_at=datetime.now(UTC) + timedelta(days=get_settings().session_days),
    )
    db.add(session)
    db.flush()
    return session, f"{session.id}.{secret}"


def _find(db: Session, cookie: str | None) -> tuple[AuthSession, str]:
    session_id, _, secret = (cookie or "").partition(".")
    try:
        parsed = UUID(session_id)
    except ValueError:
        raise InvalidSession from None
    session = db.scalar(select(AuthSession).where(AuthSession.id == parsed).with_for_update())
    if session is None or session.revoked_at or session.expires_at <= datetime.now(UTC):
        raise InvalidSession
    return session, hash_secret(secret)


def rotate(db: Session, cookie: str | None) -> tuple[AuthSession, str]:
    session, presented = _find(db, cookie)
    now = datetime.now(UTC)
    if not compare_digest(presented, session.current_hash):
        just_replaced = (
            session.previous_hash is not None
            and compare_digest(presented, session.previous_hash)
            and session.rotated_at is not None
            and now - session.rotated_at < RACE_WINDOW
        )
        if just_replaced:
            raise RefreshConflict
        session.revoked_at = now
        db.commit()
        raise InvalidSession

    secret = new_secret()
    session.previous_hash = session.current_hash
    session.current_hash = hash_secret(secret)
    session.rotated_at = now
    db.commit()
    return session, f"{session.id}.{secret}"


def revoke(db: Session, cookie: str | None) -> None:
    try:
        session, presented = _find(db, cookie)
    except InvalidSession:
        return
    if presented in (session.current_hash, session.previous_hash):
        session.revoked_at = datetime.now(UTC)
        db.commit()


def revoke_all(db: Session, user_id: UUID) -> None:
    """Sign the user out everywhere. The caller commits."""
    db.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )


def set_cookie(response: Response, session: AuthSession, value: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        value,
        expires=session.expires_at.astimezone(UTC),  # drivers return the server zone
        path=COOKIE_PATH,
        httponly=True,
        secure=get_settings().secure_cookies,
        samesite="lax",
    )


def clear_cookie(response: Response) -> None:
    response.delete_cookie(
        COOKIE_NAME,
        path=COOKIE_PATH,
        httponly=True,
        secure=get_settings().secure_cookies,
        samesite="lax",
    )
