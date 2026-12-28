"""Queue documents that search cannot see. Usage: python -m app.reindex

Run it after changing the embedding provider, model or dimensions, and after upgrading from a
version without search. Also picks up documents whose task was lost.
"""

from datetime import UTC, datetime

from sqlalchemy import and_, exists, or_, select, text, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine
from app.embeddings import get_embedder
from app.models import Chunk, Document, DocumentStatus
from app.routers.documents import STALE_AFTER
from app.worker import enqueue


def create_vector_index() -> None:
    """The migration covers only the default dimensions."""
    size = int(get_settings().embedding_dimensions)
    with get_engine().connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(
            text(
                f"CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_chunks_embedding_{size} ON chunks "
                f"USING hnsw ((embedding::halfvec({size})) halfvec_cosine_ops) "
                f"WHERE vector_dims(embedding) = {size}"
            )
        )


def reindex(db: Session) -> int:
    current = exists().where(
        Chunk.document_id == Document.id, Chunk.embedding_key == get_embedder().key
    )
    unfinished = Document.status.in_([DocumentStatus.QUEUED, DocumentStatus.PROCESSING])
    outdated = or_(
        and_(Document.status == DocumentStatus.READY, ~current),
        and_(unfinished, Document.updated_at < datetime.now(UTC) - STALE_AFTER),
    )
    queued = 0
    for document_id in db.scalars(select(Document.id).where(outdated)).all():
        changed = db.execute(
            update(Document)
            .where(Document.id == document_id, outdated)
            .values(status=DocumentStatus.QUEUED, attempts=0, run_id=None, error=None)
            .execution_options(synchronize_session=False)
        )
        db.commit()
        if changed.rowcount:
            if not enqueue(document_id):
                raise SystemExit("The task queue is unreachable. Run this again later.")
            queued += 1
    return queued


if __name__ == "__main__":
    create_vector_index()
    with Session(get_engine()) as session:
        print(f"Queued {reindex(session)} documents.")
