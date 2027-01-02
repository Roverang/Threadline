"""Celery application. Start a worker with: celery -A app.worker worker"""

import logging
from uuid import UUID

from celery import Celery
from sqlalchemy.orm import Session

from app import sync
from app.config import get_settings
from app.db import get_engine
from app.ingestion import RetryLater, process

logger = logging.getLogger(__name__)
settings = get_settings()
MAX_DELAY = 600  # seconds; must stay below documents.STALE_AFTER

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
    # Run a worker with --beat, or a separate beat process, to synchronize connectors.
    beat_schedule={"queue-due-syncs": {"task": "queue_due_syncs", "schedule": 300}},
)


@celery_app.task(name="process_document", bind=True, max_retries=None)
def process_document(self, document_id: str) -> None:
    delay = get_settings().task_retry_seconds
    try:
        with Session(get_engine(), expire_on_commit=False) as db:
            process(db, UUID(document_id))
    except RetryLater as error:
        countdown = max(delay * 2 ** (error.attempt - 1), error.retry_after)
        raise self.retry(countdown=min(countdown, MAX_DELAY), exc=error) from error
    except Exception as error:  # the database itself was unavailable
        countdown = min(delay * 2 ** min(self.request.retries, 10), MAX_DELAY)
        raise self.retry(countdown=countdown, max_retries=10, exc=error) from error


@celery_app.task(name="sync_connection", bind=True, max_retries=None)
def sync_connection(self, connection_id: str) -> None:
    with Session(get_engine(), expire_on_commit=False) as db:
        try:
            sync.run(db, UUID(connection_id), enqueue)
        except sync.Later as later:
            if self.request.is_eager:  # there is no queue to wait in
                sync.abandon(db, UUID(connection_id), "Interrupted. Synchronize again.")
                return
            countdown = min(later.countdown, MAX_DELAY)
            raise self.retry(countdown=countdown, exc=later) from later
        except Exception as error:  # the database itself was unavailable
            countdown = min(30 * 2 ** min(self.request.retries, 10), MAX_DELAY)
            raise self.retry(countdown=countdown, max_retries=10, exc=error) from error


@celery_app.task(name="queue_due_syncs")
def queue_due_syncs() -> None:
    with Session(get_engine()) as db:
        for connection_id in sync.due(db):
            enqueue_sync(connection_id)


def enqueue_sync(connection_id: UUID) -> bool:
    try:
        sync_connection.apply_async((str(connection_id),), retry=False)
    except Exception:
        logger.exception("Could not enqueue connection %s", connection_id)
        return False
    return True


def enqueue(document_id: UUID) -> bool:
    """Schedule processing. Returns False if the broker could not take the task."""
    try:
        process_document.apply_async((str(document_id),), retry=False)
    except Exception:
        logger.exception("Could not enqueue document %s", document_id)
        return False
    return True
