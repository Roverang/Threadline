"""Keeps the chunks table in step with a document's text."""

from collections.abc import Iterator
from itertools import batched
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import embeddings
from app.chunking import split
from app.config import get_settings
from app.models import Chunk, Document

# Small enough that one request stays below the free tier's tokens-per-minute limit.
BATCH_SIZE = 16


class Superseded(Exception):
    """The document was deleted, or claimed by a newer run."""


def hold(db: Session, document_id: UUID, run_id: UUID) -> None:
    """Lock the document for this transaction, provided this run still owns it."""
    owned = select(Document.id).where(Document.id == document_id, Document.run_id == run_id)
    if db.scalar(owned.with_for_update()) is None:
        raise Superseded


def index(
    db: Session, *, document_id: UUID, workspace_id: UUID, run_id: UUID, kind: str, text: str
) -> Iterator[None]:
    """Create the missing chunks, yielding after each batch is committed.

    Chunks left by an interrupted run are kept, and identical text that the workspace has
    already embedded is copied, so only new text is sent to the embedding provider.
    """
    settings = get_settings()
    embedder = embeddings.get_embedder()
    pieces = split(text, kind, size=settings.chunk_characters, overlap=settings.chunk_overlap)

    hold(db, document_id, run_id)
    wanted = {(piece.position, piece.start, piece.content_hash) for piece in pieces}
    existing = db.execute(
        select(
            Chunk.id, Chunk.embedding_key, Chunk.position, Chunk.start, Chunk.content_hash
        ).where(Chunk.document_id == document_id)
    ).all()
    done, stale = set(), []
    for row in existing:
        current = (row.position, row.start, row.content_hash) in wanted
        if current and row.embedding_key == embedder.key:
            done.add(row.position)
        else:
            stale.append(row.id)
    if stale:
        db.execute(delete(Chunk).where(Chunk.id.in_(stale)))
    db.commit()

    missing = (piece for piece in pieces if piece.position not in done)
    for batch in batched(missing, BATCH_SIZE):
        texts = {piece.content_hash: piece.text for piece in batch}
        vectors = dict(
            db.execute(
                select(Chunk.content_hash, Chunk.embedding).where(
                    # Never across workspaces: tenants must not affect each other.
                    Chunk.workspace_id == workspace_id,
                    Chunk.embedding_key == embedder.key,
                    Chunk.content_hash.in_(texts),
                )
            )
            .tuples()
            .all()
        )
        db.commit()  # no open transaction while waiting for the provider
        new = [content_hash for content_hash in texts if content_hash not in vectors]
        if new:
            embedded = embedder.embed_documents([texts[content_hash] for content_hash in new])
            vectors.update(zip(new, embedded, strict=True))

        hold(db, document_id, run_id)
        db.add_all(
            Chunk(
                document_id=document_id,
                workspace_id=workspace_id,
                position=piece.position,
                page=piece.page,
                start=piece.start,
                text=piece.text,
                content_hash=piece.content_hash,
                embedding_key=embedder.key,
                embedding=vectors[piece.content_hash],
            )
            for piece in batch
        )
        db.commit()
        db.expunge_all()
        yield
