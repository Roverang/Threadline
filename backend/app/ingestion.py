"""Document processing, independent of how it is scheduled.

Tasks can be delivered more than once and a worker can die at any point. A run holds a database
lock while it works, so duplicates wait instead of competing. Should that lock be lost, each run
has also claimed the document with a fresh run_id, and only the latest claim may record a result.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import UUID, uuid4

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.embeddings import EmbeddingRejected
from app.extraction import ExtractionError, extract
from app.indexing import Superseded, hold, index
from app.models import Document, DocumentStatus
from app.storage import get_storage

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 4


class RetryLater(Exception):
    def __init__(self, attempt: int, retry_after: float = 0) -> None:
        super().__init__(f"attempt {attempt} failed")
        self.attempt = attempt
        self.retry_after = retry_after


@dataclass(frozen=True)
class Claim:
    """A snapshot, because a rollback would reload a model and pick up a newer run_id."""

    document_id: UUID
    workspace_id: UUID
    run_id: UUID
    attempt: int
    kind: str
    storage_key: str


def process(db: Session, document_id: UUID) -> None:
    """Make a document searchable. Raises RetryLater if it should be attempted again."""
    with _exclusive(db, document_id) as acquired:
        if not acquired:
            # Not dropped: if the other run dies, this delivery may be the one that finishes.
            raise RetryLater(1)
        _process(db, document_id)


@contextmanager
def _exclusive(db: Session, document_id: UUID) -> Iterator[bool]:
    """Try to become the only run for a document.

    PostgreSQL releases the lock when the connection closes, so a killed worker cannot keep it.
    It belongs to a transaction, not a session, to be safe behind a connection pooler.
    """
    key = int.from_bytes(document_id.bytes[:8], signed=True)
    with db.get_bind().connect() as connection, connection.begin():
        yield connection.scalar(select(func.pg_try_advisory_xact_lock(key)))


def _process(db: Session, document_id: UUID) -> None:
    claim = _claim(db, document_id)
    if claim is None:
        return
    text = None
    progressed = False
    try:
        text = _read_text(db, claim)
        for _ in index(
            db,
            document_id=claim.document_id,
            workspace_id=claim.workspace_id,
            run_id=claim.run_id,
            kind=claim.kind,
            text=text,
        ):
            progressed = True
        _finish(db, claim, status=DocumentStatus.READY)
    except Superseded:
        db.rollback()
    except ExtractionError as error:
        db.rollback()
        _finish(db, claim, status=DocumentStatus.FAILED, error=str(error))
    except EmbeddingRejected:
        db.rollback()
        logger.exception("Embedding of document %s was rejected", document_id)
        _finish(
            db,
            claim,
            status=DocumentStatus.FAILED,
            error="Search indexing is not set up correctly. Contact an administrator.",
        )
    except Exception as error:
        db.rollback()
        if text is None and isinstance(error, SoftTimeLimitExceeded):
            _finish(
                db,
                claim,
                status=DocumentStatus.FAILED,
                error="This document took too long to read.",
            )
            return
        logger.warning(
            "Attempt %s on document %s failed", claim.attempt, document_id, exc_info=True
        )
        # A long document may need many runs because of rate and time limits. Only runs that
        # achieve nothing count towards the limit, so it still ends.
        attempt = 0 if progressed else claim.attempt
        if attempt >= MAX_ATTEMPTS:
            _finish(db, claim, status=DocumentStatus.FAILED, error=_GAVE_UP)
        elif _finish(db, claim, status=DocumentStatus.QUEUED, attempts=attempt):
            raise RetryLater(max(attempt, 1), getattr(error, "retry_after", 0)) from error


def _read_text(db: Session, claim: Claim) -> str:
    """The document's text, extracted on the first run and stored for later ones."""
    text = db.scalar(select(Document.extracted_text).where(Document.id == claim.document_id))
    db.commit()
    if text is not None:
        return text
    with get_storage().open(claim.storage_key) as file:
        text = extract(claim.kind, file)
    hold(db, claim.document_id, claim.run_id)
    db.execute(
        update(Document)
        .where(Document.id == claim.document_id)
        .values(extracted_text=text, character_count=len(text))
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return text


_GAVE_UP = "Processing failed after several attempts. Try again later."


def _claim(db: Session, document_id: UUID) -> Claim | None:
    document = db.scalar(select(Document).where(Document.id == document_id).with_for_update())
    # Deleted, or already settled by an earlier delivery of the same task.
    if document is None or document.status in (DocumentStatus.READY, DocumentStatus.FAILED):
        db.rollback()
        return None
    # Attempts are counted on claim, so a file that kills its worker cannot loop forever.
    if document.attempts >= MAX_ATTEMPTS:
        document.status = DocumentStatus.FAILED
        document.error = _GAVE_UP
        document.run_id = None
        db.commit()
        return None
    document.status = DocumentStatus.PROCESSING
    document.attempts += 1
    document.run_id = uuid4()
    claim = Claim(
        document_id=document.id,
        workspace_id=document.workspace_id,
        run_id=document.run_id,
        attempt=document.attempts,
        kind=document.kind,
        storage_key=document.storage_key,
    )
    db.commit()
    return claim


def _finish(db: Session, claim: Claim, **values) -> bool:
    """Record the outcome unless the document was deleted or claimed by a newer run."""
    result = db.execute(
        update(Document)
        .where(Document.id == claim.document_id, Document.run_id == claim.run_id)
        .values(run_id=None, **values)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return result.rowcount == 1
