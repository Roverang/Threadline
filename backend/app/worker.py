"""Celery application. Start a worker with: celery -A app.worker worker"""

import logging
from uuid import UUID

from celery import Celery
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine
from app.ingestion import RetryLater, process

logger = logging.getLogger(__name__)
settings = get_settings()

celery_app = Celery("threadline", broker=settings.redis_url or "memory://")
celery_app.conf.update(
    task_always_eager=settings.tasks_eager,
    task_ignore_result=True,  # progress lives in the documents table
    # Acknowledge after the work, so a task survives its worker. Processing is idempotent.
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_soft_time_limit=120,
    task_time_limit=150,
    broker_connection_retry_on_startup=True,
    broker_transport_options={"socket_connect_timeout": 3},
)


@celery_app.task(name="process_document", bind=True, max_retries=10)
def process_document(self, document_id: str) -> None:
    delay = get_settings().task_retry_seconds
    try:
        with Session(get_engine(), expire_on_commit=False) as db:
            process(db, UUID(document_id))
    except RetryLater as error:
        raise self.retry(countdown=delay * 2 ** (error.attempt - 1), exc=error) from error
    except Exception as error:  # the database itself was unavailable
        raise self.retry(countdown=min(delay * 2**self.request.retries, 600), exc=error) from error


def enqueue(document_id: UUID) -> bool:
    """Schedule processing. Returns False if the broker could not take the task."""
    try:
        process_document.apply_async((str(document_id),), retry=False)
    except Exception:
        logger.exception("Could not enqueue document %s", document_id)
        return False
    return True
