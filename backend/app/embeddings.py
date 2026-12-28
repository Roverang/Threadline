"""Turns text into vectors, through the Gemini API or an offline stand-in."""

import hashlib
import math
import re
from functools import lru_cache
from typing import Protocol

import httpx

from app.config import get_settings


class EmbeddingUnavailable(Exception):
    """A temporary failure, such as a rate limit. Worth retrying."""

    def __init__(self, message: str, retry_after: float = 0) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class EmbeddingRejected(Exception):
    """The request can never succeed, for instance because the API key is wrong."""


class Embedder(Protocol):
    dimensions: int
    # Identifies the vector space. Vectors are comparable only if their keys are equal.
    key: str

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class GeminiEmbedder:
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:batchEmbedContents"

    def __init__(
        self,
        api_key: str,
        model: str,
        dimensions: int,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.dimensions = dimensions
        self.key = f"gemini:{model}:{dimensions}"
        self._model = model
        # A header rather than a query parameter, so the key cannot end up in logged URLs.
        self._client = httpx.Client(headers={"x-goog-api-key": api_key}, transport=transport)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if self._model == "gemini-embedding-001":
            return self._embed(texts, 60, taskType="RETRIEVAL_DOCUMENT")
        # Later models take the task as part of the text. The title is left out because the
        # vectors are reused for identical text in other documents.
        return self._embed([f"title: none | text: {text}" for text in texts], 60)

    def embed_query(self, text: str) -> list[float]:
        if self._model == "gemini-embedding-001":
            return self._embed([text], 10, taskType="RETRIEVAL_QUERY")[0]
        return self._embed([f"task: search result | query: {text}"], 10)[0]

    def _embed(self, texts: list[str], timeout: float, **options: str) -> list[list[float]]:
        requests = [
            {
                "model": f"models/{self._model}",
                "content": {"parts": [{"text": text}]},
                "outputDimensionality": self.dimensions,
                **options,
            }
            for text in texts
        ]
        try:
            response = self._client.post(
                self.URL.format(self._model), json={"requests": requests}, timeout=timeout
            )
        except httpx.HTTPError as error:
            raise EmbeddingUnavailable(f"Gemini unreachable: {error!r}") from error
        if response.status_code in (408, 429) or response.status_code >= 500:
            raise EmbeddingUnavailable(
                f"Gemini answered {response.status_code}", _retry_after(response)
            )
        if response.is_error:
            raise EmbeddingRejected(
                f"Gemini answered {response.status_code}: {response.text[:500]}"
            )
        try:
            vectors = [item["values"] for item in response.json()["embeddings"]]
        except (ValueError, KeyError, TypeError) as error:
            raise EmbeddingUnavailable("Gemini sent an unreadable response") from error
        if [len(vector) for vector in vectors] != [self.dimensions] * len(texts):
            raise EmbeddingRejected("Gemini returned an unexpected number of vectors or dimensions")
        return vectors


def _retry_after(response: httpx.Response) -> float:
    """The delay Google asks for in the error details, such as "retryDelay": "17s"."""
    found = re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', response.text)
    return float(found[1]) if found else 0


class MockEmbedder:
    """Deterministic and offline: texts are similar when they share words. Not semantic."""

    def __init__(self, dimensions: int) -> None:
        self.dimensions = dimensions
        self.key = f"mock:{dimensions}"

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for word in re.findall(r"\w+", text.lower()) or [text]:
            digest = hashlib.sha256(word.encode()).digest()
            vector[int.from_bytes(digest[:4]) % self.dimensions] += 1
        length = math.sqrt(sum(value * value for value in vector))
        return [value / length for value in vector]


@lru_cache
def get_embedder() -> Embedder:
    settings = get_settings()
    if settings.embedding_provider == "mock":
        return MockEmbedder(settings.embedding_dimensions)
    return GeminiEmbedder(
        settings.gemini_api_key.get_secret_value(),
        settings.embedding_model,
        settings.embedding_dimensions,
    )
