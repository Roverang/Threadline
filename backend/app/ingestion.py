"""Document processing, independent of how it is scheduled.

Tasks can be delivered more than once and a worker can die at any point. Each run therefore
claims the document with a fresh run_id, and only the latest claim may record a result.
"""

import logging
from dataclasses import dataclass
from uuid import UUID, uuid4

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.extraction import ExtractionError, extract
from app.models import Document, DocumentStatus
from app.storage import get_storage

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 4


class RetryLater(Exception):
    def __init__(self, attempt: int) -> None:
        super().__init__(f"attempt {attempt} failed")
        self.attempt = attempt


@dataclass(frozen=True)
class Claim:
    """A snapshot, because a rollback would reload a model and pick up a newer run_id."""

    document_id: UUID
    run_id: UUID
    attempt: int
    kind: str
    storage_key: str


def process(db: Session, document_id: UUID) -> None:
    """Extract a document's text. Raises RetryLater if it should be attempted again."""
    claim = _claim(db, document_id)
    if claim is None:
        return
    try:
        with get_storage().open(claim.storage_key) as file:
            text = extract(claim.kind, file)
        _finish(
            db,
            claim,
            status=DocumentStatus.READY,
            extracted_text=text,
            character_count=len(text),
        )
    except ExtractionError as error:
        _finish(db, claim, status=DocumentStatus.FAILED, error=str(error))
    except SoftTimeLimitExceeded:
        db.rollback()
        _finish(
            db, claim, status=DocumentStatus.FAILED, error="This document took too long to read."
        )
    except Exception as error:
        db.rollback()
        logger.warning(
            "Attempt %s on document %s failed", claim.attempt, document_id, exc_info=True
        )
        if claim.attempt >= MAX_ATTEMPTS:
            _finish(db, claim, status=DocumentStatus.FAILED, error=_GAVE_UP)
            return
        if _finish(db, claim, status=DocumentStatus.QUEUED):
            raise RetryLater(claim.attempt) from error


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
