"""Connecting external sources. Each member connects their own accounts.

Only the person who connected an account sees what it contains and chooses what to import.
They, and owners and admins, can disconnect it, which removes everything it imported.
"""

import logging
from datetime import timedelta
from hmac import compare_digest
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response, status
from fastapi.responses import RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select

from app import connectors, limits, members, sync
from app.config import get_settings
from app.connectors.base import ConnectorError, RateLimited, Revoked, Transient, Unauthorized
from app.db import Db
from app.deps import CurrentMembership, enforce, signed_in_user
from app.models import Connection, ConnectionStatus, Role, User
from app.schemas import (
    AuthorizeOut,
    ConnectionOut,
    ConnectorsOut,
    ProviderOut,
    ResourceOut,
    SelectionIn,
)
from app.security import new_secret, read_access_token, read_token, sign_token
from app.worker import enqueue_sync

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/workspaces/{workspace_id}/connectors", tags=["connectors"])
# Where providers send the browser back, which carries no access token.
callbacks = APIRouter(prefix="/connectors", tags=["connectors"])

COOKIE = "connector_oauth"
COOKIE_PATH = "/api/v1/connectors"
AUDIENCE = "threadline-connector"
LIFETIME = timedelta(minutes=10)
_NOT_FOUND = HTTPException(status.HTTP_404_NOT_FOUND, "Connection not found")


def _out(connection: Connection, owner: str | None, user_id: UUID) -> ConnectionOut:
    connector = connectors.REGISTRY.get(connection.provider)
    queued, finished = connection.queued_at, connection.finished_at
    waiting = queued is not None and (finished is None or queued > finished)
    return ConnectionOut(
        id=connection.id,
        provider=connection.provider,
        title=connector.title if connector else connection.provider,
        account=connection.account_label,
        owner=owner,
        mine=connection.user_id == user_id,
        status=connection.status,
        syncing=connection.status == ConnectionStatus.ACTIVE
        and (connection.cycle_started_at is not None or waiting),
        selected=len(connection.selection),
        last_synced_at=connection.last_synced_at,
        error=connection.error,
        warning=connection.warning,
    )


@router.get("")
def list_connections(membership: CurrentMembership, db: Db) -> ConnectorsOut:
    query = (
        select(Connection, User.name)
        .join(User, User.id == Connection.user_id)
        .where(
            Connection.workspace_id == membership.workspace_id,
            Connection.status != ConnectionStatus.DISCONNECTED,
        )
        .order_by(Connection.created_at, Connection.id)
    )
    if membership.role == Role.MEMBER:
        query = query.where(Connection.user_id == membership.user_id)
    return ConnectorsOut(
        providers=[
            ProviderOut(id=provider, title=connector.title)
            for provider, connector in connectors.REGISTRY.items()
            if connectors.enabled(provider)
        ],
        connections=[_out(row, name, membership.user_id) for row, name in db.execute(query)],
    )


@router.post("/{provider}")
def connect(
    provider: str,
    membership: CurrentMembership,
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(HTTPBearer())],
    response: Response,
) -> AuthorizeOut:
    """Start authorizing. The browser then goes to the returned address."""
    if not connectors.enabled(provider):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This source is not available.")
    enforce(limits.for_connector, str(membership.user_id))
    user_id, session_id = read_access_token(credentials.credentials)
    state, verifier = new_secret(), new_secret()
    claims = {
        "state": state,
        "verifier": verifier,
        "provider": provider,
        "workspace": str(membership.workspace_id),
        "user": str(user_id),
        "sid": str(session_id),
    }
    # Only the browser that started can finish, so nobody can be made to attach their account
    # to another person's workspace.
    response.set_cookie(
        COOKIE,
        sign_token(claims, audience=AUDIENCE, lifetime=LIFETIME),
        max_age=int(LIFETIME.total_seconds()),
        path=COOKIE_PATH,
        httponly=True,
        secure=get_settings().secure_cookies,
        samesite="lax",
    )
    url = connectors.REGISTRY[provider].authorize_url(
        state, verifier, connectors.redirect_uri(provider)
    )
    return AuthorizeOut(authorize_url=url)


