import hashlib
import logging
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, BinaryIO
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, func, select, update

from app import members
from app.access import readable
from app.config import get_settings
from app.db import Db
from app.deps import CurrentMembership
from app.extraction import InvalidFile, clean_filename, detect_kind
from app.models import (
    Document,
    DocumentGrant,
    DocumentStatus,
    Membership,
    Role,
    Visibility,
)
from app.schemas import AccessIn, AccessOut, DocumentOut, DocumentPage
from app.storage import StorageError, get_storage, temporary_file
from app.worker import enqueue

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/workspaces/{workspace_id}/documents", tags=["documents"])

# After this long without progress the task is presumed lost and may be queued again. It must
# exceed the task time limit and the longest retry delay.
STALE_AFTER = timedelta(minutes=15)

MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "md": "text/plain; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
}


@dataclass
class Upload:
    file: BinaryIO
    size: int
    content_hash: str


async def receive_upload(
    request: Request, membership: CurrentMembership, db: Db
) -> AsyncIterator[Upload]:
    """Stream the raw request body to a scratch file.

    The body is sent as is, not as a multipart form. A form would be written to disk in full
    before the membership check and the size limit had a chance to reject it.
    """
    await run_in_threadpool(db.commit)  # do not hold a connection during a slow upload
    limit = get_settings().max_upload_bytes
    too_large = HTTPException(
        status.HTTP_413_CONTENT_TOO_LARGE,
        f"Files can be at most {get_settings().max_upload_mb} MB.",
    )
    declared = request.headers.get("content-length", "")
    if declared.isdecimal() and int(declared) > limit:
        raise too_large

    digest = hashlib.sha256()
    size = 0
    with temporary_file() as file:
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise too_large
            digest.update(chunk)
            file.write(chunk)
        yield Upload(file, size, digest.hexdigest())


def _is_stale(document: Document) -> bool:
    return document.updated_at < datetime.now(UTC) - STALE_AFTER


def _can_retry(document: Document) -> bool:
    if get_settings().demo_mode:
        return False
    return document.status == DocumentStatus.FAILED or (
        document.status != DocumentStatus.READY and _is_stale(document)
    )


def _can_manage(document: Document, membership: Membership) -> bool:
    """Whether the member may delete it and decide who reads it."""
    # An imported document is deleted and shared where it came from.
    if get_settings().demo_mode or document.connection_id is not None:
        return False
    return membership.role != Role.MEMBER or document.uploaded_by == membership.user_id


def _out(document: Document, membership: Membership) -> DocumentOut:
    return DocumentOut(
        id=document.id,
        filename=document.filename,
        kind=document.kind,
        size_bytes=document.size_bytes,
        status=document.status,
        error=document.error,
        character_count=document.character_count,
        can_retry=_can_retry(document),
        visibility=document.visibility,
        source=document.source,
        can_delete=_can_manage(document, membership),
        can_share=_can_manage(document, membership),
        created_at=document.created_at,
        updated_at=document.updated_at,
    )


def _schedule(db: Db, document: Document) -> None:
    if not enqueue(document.id):
        document.status = DocumentStatus.FAILED
        document.error = "Processing could not be started. Try again."
        db.commit()
    db.refresh(document)


def _duplicate(db: Db, membership: Membership, content_hash: str) -> HTTPException | None:
    """Looks only at documents the uploader can read, so that a refusal reveals nothing."""
    filename = db.scalar(
        select(Document.filename)
        .where(
            Document.workspace_id == membership.workspace_id,
            Document.content_hash == content_hash,
            # Imported copies come and go with their source, so they do not count.
            Document.connection_id.is_(None),
            readable(membership.user_id),
        )
        .limit(1)
    )
    if filename is None:
        return None
    return HTTPException(
        status.HTTP_409_CONFLICT, f"This file is already in the workspace as “{filename}”."
    )


@router.post("", status_code=status.HTTP_201_CREATED)
def upload_document(
    filename: Annotated[str, Query(max_length=1000)],
    upload: Annotated[Upload, Depends(receive_upload)],
    membership: CurrentMembership,
    db: Db,
    # Set with the upload, so a confidential file is never visible to all, even briefly.
    visibility: Visibility = Visibility.WORKSPACE,
) -> DocumentOut:
    if upload.size == 0:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The file is empty.")
    try:
        name = clean_filename(filename)
        kind = detect_kind(name, upload.file)
    except InvalidFile as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from None

    if duplicate := _duplicate(db, membership, upload.content_hash):
        raise duplicate

    document = Document(
        id=uuid4(),
        workspace_id=membership.workspace_id,
        uploaded_by=membership.user_id,
        filename=name,
        visibility=visibility,
        kind=kind,
        size_bytes=upload.size,
        content_hash=upload.content_hash,
    )
    key = document.storage_key
    try:
        get_storage().put(key, upload.file)
    except StorageError:
        logger.exception("Could not store an upload")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The file could not be stored. Try again."
        ) from None
    try:
        _record(db, membership, document)
    except Exception:
        db.rollback()
        _discard(key)
        raise
    _schedule(db, document)
    return _out(document, membership)


