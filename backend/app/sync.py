"""Brings a connection's documents into step with its source.

Nobody is given access to content that may be out of date: until a changed document has been
fetched, only those who could read it before and still may can read it.

Each run lists the whole selection, which is cheap: names, versions and readers, without
content. Removals and changes of permission are applied at once, before anything slow, and then
only new or changed content is fetched. Nothing is deleted unless the list is complete.

A run can be interrupted anywhere and repeated: whatever was stored is not fetched again.
Large imports are divided into several runs.
"""

import hashlib
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from io import BytesIO
from uuid import UUID, uuid4

import httpx
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app import connectors, crypto
from app.config import get_settings
from app.connectors.base import (
    Api,
    ConnectorError,
    Item,
    NotFound,
    RateLimited,
    Revoked,
    Tokens,
    Transient,
    Unauthorized,
)
from app.db import exclusive
from app.extraction import InvalidFile, clean_filename, detect_kind
from app.models import (
    Connection,
    ConnectionStatus,
    Document,
    DocumentPrincipal,
    DocumentStatus,
    Visibility,
)
from app.storage import StorageError, get_storage

logger = logging.getLogger(__name__)

BUDGET_SECONDS = 60  # fetching, per task; must leave room below the task time limit
MAX_FAILURES = 5
CYCLE_LIFETIME = timedelta(hours=6)  # an unfinished sync older than this starts over

Schedule = Callable[[UUID], bool]  # queues a stored document for processing


class Later(Exception):
    """Not finished: run again after `countdown` seconds."""

    def __init__(self, countdown: float) -> None:
        super().__init__(f"continue in {countdown:.0f} s")
        self.countdown = countdown


class _Outdated(Exception):
    """The connection was disconnected or its selection changed during the run."""


# --- credentials ----------------------------------------------------------------------------


def _keys() -> str:
    keys = get_settings().connector_encryption_keys
    if keys is None:
        raise crypto.Unreadable
    return keys.get_secret_value()


def store_tokens(connection: Connection, tokens: Tokens) -> None:
    connection.credentials = crypto.encrypt(_keys(), str(connection.id), vars(tokens))


def _stored_tokens(db: Session, connection_id: UUID, *, lock: bool = False) -> Tokens:
    query = select(Connection.credentials).where(Connection.id == connection_id)
    value = db.scalar(query.with_for_update() if lock else query)
    if value is None:
        raise _Outdated
    return Tokens(**crypto.decrypt(_keys(), str(connection_id), value))


def open_api(db: Session, connection: Connection, client: httpx.Client) -> Api:
    """Requests to the connection's source. Renewed tokens are stored before they are used."""
    connector = connectors.REGISTRY[connection.provider]
    connection_id = connection.id
    tokens = _stored_tokens(db, connection_id)
    db.commit()

    def renew(current: Tokens) -> Tokens:
        # Locked, so that a refresh token that works once is not spent twice.
        stored = _stored_tokens(db, connection_id, lock=True)
        if stored.access == current.access:
            stored = connector.refresh(client, stored)
            db.execute(
                update(Connection)
                .where(Connection.id == connection_id)
                .values(credentials=crypto.encrypt(_keys(), str(connection_id), vars(stored)))
            )
        db.commit()
        return stored

    return Api(tokens, client, renew, connector.raise_for)


# --- running --------------------------------------------------------------------------------


def run(db: Session, connection_id: UUID, schedule: Schedule) -> None:
    """Synchronize or, once disconnected, purge. Raises Later if there is more to do."""
    with exclusive(db, connection_id) as acquired:
        if not acquired:
            raise Later(30)
        connection = db.get(Connection, connection_id, populate_existing=True)
        if connection is None:
            return
        if connection.status == ConnectionStatus.DISCONNECTED:
            _purge(db, connection)
        elif connection.status == ConnectionStatus.ACTIVE:
            _guarded(db, connection, schedule)


