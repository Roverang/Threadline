"""Answers a question from a workspace's documents, keeping only what its sources support."""

import unicodedata
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import embeddings, generation
from app.access import readable
from app.config import get_settings
from app.generation import Draft, Source, Turn
from app.models import Document
from app.search import Hit, search

CANDIDATES = 12
CONTEXT_AROUND_QUOTE = 120
MIN_QUOTE_LENGTH = 8  # letters and digits; shorter ones match almost anywhere


@dataclass(frozen=True)
class Citation:
    document_id: UUID
    filename: str
    page: int | None
    # Both are taken from the document, not from the model.
    quote: str
    excerpt: str


@dataclass(frozen=True)
class Statement:
    text: str
    citations: list[int]  # numbers of Answer.citations, from 1


@dataclass(frozen=True)
class Answer:
    """Without statements, the documents do not contain enough to answer."""

    statements: list[Statement] = field(default_factory=list)
    citations: list[Citation] = field(default_factory=list)
    omitted: int = 0  # statements dropped because no citation could be confirmed


class AccessChanged(Exception):
    """A document shown to the model is no longer readable by the person asking."""


def answer(
    db: Session, workspace_id: UUID, user_id: UUID, question: str, history: list[Turn]
) -> Answer:
    history = fit_history(history)
    hits = _retrieve(db, workspace_id, user_id, question, history)
    db.commit()  # no open transaction while waiting for the provider
    used = sum(estimate_tokens(turn.question + turn.answer) for turn in history)
    hits = fit_budget(hits, get_settings().answer_context_tokens - used)
    if not hits:
        return Answer()
    sources = [Source(hit.filename, hit.page, hit.text) for hit in hits]
    draft = generation.get_generator().draft(question, history, sources)
    _still_readable(db, user_id, {hit.document_id for hit in hits})
    return verify(draft, hits)


def _still_readable(db: Session, user_id: UUID, documents: set[UUID]) -> None:
    """Writing an answer takes seconds, in which access can be withdrawn or a document deleted.
    The whole answer is then discarded, as any part of it may rest on that document."""
    count = select(func.count()).select_from(Document)
    if db.scalar(count.where(Document.id.in_(documents), readable(user_id))) != len(documents):
        raise AccessChanged


def _retrieve(
    db: Session, workspace_id: UUID, user_id: UUID, question: str, history: list[Turn]
) -> list[Hit]:
    queries = [question]
    if history:
        # "And for contractors?" finds nothing by itself. The plain question is searched as
        # well, because the subject may have changed.
        queries.append(f"{history[-1].question}\n{question}")
    best: dict[tuple[UUID, int], Hit] = {}
    for query in queries:
        for hit in search(db, workspace_id, user_id, query, CANDIDATES):
            key = (hit.document_id, hit.position)
            if key not in best or hit.score > best[key].score:
                best[key] = hit
    threshold = get_settings().relevance_threshold
    if threshold is None:
        threshold = embeddings.get_embedder().relevance_threshold
    relevant = [hit for hit in best.values() if hit.score >= threshold]
    return sorted(relevant, key=lambda hit: hit.score, reverse=True)[:CANDIDATES]


def estimate_tokens(text: str) -> int:
    """Errs on the high side: English averages four bytes per token, most scripts about three."""
    return len(text.encode()) // 3 + 1


def fit_history(history: list[Turn]) -> list[Turn]:
    """The latest turns, using at most a quarter of the budget."""
    budget = get_settings().answer_context_tokens // 4
    kept: list[Turn] = []
    for turn in reversed(history):
        budget -= estimate_tokens(turn.question + turn.answer)
        if budget < 0:
            break
        kept.insert(0, turn)
    return kept


def fit_budget(hits: list[Hit], budget: int) -> list[Hit]:
    """The most relevant passages that fit, without repeats of the same text."""
    kept: list[Hit] = []
    seen: set[str] = set()
    for hit in hits:
        cost = estimate_tokens(hit.text + hit.filename) + 20  # field names and punctuation
        if hit.text not in seen and cost <= budget:
            budget -= cost
            seen.add(hit.text)
            kept.append(hit)
    return kept


def verify(draft: Draft, hits: list[Hit]) -> Answer:
    """Drop every citation whose quote is not in its source, then every uncited statement.

    This proves that the quoted text exists where the answer says it does. It cannot prove that
    the statement follows from the quote, which is why users are shown both.
    """
    if not draft.answerable:
        return Answer()
    statements: list[Statement] = []
    citations: list[Citation] = []
    numbers: dict[tuple[int, int, int], int] = {}
    omitted = 0
    for drafted in draft.statements:
        text = " ".join(drafted.text.split())
        cited: list[int] = []
        for claim in drafted.citations:
            if not 1 <= claim.source <= len(hits):
                continue
            hit = hits[claim.source - 1]
            span = locate(claim.quote, hit.text)
            if span is None:
                continue
            key = (claim.source, *span)
            if key not in numbers:
                citations.append(_cite(hit, *span))
                numbers[key] = len(citations)
            if numbers[key] not in cited:
                cited.append(numbers[key])
        if text and cited:
            statements.append(Statement(text, cited))
        else:
            omitted += 1
    return Answer(statements, citations, omitted)


def locate(quote: str, text: str) -> tuple[int, int] | None:
    """Where a quote occurs in a text, ignoring case, spacing, line breaks and punctuation."""
    needle, _ = _comparable(quote)
    if len(needle) < MIN_QUOTE_LENGTH:
        return None
    haystack, offsets = _comparable(text)
    found = haystack.find(needle)
    if found == -1:
        return None
    return offsets[found], offsets[found + len(needle) - 1] + 1


def _comparable(text: str) -> tuple[str, list[int]]:
    """Letters and digits only, with the position each came from. Keeps 1.5 distinct from 15."""
    characters: list[str] = []
    offsets: list[int] = []
    for offset, character in enumerate(text):
        separator = (
            character in ".,"
            and text[offset - 1 : offset].isdigit()
            and text[offset + 1 : offset + 2].isdigit()
        )
        for folded in unicodedata.normalize("NFKC", character).casefold():
            if folded.isalnum() or separator:
                characters.append(folded)
                offsets.append(offset)
    return "".join(characters), offsets


def _cite(hit: Hit, start: int, end: int) -> Citation:
    left = max(start - CONTEXT_AROUND_QUOTE, 0)
    right = min(end + CONTEXT_AROUND_QUOTE, len(hit.text))
    if left:
        left = hit.text.find(" ", left, start) + 1 or start  # begin at a whole word
    if right < len(hit.text):
        cut = hit.text.rfind(" ", end, right)
        right = cut if cut != -1 else end
    excerpt = " ".join(hit.text[left:right].split())
    return Citation(
        document_id=hit.document_id,
        filename=hit.filename,
        page=hit.page,
        quote=" ".join(hit.text[start:end].split()),
        excerpt=("…" if left else "") + excerpt + ("…" if right < len(hit.text) else ""),
    )
