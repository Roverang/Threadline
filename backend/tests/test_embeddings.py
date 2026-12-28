"""The Gemini client against a stub of its HTTP API; no key or network is involved."""

import json

import httpx
import pytest

from app.embeddings import GeminiEmbedder, MockEmbedder
from app.gemini import ProviderRejected, ProviderUnavailable


def gemini(respond, model="gemini-embedding-2", dimensions=3):
    sent = []

    def handler(request):
        sent.append(request)
        return respond(json.loads(request.content)["requests"])

    transport = httpx.MockTransport(handler)
    return GeminiEmbedder("secret-key", model, dimensions, transport), sent


def answer(requests):
    return httpx.Response(200, json={"embeddings": [{"values": [1, 2, 3]} for _ in requests]})


def bodies(sent):
    return [request for call in sent for request in json.loads(call.content)["requests"]]


def test_request_format():
    embedder, sent = gemini(answer)
    assert embedder.embed_documents(["a", "b"]) == [[1, 2, 3], [1, 2, 3]]
    assert embedder.embed_query("q") == [1, 2, 3]
    assert [body["content"]["parts"][0]["text"] for body in bodies(sent)] == [
        "title: none | text: a",
        "title: none | text: b",
        "task: search result | query: q",
    ]
    assert all(body["outputDimensionality"] == 3 for body in bodies(sent))
    assert all(body["model"] == "models/gemini-embedding-2" for body in bodies(sent))
    assert sent[0].url.path.endswith("/models/gemini-embedding-2:batchEmbedContents")
    assert sent[0].headers["x-goog-api-key"] == "secret-key"
    assert "secret-key" not in str(sent[0].url)


def test_first_generation_model_uses_task_types():
    embedder, sent = gemini(answer, model="gemini-embedding-001")
    embedder.embed_documents(["a"])
    embedder.embed_query("q")
    assert [(b["taskType"], b["content"]["parts"][0]["text"]) for b in bodies(sent)] == [
        ("RETRIEVAL_DOCUMENT", "a"),
        ("RETRIEVAL_QUERY", "q"),
    ]


def test_rate_limit_carries_the_requested_delay():
    detail = {"error": {"code": 429, "details": [{"retryDelay": "17.5s"}]}}
    embedder, _ = gemini(lambda requests: httpx.Response(429, json=detail))
    with pytest.raises(ProviderUnavailable) as caught:
        embedder.embed_query("q")
    assert caught.value.retry_after == 17.5


def disconnect(requests):
    raise httpx.ConnectError("down")


@pytest.mark.parametrize(
    ("respond", "expected"),
    [
        (disconnect, ProviderUnavailable),
        (lambda requests: httpx.Response(503), ProviderUnavailable),
        (lambda requests: httpx.Response(200, text="<html>"), ProviderUnavailable),
        (lambda requests: httpx.Response(400, text="API key not valid"), ProviderRejected),
        (lambda requests: httpx.Response(200, json={"embeddings": []}), ProviderRejected),
        (
            lambda requests: httpx.Response(200, json={"embeddings": [{"values": [1]}]}),
            ProviderRejected,
        ),
    ],
)
def test_failures_are_classified_without_leaking_the_key(respond, expected):
    embedder, _ = gemini(respond)
    with pytest.raises(expected) as caught:
        embedder.embed_query("q")
    assert "secret-key" not in repr(caught.value)


def test_keys_identify_the_vector_space():
    keys = {
        gemini(answer)[0].key,
        gemini(answer, dimensions=4)[0].key,
        gemini(answer, model="gemini-embedding-001")[0].key,
        MockEmbedder(3).key,
    }
    assert len(keys) == 4


def test_mock_is_deterministic_and_reflects_shared_words():
    mock = MockEmbedder(768)
    query, near, far = mock.embed_documents(["annual leave", "annual leave policy", "server logs"])
    assert query == mock.embed_query("Annual  LEAVE")

    def similarity(a, b):
        return sum(x * y for x, y in zip(a, b, strict=True))

    assert similarity(query, query) == pytest.approx(1)
    assert similarity(query, near) > similarity(query, far)
    assert len(mock.embed_query("?!")) == 768
