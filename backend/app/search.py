"""Finds the readable passages of a workspace that are closest in meaning to a query."""

import re
from dataclasses import dataclass
from uuid import UUID

from pgvector.sqlalchemy import HALFVEC
from sqlalchemy import cast, exists, func, literal_column, select, text
from sqlalchemy.orm import Session

from app import embeddings
from app.access import readable
from app.models import Chunk, Document, DocumentStatus

EXCERPT_LENGTH = 320


@dataclass(frozen=True)
class Hit:
    document_id: UUID
    filename: str
    page: int | None
    position: int
    text: str
    score: float


def search(db: Session, workspace_id: UUID, user_id: UUID, query: str, limit: int) -> list[Hit]:
    embedder = embeddings.get_embedder()
    searchable = (
        Chunk.workspace_id == workspace_id,
        Chunk.embedding_key == embedder.key,
        Document.workspace_id == workspace_id,
        Document.status == DocumentStatus.READY,
        readable(user_id),
    )
    joined = Chunk.document_id == Document.id
    found = db.scalar(select(exists().where(joined, *searchable)))
    db.commit()  # no open transaction while waiting for the provider
    if not found:
        return []
    vector = embedder.embed_query(query)

    # Small workspaces are scanned exactly. For large ones PostgreSQL may choose the HNSW index,
    # which knows nothing of workspaces: without iterative scans it would return only those of
    # its nearest candidates that happen to be in this one.
    db.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
    db.execute(text("SET LOCAL hnsw.ef_search = 100"))
    # A file imported through two people's connections is two documents for whoever may read
    # both. Its passages are shown once.
    hits, seen = [], set()
    for row in db.execute(_nearest(vector, searchable, joined, limit * 2)).mappings():
        values = dict(row)
        source, external_id = values.pop("source"), values.pop("external_id")
        key = (source, external_id or values["document_id"], values["position"])
        if key not in seen:
            seen.add(key)
            hits.append(Hit(**values))
    return hits[:limit]


def _nearest(vector: list[float], searchable, joined, limit: int):
    dimensions = len(vector)
    # Both expressions must match the definition of the HNSW index, constants included.
    distance = cast(Chunk.embedding, HALFVEC(dimensions)).cosine_distance(vector)
    return (
        select(
            Chunk.document_id,
            Document.filename,
            Document.source,
            Document.external_id,
            Chunk.page,
            Chunk.position,
            Chunk.text,
            (1 - distance).label("score"),
        )
        .join(Document, joined)
        .where(*searchable, func.vector_dims(Chunk.embedding) == literal_column(str(dimensions)))
        .order_by(distance)
        .limit(limit)
    )


def excerpt(passage: str, query: str) -> str:
    """The part of a passage that mentions the most words of the query, else its beginning."""
    passage = " ".join(passage.split())
    if len(passage) <= EXCERPT_LENGTH:
        return passage
    words = {word for word in re.findall(r"\w+", query.lower()) if len(word) > 2}
    starts = [0, *(match.end() for match in re.finditer(r"\s", passage))]
    last = len(passage) - EXCERPT_LENGTH
    candidates = [start for start in starts if start <= last] + [
        min((start for start in starts if start >= last), default=last)
    ]

    def mentions(start: int) -> int:
        window = set(re.findall(r"\w+", passage[start : start + EXCERPT_LENGTH].lower()))
        return len(words & window)

    counts = [mentions(start) for start in candidates]
    equals = [
        start for start, count in zip(candidates, counts, strict=True) if count == max(counts)
    ]
    # The middle one of equally good windows has the words near its centre.
    best = equals[len(equals) // 2] if max(counts) else 0
    end = best + EXCERPT_LENGTH
    body = passage[best:end]
    if end < len(passage):
        body = (body.rsplit(" ", 1)[0] if " " in body else body) + "…"
    return ("…" if best else "") + body