def _guarded(db: Session, connection: Connection, schedule: Schedule) -> None:
    connection_id, provider = connection.id, connection.provider
    title = connectors.REGISTRY[provider].title if provider in connectors.REGISTRY else provider
    try:
        if not connectors.enabled(provider):
            raise ConnectorError(f"{title} is not configured on this server.")
        _sync(db, connection, schedule)
    except Later:
        _record(db, connection_id, queued_at=func.now())
        raise
    except _Outdated:
        db.rollback()  # whoever changed it queued a new run
    except RateLimited as error:
        db.rollback()
        message = f"{title} asked to slow down. Synchronization will continue."
        _record(db, connection_id, error=message, queued_at=func.now())
        raise Later(error.retry_after) from error
    except (Revoked, Unauthorized):
        db.rollback()
        _end(
            db,
            connection_id,
            status=ConnectionStatus.REVOKED,
            credentials=None,
            error=f"{title} no longer accepts this authorization. Connect again.",
        )
    # Counted too: if listing alone outlasts a task, repeating it would never end.
    except (Transient, StorageError, SoftTimeLimitExceeded) as error:
        db.rollback()
        logger.warning("Synchronizing connection %s failed", connection_id, exc_info=True)
        failures = db.get_one(Connection, connection_id).failures + 1
        if failures < MAX_FAILURES:
            _record(db, connection_id, failures=failures, queued_at=func.now())
            raise Later(min(30 * 2**failures, 600)) from error
        _end(
            db,
            connection_id,
            error=f"Synchronizing with {title} failed repeatedly. It will be tried again.",
        )
    except crypto.Unreadable:
        db.rollback()
        logger.error("Credentials of connection %s cannot be decrypted", connection_id)
        _end(db, connection_id, error="The stored authorization cannot be read. Connect again.")
    except ConnectorError as error:
        db.rollback()
        logger.warning("Synchronizing connection %s failed", connection_id, exc_info=True)
        _end(db, connection_id, error=str(error)[:300])
    except Exception:
        db.rollback()
        logger.exception("Synchronizing connection %s failed", connection_id)
        _end(db, connection_id, error="Synchronization failed. It will be tried again.")