@callbacks.get("/{provider}/callback")
def callback(
    provider: str,
    db: Db,
    code: str | None = None,
    state: str | None = None,
    pending: Annotated[str | None, Cookie(alias=COOKIE)] = None,
) -> RedirectResponse:
    settings = get_settings()

    def finish(path: str) -> RedirectResponse:
        response = RedirectResponse(settings.public_url + path, status.HTTP_302_FOUND)
        response.delete_cookie(COOKIE, path=COOKIE_PATH)
        return response

    claims = read_token(pending, audience=AUDIENCE) if pending else None
    if not claims or claims.get("provider") != provider or not connectors.enabled(provider):
        return finish("/")
    workspace_id, user_id = UUID(claims["workspace"]), UUID(claims["user"])
    back = f"/workspaces/{workspace_id}"
    failed = finish(f"{back}?connection=failed")
    if not (code and state) or not compare_digest(state.encode(), claims["state"].encode()):
        return failed
    # Signed out or removed since starting?
    user = signed_in_user(db, user_id, UUID(claims["sid"]))
    if user is None or members.find(db, workspace_id, user_id) is None:
        return failed
    db.commit()

    connector = connectors.REGISTRY[provider]
    try:
        with connectors.client() as client:
            tokens, account = connector.exchange(
                client, code, claims["verifier"], connectors.redirect_uri(provider)
            )
    except ConnectorError:
        logger.warning("Connecting %s failed", provider, exc_info=True)
        return failed

    members.lock(db, workspace_id)
    if members.find(db, workspace_id, user_id) is None:
        return failed
    connection = db.scalar(
        select(Connection)
        .where(
            Connection.workspace_id == workspace_id,
            Connection.user_id == user_id,
            Connection.provider == provider,
        )
        .with_for_update()
    )
    if connection is None:
        connection = Connection(
            id=uuid4(),
            workspace_id=workspace_id,
            user_id=user_id,
            provider=provider,
            account_id=account.id,
            selection=[],
        )
        db.add(connection)
    elif connection.account_id != account.id:
        # Its documents belong to the other account.
        return finish(f"{back}?connection=other-account")
    elif connection.status == ConnectionStatus.REVOKED:
        # Nothing is shown again until the source has said who may read it now.
        connection.confirmed_at = None
    connection.account_label = account.label[:320]
    connection.status, connection.error = ConnectionStatus.ACTIVE, None
    sync.store_tokens(connection, tokens)
    db.commit()
    if connection.selection:
        _queue(db, connection)
    return finish(f"{back}?connection=done")


def _get(db: Db, membership: CurrentMembership, connection_id: UUID) -> Connection:
    connection = db.scalar(
        select(Connection)
        .where(
            Connection.id == connection_id,
            Connection.workspace_id == membership.workspace_id,
            Connection.status != ConnectionStatus.DISCONNECTED,
        )
        .with_for_update()
    )
    if connection is None or (
        membership.role == Role.MEMBER and connection.user_id != membership.user_id
    ):
        raise _NOT_FOUND
    return connection


def _mine(db: Db, membership: CurrentMembership, connection_id: UUID) -> Connection:
    """For what shows or changes the contents of the account."""
    connection = _get(db, membership, connection_id)
    if connection.user_id != membership.user_id:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only the person who connected this account can do that."
        )
    if connection.status != ConnectionStatus.ACTIVE:
        raise HTTPException(status.HTTP_409_CONFLICT, "Connect the account again first.")
    if not connectors.enabled(connection.provider):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This source is not available.")
    enforce(limits.for_connector, str(membership.user_id))
    db.commit()  # release the lock before talking to the provider
    return connection


def _resources(db: Db, connection: Connection) -> list:
    email = db.scalar(select(User.email).where(User.id == connection.user_id))
    connector = connectors.REGISTRY[connection.provider]
    try:
        with connectors.client() as client:
            return connector.resources(sync.open_api(db, connection, client), email)
    except (Revoked, Unauthorized):
        db.rollback()
        sync.abandon(db, connection.id, "The authorization was revoked. Connect again.")
        raise HTTPException(
            status.HTTP_409_CONFLICT, "The authorization was revoked. Connect again."
        ) from None
    except RateLimited as error:
        db.rollback()
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"{connector.title} asked to slow down. Try again shortly.",
            headers={"Retry-After": str(int(error.retry_after))},
        ) from None
    except ConnectorError as error:
        db.rollback()
        logger.warning("Listing %s failed", connection.id, exc_info=True)
        message = f"{connector.title} is unavailable. Try again."
        if not isinstance(error, Transient):
            message = str(error)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, message) from None


@router.get("/{connection_id}/resources")
def list_resources(connection_id: UUID, membership: CurrentMembership, db: Db) -> list[ResourceOut]:
    connection = _mine(db, membership, connection_id)
    selected = set(connection.selection)
    return [
        ResourceOut(id=found.id, name=found.name, selected=found.id in selected)
        for found in _resources(db, connection)
    ]


def _queue(db: Db, connection: Connection) -> None:
    connection.queued_at = func.now()
    db.commit()
    if not enqueue_sync(connection.id):
        sync.abandon(db, connection.id, "Synchronization could not be started. Try again.")


@router.put("/{connection_id}/selection", status_code=status.HTTP_204_NO_CONTENT)
def select_resources(
    connection_id: UUID, body: SelectionIn, membership: CurrentMembership, db: Db
) -> None:
    connection = _mine(db, membership, connection_id)
    wanted = sorted(set(body.ids))
    # Anything no longer offered can be removed, but not added.
    added = set(wanted) - set(connection.selection)
    if added and not added <= {found.id for found in _resources(db, connection)}:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "That is not available to this account."
        )
    connection = _get(db, membership, connection_id)
    connection.selection, connection.cycle_started_at = wanted, None
    _queue(db, connection)


@router.post("/{connection_id}/sync", status_code=status.HTTP_202_ACCEPTED)
def sync_now(connection_id: UUID, membership: CurrentMembership, db: Db) -> None:
    _mine(db, membership, connection_id)
    _queue(db, _get(db, membership, connection_id))


@router.delete("/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
def disconnect(connection_id: UUID, membership: CurrentMembership, db: Db) -> None:
    connection = _get(db, membership, connection_id)
    # Hidden from this moment. The files and the authorization are removed by the worker.
    connection.status, connection.user_id = ConnectionStatus.DISCONNECTED, None
    db.commit()
    enqueue_sync(connection_id)  # if this fails, the schedule picks it up