def _record(db: Db, membership: Membership, document: Document) -> None:
    """Add the document, one upload to a workspace at a time.

    Storing took a while: the uploader may have been removed, or the same file added.
    """
    members.lock(db, membership.workspace_id)
    if members.find(db, membership.workspace_id, membership.user_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workspace not found")
    if duplicate := _duplicate(db, membership, document.content_hash):
        raise duplicate
    db.add(document)
    db.commit()


def _discard(key: str) -> None:
    try:
        get_storage().delete(key)
    except StorageError:
        logger.exception("Orphaned file left in storage: %s", key)


@router.get("")
def list_documents(
    membership: CurrentMembership,
    db: Db,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> DocumentPage:
    mine = (Document.workspace_id == membership.workspace_id, readable(membership.user_id))
    documents = db.scalars(
        select(Document)
        .where(*mine)
        .order_by(Document.created_at.desc(), Document.id)
        .limit(limit)
        .offset(offset)
    )
    return DocumentPage(
        items=[_out(document, membership) for document in documents],
        total=db.scalar(select(func.count()).select_from(Document).where(*mine)),
        max_upload_bytes=get_settings().max_upload_bytes,
    )


def _get(db: Db, membership: Membership, document_id: UUID, *, lock: bool = False) -> Document:
    """The document, if the member may read it. One they may not does not exist to them."""
    query = select(Document).where(
        Document.id == document_id,
        Document.workspace_id == membership.workspace_id,
        readable(membership.user_id),
    )
    document = db.scalar(query.with_for_update() if lock else query)
    if document is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return document


@router.get("/{document_id}")
def get_document(document_id: UUID, membership: CurrentMembership, db: Db) -> DocumentOut:
    return _out(_get(db, membership, document_id), membership)


@router.get("/{document_id}/file")
def download_document(
    document_id: UUID, membership: CurrentMembership, db: Db
) -> StreamingResponse:
    document = _get(db, membership, document_id)
    db.commit()  # do not hold a connection during a slow download
    try:
        file = get_storage().open(document.storage_key)
    except StorageError:
        logger.exception("Could not read document %s", document_id)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The file could not be read. Try again."
        ) from None

    def content() -> Iterator[bytes]:
        with file:
            while block := file.read(64 * 1024):
                yield block

    return StreamingResponse(
        content(),
        media_type=MEDIA_TYPES[document.kind],
        headers={
            # Uploaded content must never be rendered as a page of this site.
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(document.filename)}",
            "Content-Length": str(document.size_bytes),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.post("/{document_id}/retry")
def retry_document(document_id: UUID, membership: CurrentMembership, db: Db) -> DocumentOut:
    document = _get(db, membership, document_id, lock=True)
    if not _can_retry(document):
        raise HTTPException(status.HTTP_409_CONFLICT, "This document does not need a retry.")
    document.status = DocumentStatus.QUEUED
    document.error = None
    document.attempts = 0
    document.run_id = None
    document.updated_at = func.now()  # even if nothing above changed
    db.commit()
    _schedule(db, document)
    return _out(document, membership)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(document_id: UUID, membership: CurrentMembership, db: Db) -> None:
    document = _get(db, membership, document_id, lock=True)
    _refuse_imported(document)
    if not _can_manage(document, membership):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only the uploader or a workspace admin can delete this."
        )
    # File first: if this fails the document stays listed and the user can try again, instead
    # of the file lingering unseen in storage.
    try:
        get_storage().delete(document.storage_key)
    except StorageError:
        logger.exception("Could not delete document %s", document_id)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The file could not be deleted. Try again."
        ) from None
    db.delete(document)
    db.commit()


def _refuse_imported(document: Document) -> None:
    if document.connection_id is not None:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "This document is imported. Change it in its source, or disconnect the source.",
        )


def _managed(db: Db, membership: Membership, document_id: UUID, *, lock: bool) -> Document:
    document = _get(db, membership, document_id, lock=lock)
    _refuse_imported(document)
    if not _can_manage(document, membership):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only the uploader or a workspace admin can share this."
        )
    return document


def _access(db: Db, document: Document) -> AccessOut:
    grants = db.scalars(
        select(DocumentGrant.user_id)
        .where(DocumentGrant.document_id == document.id)
        .order_by(DocumentGrant.user_id)
    )
    return AccessOut(visibility=document.visibility, user_ids=grants.all())


@router.get("/{document_id}/access")
def get_access(document_id: UUID, membership: CurrentMembership, db: Db) -> AccessOut:
    return _access(db, _managed(db, membership, document_id, lock=False))


@router.put("/{document_id}/access")
def set_access(
    document_id: UUID, body: AccessIn, membership: CurrentMembership, db: Db
) -> AccessOut:
    # Membership cannot change while the grants are written.
    members.lock(db, membership.workspace_id)
    current = members.find(db, membership.workspace_id, membership.user_id)
    if current is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workspace not found")
    document = _managed(db, current, document_id, lock=True)

    wanted = set(body.user_ids) if body.visibility == Visibility.RESTRICTED else set()
    found = select(func.count()).where(
        Membership.workspace_id == document.workspace_id, Membership.user_id.in_(wanted)
    )
    if db.scalar(found) != len(wanted):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Documents can only be shared with members of this workspace.",
        )
    db.execute(
        update(Document)
        .where(Document.id == document.id)
        # Unchanged, as it says when processing last made progress.
        .values(visibility=body.visibility, updated_at=Document.updated_at)
    )
    db.execute(delete(DocumentGrant).where(DocumentGrant.document_id == document.id))
    db.add_all(
        DocumentGrant(document_id=document.id, workspace_id=document.workspace_id, user_id=user_id)
        for user_id in wanted
    )
    db.commit()
    db.refresh(document)
    return _access(db, document)