def _record(db: Session, connection_id: UUID, **values) -> None:
    """Unless the connection was disconnected meanwhile."""
    db.execute(
        update(Connection)
        .where(Connection.id == connection_id, Connection.status == ConnectionStatus.ACTIVE)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    db.commit()


def _end(db: Session, connection_id: UUID, **values) -> None:
    _record(db, connection_id, cycle_started_at=None, finished_at=func.now(), failures=0, **values)


def abandon(db: Session, connection_id: UUID, reason: str) -> None:
    """Give up on a run that cannot be continued."""
    _end(db, connection_id, error=reason)


def _sync(db: Session, connection: Connection, schedule: Schedule) -> None:
    deadline = time.monotonic() + BUDGET_SECONDS
    connection_id = connection.id
    connector = connectors.REGISTRY[connection.provider]
    selection = list(connection.selection)
    owner = f"user:{connection.user_id}"
    now = datetime.now(UTC)
    cycle = connection.cycle_started_at
    if cycle is None or cycle < now - CYCLE_LIFETIME:
        cycle = now
        connection.cycle_started_at, connection.warning = cycle, None
    db.commit()

    with connectors.client() as client:
        api = open_api(db, connection, client)
        items: dict[str, Item] = {}
        if selection:
            for item in connector.items(api, selection, owner):
                items[item.external_id] = item
                if len(items) > get_settings().connector_max_items:
                    raise ConnectorError("The selection has too many documents. Choose fewer.")
        known = _apply_listing(db, connection_id, selection, items, cycle)

        stored = skipped = 0
        for item in items.values():
            if _is_current(item, *known.get(item.external_id, (None, None)), cycle):
                continue
            # At least one document per run, so that repeating always gets further.
            if stored and time.monotonic() > deadline:
                raise Later(1)
            try:
                data = item.fetch()
            except NotFound:
                data = None  # deleted since it was listed
            except (Transient, Revoked, Unauthorized):
                raise
            except ConnectorError:
                # For instance downloading was forbidden. A copy from before is removed.
                logger.warning("Could not fetch an item of %s", connection_id, exc_info=True)
                skipped += 1
                data = None
            outcome = _store(db, connection_id, selection, item, data, schedule)
            stored += outcome == "stored"
            skipped += outcome == "skipped"

    warning = None
    if skipped:
        warning = f"{skipped} could not be imported: too large, empty or not readable."
    _end(db, connection_id, error=None, warning=warning, last_synced_at=func.now())


def _current(db: Session, connection_id: UUID, selection: list[str]) -> Connection:
    """The connection, locked until the transaction ends."""
    connection = db.get(Connection, connection_id, with_for_update=True, populate_existing=True)
    if (
        connection is None
        or connection.status != ConnectionStatus.ACTIVE
        or connection.selection != selection
    ):
        raise _Outdated
    return connection


def _is_current(
    item: Item, version: str | None, checked_at: datetime | None, cycle: datetime
) -> bool:
    """Whether the stored content is known to be what the source has now."""
    if checked_at is None:
        return False
    return checked_at >= cycle or (item.version is not None and item.version[:255] == version)


def _set_readers(db: Session, document_id: UUID, item: Item, *, narrow_only: bool = False) -> None:
    """Make the document's readers those the item states, or with `narrow_only` only remove."""
    wanted = {principal[:400]: expires for principal, expires in item.principals.items()}
    mine = DocumentPrincipal.document_id == document_id
    current = db.execute(
        select(DocumentPrincipal.principal, DocumentPrincipal.expires_at).where(mine)
    )
    existing = dict(current.all())
    if narrow_only:
        wanted = {principal: ends for principal, ends in wanted.items() if principal in existing}
    if existing == wanted:
        return
    db.execute(delete(DocumentPrincipal).where(mine))
    db.add_all(
        DocumentPrincipal(document_id=document_id, principal=principal, expires_at=expires)
        for principal, expires in wanted.items()
    )


def _filename(title: str) -> str:
    """A source's titles are not paths, and may be longer than a filename."""
    return clean_filename(title.replace("/", "-").replace("\\", "-")[-255:])


def _apply_listing(
    db: Session,
    connection_id: UUID,
    selection: list[str],
    items: dict[str, Item],
    cycle: datetime,
) -> dict[str, tuple[str | None, datetime | None]]:
    """Apply what the list alone tells: who may read, names, and what is gone.

    Returns the version and time of the last check of each document already here.
    """
    connection = _current(db, connection_id, selection)
    known, gone = {}, []
    for document in db.scalars(select(Document).where(Document.connection_id == connection_id)):
        item = items.get(document.external_id)
        if item is None:
            gone.append(document.id)
            continue
        known[document.external_id] = (document.external_version, document.checked_at)
        current = _is_current(item, document.external_version, document.checked_at, cycle)
        _set_readers(db, document.id, item, narrow_only=not current)
        try:
            name = _filename(item.name)
        except InvalidFile:
            name = document.filename
        if name != document.filename:
            db.execute(
                update(Document)
                .where(Document.id == document.id)
                .values(filename=name, updated_at=Document.updated_at)
            )
    # Hidden in the same transaction, before deleting files, which can fail.
    if gone:
        db.execute(delete(DocumentPrincipal).where(DocumentPrincipal.document_id.in_(gone)))
    connection.confirmed_at = func.now()
    db.commit()
    for document_id in gone:
        _delete(db, document_id)
    return known


def _delete(db: Session, document_id: UUID) -> None:
    document = db.get(Document, document_id, with_for_update=True, populate_existing=True)
    if document is not None:
        get_storage().delete(document.storage_key)  # first, so that no file is left behind
        db.delete(document)
    db.commit()


def _store(
    db: Session,
    connection_id: UUID,
    selection: list[str],
    item: Item,
    data: bytes | None,
    schedule: Schedule,
) -> str:
    """Create or update one document. Returns 'stored', 'skipped' or 'removed'."""
    existing = db.scalar(
        select(Document).where(
            Document.connection_id == connection_id, Document.external_id == item.external_id
        )
    )
    name = kind = None
    if data is not None and 0 < len(data) <= get_settings().max_upload_bytes:
        try:
            name = _filename(item.name)
            kind = detect_kind(name, BytesIO(data))
        except InvalidFile:
            kind = None
    if kind is None:
        # Whatever was imported before no longer reflects the source.
        db.commit()
        if existing is not None:
            _delete(db, existing.id)
        return "removed" if data is None else "skipped"

    digest = hashlib.sha256(data).hexdigest()
    changed = existing is None or (existing.content_hash, existing.kind) != (digest, kind)
    connection = _current(db, connection_id, selection)
    document = existing or Document(
        id=uuid4(),
        workspace_id=connection.workspace_id,
        connection_id=connection_id,
        source=connection.provider,
        external_id=item.external_id,
        visibility=Visibility.RESTRICTED,
    )
    document.external_version = item.version and item.version[:255]
    document.checked_at = datetime.now(UTC)
    if changed:
        get_storage().put(document.storage_key, BytesIO(data))
        document.filename, document.kind = name, kind
        document.size_bytes, document.content_hash = len(data), digest
        document.status, document.attempts, document.error = DocumentStatus.QUEUED, 0, None
        # Any run still working on the old content now records nothing.
        document.run_id = document.extracted_text = document.character_count = None
        document.updated_at = func.now()
    if existing is None:
        db.add(document)
        db.flush()
    _set_readers(db, document.id, item)
    db.commit()
    if changed and not schedule(document.id):
        db.execute(
            update(Document)
            .where(Document.id == document.id)
            .values(
                status=DocumentStatus.FAILED,
                error="Processing could not be started. Try again.",
            )
        )
        db.commit()
    return "stored"


def _purge(db: Session, connection: Connection) -> None:
    """Remove a disconnected connection, its documents and its authorization."""
    connector = connectors.REGISTRY.get(connection.provider)
    # Providers revoke by user or installation, which other connections may be relying on.
    shared = db.scalar(
        select(Connection.id)
        .where(
            Connection.id != connection.id,
            Connection.provider == connection.provider,
            Connection.account_id == connection.account_id,
            Connection.status == ConnectionStatus.ACTIVE,
        )
        .limit(1)
    )
    if connector and shared is None and connection.credentials:
        try:
            with connectors.client() as client:
                connector.revoke(client, _stored_tokens(db, connection.id))
        except Exception:  # the authorization can still be removed at the provider
            logger.warning("Could not revoke connection %s", connection.id, exc_info=True)
    connection_id = connection.id
    documents = db.scalars(select(Document.id).where(Document.connection_id == connection_id)).all()
    db.commit()
    for document_id in documents:
        try:
            _delete(db, document_id)
        except StorageError as error:
            db.rollback()
            raise Later(60) from error
    db.execute(delete(Connection).where(Connection.id == connection_id))
    db.commit()


def due(db: Session) -> list[UUID]:
    """Connections to queue now: those not attempted for an interval, and those to purge."""
    interval = timedelta(minutes=get_settings().connector_sync_minutes)
    ids = db.scalars(
        select(Connection.id).where(
            or_(
                Connection.status == ConnectionStatus.DISCONNECTED,
                (Connection.status == ConnectionStatus.ACTIVE)
                & or_(
                    Connection.queued_at.is_(None),
                    Connection.queued_at < datetime.now(UTC) - interval,
                ),
            )
        )
    ).all()
    db.execute(update(Connection).where(Connection.id.in_(ids)).values(queued_at=func.now()))
    db.commit()
    return list(ids)
