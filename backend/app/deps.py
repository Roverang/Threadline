import hmac
import ipaddress
import logging
from collections.abc import Callable
from typing import Annotated
from uuid import UUID

import redis
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app import demo, limits
from app.config import get_settings
from app.db import Db
from app.models import Membership, User
from app.security import read_access_token

logger = logging.getLogger(__name__)
_bearer = HTTPBearer(auto_error=False)


def current_user(
    db: Db, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> User:
    user_id = read_access_token(credentials.credentials) if credentials else None
    user = db.get(User, user_id) if user_id else None
    if user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


CurrentUser = Annotated[User, Depends(current_user)]


def current_membership(workspace_id: UUID, user: CurrentUser, db: Db) -> Membership:
    """Gate for every /workspaces/{workspace_id} route.

    Responds 404 rather than 403 so outsiders cannot learn which workspace ids exist.
    """
    membership = db.get(Membership, (workspace_id, user.id))
    if membership is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workspace not found")
    return membership


CurrentMembership = Annotated[Membership, Depends(current_membership)]


def enforce(limit: Callable[[str], int], subject: str) -> None:
    try:
        wait = limit(subject)
    except redis.RedisError:
        # Refuse rather than let requests to a metered service go uncounted.
        logger.exception("Could not check a rate limit")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The service is unavailable. Try again soon."
        ) from None
    if wait:
        when = f"{wait} seconds" if wait <= 90 else f"about {round(wait / 3600) or 1} hours"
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
    key = get_settings().jwt_secret.get_secret_value().encode()
    return hmac.new(key, f"visitor:{network}".encode(), "sha256").hexdigest()[:32]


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
