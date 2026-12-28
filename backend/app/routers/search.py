import logging

from fastapi import APIRouter, HTTPException, status

from app import search
from app.db import Db
from app.deps import CurrentMembership
from app.embeddings import EmbeddingRejected, EmbeddingUnavailable
from app.schemas import SearchIn, SearchOut, SearchResult

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/workspaces/{workspace_id}/search", tags=["search"])


# POST, because queries can be sensitive and URLs end up in access logs.
@router.post("")
def search_documents(body: SearchIn, membership: CurrentMembership, db: Db) -> SearchOut:
    try:
        hits = search.search(db, membership.workspace_id, body.query, body.limit)
    except (EmbeddingUnavailable, EmbeddingRejected):
        logger.exception("Could not embed a search query")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Search is unavailable right now. Try again soon."
        ) from None
    return SearchOut(
        results=[
            SearchResult(
                document_id=hit.document_id,
                filename=hit.filename,
                page=hit.page,
                position=hit.position,
                excerpt=search.excerpt(hit.text, body.query),
                score=hit.score,
            )
            for hit in hits
        ]
    )
