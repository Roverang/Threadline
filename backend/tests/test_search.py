"""Indexing and search against PostgreSQL with pgvector, using deterministic mock embeddings."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from alembic import command
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import func, insert, select, text, update

from app import embeddings, indexing, ingestion, reindex, search
from app.config import get_settings
from app.embeddings import MockEmbedder
from app.gemini import ProviderRejected, ProviderUnavailable
from app.models import Chunk, Document, DocumentStatus, Membership, User, Workspace
from app.search import EXCERPT_LENGTH, excerpt
from tests import files


class Recorder(MockEmbedder):
    """Counts what is sent to the provider, and can be told to fail."""

    def __init__(self, dimensions=768):
        super().__init__(dimensions)
        self.sent = []
        self.failures = []  # one entry per call: an exception to raise, or None

    def embed_documents(self, texts):
        if self.failures and (failure := self.failures.pop(0)):
            raise failure
        self.sent += texts
        return super().embed_documents(texts)


@pytest.fixture
def provider(monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr(embeddings, "get_embedder", lambda: recorder)
    monkeypatch.setattr(reindex, "get_embedder", lambda: recorder)
    return recorder


@pytest.fixture
def bob(make_client, register):
    client = make_client()
    client.headers.update(register(client, email="bob@example.com", name="Bob"))
    return client


def workspace_of(client):
    return client.get("/api/v1/workspaces").json()[0]["id"]


def upload(client, name, data):
    data = data.encode() if isinstance(data, str) else data
    url = f"/api/v1/workspaces/{workspace_of(client)}/documents"
    response = client.post(url, params={"filename": name}, content=data)
    assert response.status_code == 201, response.text
    return response.json()


def find(client, query, workspace_id=None, **options):
    url = f"/api/v1/workspaces/{workspace_id or workspace_of(client)}/search"
    response = client.post(url, json={"query": query, **options})
    assert response.status_code == 200, response.text
    return response.json()["results"]


def paragraphs(count, prefix="topic"):
    """Each paragraph fills a chunk of its own at the test chunk size of 400."""
    return "\n\n".join(" ".join([f"{prefix}{number}"] * 40)[:380] for number in range(count))


def test_results_are_ranked_and_name_their_source(ada):
    upload(ada, "leave.txt", "Employees receive twenty days of annual leave.")
    upload(ada, "handbook.pdf", files.pdf("Welcome aboard", "Laptop repair and replacement"))
    upload(ada, "memo.docx", files.word("The office closes early on Friday."))

    best = find(ada, "laptop repair")[0]
    assert (best["filename"], best["page"]) == ("handbook.pdf", 2)
    assert "Laptop repair" in best["excerpt"]

    results = find(ada, "annual leave")
    assert results[0]["filename"] == "leave.txt"
    assert results[0]["page"] is None
    scores = [result["score"] for result in results]
    assert scores == sorted(scores, reverse=True)
    assert len(find(ada, "annual leave", limit=2)) == 2


def test_chunks_carry_source_metadata(ada, db):
    upload(ada, "long.txt", paragraphs(3))
    source = db.scalar(select(Document.extracted_text))
    chunks = db.scalars(select(Chunk).order_by(Chunk.position)).all()
    assert [chunk.position for chunk in chunks] == list(range(len(chunks)))
    assert len(chunks) >= 3
    for chunk in chunks:
        assert source[chunk.start : chunk.start + len(chunk.text)] == chunk.text


def test_search_is_limited_to_the_workspace(ada, bob, make_client):
    upload(ada, "secret.txt", "merger with Initech")
    upload(bob, "lunch.txt", "sandwich menu")
    assert [r["filename"] for r in find(bob, "merger with Initech")] == ["lunch.txt"]

    url = f"/api/v1/workspaces/{workspace_of(ada)}/search"
    assert bob.post(url, json={"query": "merger"}).status_code == 404
    assert make_client().post(url, json={"query": "merger"}).status_code == 401


def test_a_member_of_two_workspaces_sees_one_at_a_time(ada, bob, db):
    upload(ada, "ada.txt", "shared words")
    upload(bob, "bob.txt", "shared words indeed")
    bob_id = db.scalar(select(User.id).where(User.email == "bob@example.com"))
    ada_workspace, bob_workspace = workspace_of(ada), workspace_of(bob)
    db.add(Membership(workspace_id=UUID(ada_workspace), user_id=bob_id, role="member"))
    db.commit()
    for workspace_id, filename in ((ada_workspace, "ada.txt"), (bob_workspace, "bob.txt")):
        results = find(bob, "shared words", workspace_id)
        assert [result["filename"] for result in results] == [filename]


@pytest.mark.parametrize(
    "body", [{}, {"query": "  "}, {"query": "x" * 501}, {"query": "x", "limit": 21}]
)
def test_query_validation(ada, body):
    url = f"/api/v1/workspaces/{workspace_of(ada)}/search"
    assert ada.post(url, json=body).status_code == 422


def test_empty_workspace_does_not_contact_the_provider(ada, monkeypatch):
    def fail(self, query):
        raise AssertionError("should not be called")

    monkeypatch.setattr(MockEmbedder, "embed_query", fail)
    assert find(ada, "anything") == []


@pytest.mark.parametrize("failure", [ProviderUnavailable("quota"), ProviderRejected("bad key")])
def test_provider_failure_during_search(ada, provider, monkeypatch, failure):
    upload(ada, "a.txt", "hello")

    def fail(query):
        raise failure

    monkeypatch.setattr(provider, "embed_query", fail)
    url = f"/api/v1/workspaces/{workspace_of(ada)}/search"
    response = ada.post(url, json={"query": "hello"})
    assert response.status_code == 503
    assert str(failure) not in response.text


def test_deleted_and_unfinished_documents_are_not_found(ada, db):
    document = upload(ada, "a.txt", "hello")
    assert len(find(ada, "hello")) == 1
    for status in ("queued", "processing", "failed"):
        db.execute(update(Document).values(status=status))
        db.commit()
        assert find(ada, "hello") == []

    url = f"/api/v1/workspaces/{workspace_of(ada)}/documents/{document['id']}"
    assert ada.delete(url).status_code == 204
    assert db.scalar(select(func.count()).select_from(Chunk)) == 0


def test_only_new_text_is_embedded(ada, provider):
    sections = [f"# Part {n}\n{paragraphs(1, f'subject{n}x')}" for n in range(4)]
    upload(ada, "v1.md", "\n".join(sections))
    first = len(provider.sent)
    assert first >= 4

    sections[0] = f"# Part 0\n{paragraphs(1, 'rewritten')}"
    upload(ada, "v2.md", "\n".join(sections))
    assert 1 <= len(provider.sent) - first < first
    assert all("rewritten" in sent or "Part 0" in sent for sent in provider.sent[first:])
    assert {r["filename"] for r in find(ada, "subject3x0", limit=2)} == {"v1.md", "v2.md"}


def test_repeated_text_within_a_document_is_embedded_once(ada, provider):
    upload(ada, "pages.pdf", files.pdf("Confidential", "Confidential", "Confidential"))
    assert len(provider.sent) == 1
    assert [r["page"] for r in sorted(find(ada, "confidential"), key=lambda r: r["page"])] == [
        1,
        2,
        3,
    ]


def test_embeddings_are_not_shared_between_workspaces(ada, bob, provider):
    upload(ada, "a.txt", "same text")
    upload(bob, "a.txt", "same text")
    assert provider.sent == ["same text", "same text"]


def test_interrupted_indexing_resumes(ada, provider, db):
    """Every other request is refused, more often than the attempt limit alone would allow."""
    batches = ingestion.MAX_ATTEMPTS + 2
    provider.failures = [None, ProviderUnavailable("429")] * batches
    document = upload(ada, "long.txt", paragraphs(indexing.BATCH_SIZE * batches))
    assert document["status"] == "ready"
    assert len(provider.sent) == len(set(provider.sent))  # nothing was sent twice
    count = db.scalar(select(func.count()).select_from(Chunk))
    assert count == len(provider.sent) > indexing.BATCH_SIZE * (batches - 1)


def test_provider_outage_fails_then_retry_succeeds(ada, provider):
    provider.failures = [ProviderUnavailable("down")] * ingestion.MAX_ATTEMPTS
    document = upload(ada, "a.txt", "hello")
    assert (document["status"], document["can_retry"]) == ("failed", True)
    assert find(ada, "hello") == []

    url = f"/api/v1/workspaces/{workspace_of(ada)}/documents/{document['id']}/retry"
    assert ada.post(url).json()["status"] == "ready"
    assert len(find(ada, "hello")) == 1


def test_rejected_request_fails_at_once(ada, provider, db):
    provider.failures = [ProviderRejected("API key not valid")]
    document = upload(ada, "a.txt", "hello")
    assert document["status"] == "failed"
    assert "key" not in document["error"]
    assert db.scalar(select(Document.attempts)) == 1


def test_time_limit_while_embedding_is_retried(ada, provider):
    provider.failures = [SoftTimeLimitExceeded()]
    assert upload(ada, "a.txt", "hello")["status"] == "ready"


def test_requested_delay_reaches_the_scheduler(ada, provider, db, monkeypatch):
    monkeypatch.setattr("app.routers.documents.enqueue", lambda document_id: True)
    document = upload(ada, "a.txt", "hello")
    provider.failures = [ProviderUnavailable("429", retry_after=17.5)]
    with pytest.raises(ingestion.RetryLater) as caught:
        ingestion.process(db, UUID(document["id"]))
    assert caught.value.retry_after == 17.5


def test_run_superseded_while_embedding_stores_nothing(ada, provider, db, lock_lost, monkeypatch):
    monkeypatch.setattr("app.routers.documents.enqueue", lambda document_id: True)
    document_id = UUID(upload(ada, "a.txt", "hello")["id"])
    real = provider.embed_documents

    def overtaken(texts):
        monkeypatch.setattr(provider, "embed_documents", real)
        ingestion.process(db, document_id)  # a second worker starts and finishes meanwhile
        return real(texts)

    monkeypatch.setattr(provider, "embed_documents", overtaken)
    ingestion.process(db, document_id)
    assert db.scalar(select(func.count()).select_from(Chunk)) == 1
    assert db.scalar(select(Document.status)) == "ready"


@pytest.fixture
def other_model(monkeypatch):
    replacement = Recorder(dimensions=256)

    def switch():
        monkeypatch.setattr(embeddings, "get_embedder", lambda: replacement)
        monkeypatch.setattr(reindex, "get_embedder", lambda: replacement)
        monkeypatch.setattr(get_settings(), "embedding_dimensions", 256)
        return replacement

    return switch


def test_changing_the_model_and_reindexing(ada, db, provider, other_model):
    upload(ada, "a.txt", "hello world")
    replacement = other_model()
    assert find(ada, "hello") == []  # vectors of different models are never compared

    reindex.create_vector_index()
    try:
        assert reindex.reindex(db) == 1
        assert replacement.sent == ["hello world"]
        assert [result["filename"] for result in find(ada, "hello")] == ["a.txt"]
        assert db.scalars(select(Chunk.embedding_key)).all() == [replacement.key]
        assert reindex.reindex(db) == 0
        assert "ix_chunks_embedding_256" in plan_using_vector_index(db, ada, replacement)
    finally:
        db.commit()
        db.execute(text("DROP INDEX ix_chunks_embedding_256"))
        db.commit()


def test_reindex_recovers_lost_tasks(ada, db, monkeypatch):
    monkeypatch.setattr("app.routers.documents.enqueue", lambda document_id: True)
    upload(ada, "a.txt", "hello")
    assert reindex.reindex(db) == 0  # may still be waiting for a worker
    db.execute(update(Document).values(updated_at=datetime.now(UTC) - timedelta(hours=1)))
    db.commit()
    assert reindex.reindex(db) == 1
    assert db.scalar(select(Document.status)) == "ready"


def only_vector_index(connection):
    """Leave the planner no alternative, as in a workspace too large to scan."""
    for setting in ("enable_seqscan", "enable_bitmapscan", "enable_sort"):
        connection.execute(text(f"SET LOCAL {setting} = off"))


def plan_using_vector_index(db, client, embedder):
    workspace_id = UUID(workspace_of(client))
    searchable = (Chunk.workspace_id == workspace_id, Chunk.embedding_key == embedder.key)
    query = search._nearest(
        embedder.embed_query("hello"), searchable, Chunk.document_id == Document.id, 5
    )
    only_vector_index(db)
    sql = query.compile(db.get_bind(), compile_kwargs={"literal_binds": True})
    return "\n".join(db.connection().exec_driver_sql(f"EXPLAIN {sql}").scalars())


def test_vector_index_matches_the_search_query(ada, db):
    upload(ada, "a.txt", "hello")
    assert "ix_chunks_embedding_768" in plan_using_vector_index(db, ada, MockEmbedder(768))


def test_vector_index_finds_a_small_workspace_among_large_ones(ada, db):
    """Hundreds of closer passages belong to someone else; approximate search must go past them."""
    upload(ada, "mine.txt", "budget among many other unrelated words")
    mock = MockEmbedder(768)
    foreign, owner = Workspace(name="Other"), db.scalar(select(User.id))
    db.add(foreign)
    db.flush()
    document = Document(
        id=uuid4(), workspace_id=foreign.id, uploaded_by=owner, filename="other.txt", kind="txt",
        size_bytes=1, content_hash="0" * 64, status=DocumentStatus.READY,
    )  # fmt: skip
    db.add(document)
    db.flush()
    db.execute(
        insert(Chunk),
        [
            {
                "document_id": document.id, "workspace_id": foreign.id, "position": n, "start": 0,
                "text": "budget", "content_hash": str(n), "embedding_key": mock.key,
                "embedding": mock.embed_query(f"budget filler{n}"),
            }
            for n in range(600)
        ],
    )  # fmt: skip
    db.commit()

    workspace_id = UUID(workspace_of(ada))
    real_commit = db.commit
    db.commit = lambda: (real_commit(), only_vector_index(db))
    user_id = db.scalar(select(Membership.user_id).where(Membership.workspace_id == workspace_id))
    hits = search.search(db, workspace_id, user_id, "budget", 5)
    assert [hit.filename for hit in hits] == ["mine.txt"]


def test_upgrade_queues_documents_from_before_search(ada, db, alembic_config):
    upload(ada, "old.txt", "hello")
    db.commit()
    command.downgrade(alembic_config, "0002")
    command.upgrade(alembic_config, "head")
    assert db.scalar(select(Document.status)) == "queued"


def test_excerpt_shows_the_matching_part():
    passage = "Opening remarks. " * 40 + "Refunds take five days. " + "Closing remarks. " * 40
    found = excerpt(passage, "how long do refunds take?")
    assert "Refunds take five days." in found
    assert found.startswith("…")
    assert found.endswith("…")
    assert len(found) <= EXCERPT_LENGTH + 2


def test_excerpt_without_shared_words_is_the_beginning():
    assert excerpt("Short  text\nhere", "zzz") == "Short text here"
    assert excerpt("Opening remarks. " * 40, "zzz").startswith("Opening remarks.")
    assert len(excerpt("x" * 1000, "xyz")) <= EXCERPT_LENGTH + 2
