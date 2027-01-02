import ipaddress
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

import redis
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from app import demo, limits
from app.config import get_settings
from app.db import Db
from app.models import AuthSession, Membership, User
from app.security import pseudonym, read_access_token

logger = logging.getLogger(__name__)
_bearer = HTTPBearer(auto_error=False)


def current_user(
    db: Db, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> User:
    claims = read_access_token(credentials.credentials) if credentials else None
    user = _signed_in_user(db, *claims) if claims else None
    if user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


CurrentUser = Annotated[User, Depends(current_user)]


def _signed_in_user(db: Db, user_id: UUID, session_id: UUID | None) -> User | None:
    if session_id is None:
        # Demonstration visitors share one account and have no session.
        if get_settings().demo_mode and user_id == demo.USER_ID:
            return db.get(User, user_id)
        return None
    # Checked on every request, so signing out and resetting a password act at once.
    return db.scalar(
        select(User)
        .join(AuthSession, AuthSession.user_id == User.id)
        .where(
            User.id == user_id,
            AuthSession.id == session_id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > datetime.now(UTC),
        )
    )


def verified_user(user: CurrentUser) -> User:
    """Until its address is confirmed an account can do nothing with workspaces: it may have
    been registered by someone who does not own the address."""
    if not (user.email_verified or get_settings().demo_mode):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Confirm your email address to continue.")
    return user


VerifiedUser = Annotated[User, Depends(verified_user)]


def current_membership(workspace_id: UUID, user: VerifiedUser, db: Db) -> Membership:
    """Gate for every /workspaces/{workspace_id} route.

    Responds 404 rather than 403 so outsiders cannot learn which workspace ids exist.
    """
    membership = db.get(Membership, (workspace_id, user.id))
    if membership is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workspace not found")
    return membership


CurrentMembership = Annotated[Membership, Depends(current_membership)]


def enforce(limit: Callable[..., int], *subject: str) -> None:
    try:
        wait = limit(*subject)
    except redis.RedisError:
        # Refuse rather than let requests to a metered service go uncounted.
        logger.exception("Could not check a rate limit")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The service is unavailable. Try again soon."
        ) from None
    if wait:
        if wait <= 90:
            when = f"{wait} seconds"
        elif wait < 3600:
            when = f"{round(wait / 60)} minutes"
        else:
            when = f"about {round(wait / 3600)} hours"
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"You have reached your limit. Try again in {when}.",
            headers={"Retry-After": str(wait)},
        )


def visitor(request: Request) -> str:
    """A pseudonym for the visitor's network, so that addresses are not stored."""
    header = get_settings().client_ip_header
    address = request.headers.get(header, "") if header else request.client and request.client.host
    try:
        ip = ipaddress.ip_address((address or "").strip())
        # One IPv6 customer holds at least a /64, so single addresses would be no limit at all.
        network = str(ipaddress.ip_network(f"{ip}/{32 if ip.version == 4 else 64}", strict=False))
    except ValueError:
        network = "unknown"
    return pseudonym("visitor", network)


Network = Annotated[str, Depends(visitor)]


def limit_subject(request: Request, membership: CurrentMembership) -> str:
    """Whom to count usage against. Demonstration visitors all share one account."""
    return visitor(request) if get_settings().demo_mode else str(membership.user_id)


LimitSubject = Annotated[str, Depends(limit_subject)]


def demo_guard(request: Request) -> None:
    """Runs before everything else on every route, including reading an upload."""
    if not get_settings().demo_mode:
        return
    if (request.method, request.scope["route"].path) not in demo.ALLOWED:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not available in this demonstration.")
    if not request.url.path.endswith("/health/live"):
        enforce(limits.for_requests, visitor(request))
