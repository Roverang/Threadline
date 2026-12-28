"""Turns text into vectors, through the Gemini API or an offline stand-in."""

import hashlib
import math
import re
from functools import lru_cache
from typing import Protocol

import httpx

from app.config import get_settings
from app.gemini import GeminiClient, ProviderRejected, ProviderUnavailable


class Embedder(Protocol):
    dimensions: int
    # Identifies the vector space. Vectors are comparable only if their keys are equal.
    key: str
    # Cosine similarity below which a passage is not worth showing to the answering model.
    relevance_threshold: float

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class GeminiEmbedder:
    # Measured with gemini-embedding-2: answers to a question scored 0.69 and above, unrelated
    # text mostly below 0.6. Deliberately low, since a missed source is worse than a spare one.
    relevance_threshold = 0.58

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
        self._client = GeminiClient(api_key, transport)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if self._model == "gemini-embedding-001":
            body = self._body(texts, taskType="RETRIEVAL_DOCUMENT")
        else:
            # Later models take the task as part of the text. The title is left out because the
            # vectors are reused for identical text in other documents.
            body = self._body([f"title: none | text: {text}" for text in texts])
        return self._vectors(self._client.post(self._method, body, timeout=60), len(texts))

    def embed_query(self, text: str) -> list[float]:
        if self._model == "gemini-embedding-001":
            body = self._body([text], taskType="RETRIEVAL_QUERY")
        else:
            body = self._body([f"task: search result | query: {text}"])
        response = self._client.post_with_retries(self._method, body, timeout=8, deadline=12)
        return self._vectors(response, 1)[0]

    @property
    def _method(self) -> str:
        return f"{self._model}:batchEmbedContents"

    def _body(self, texts: list[str], **options: str) -> dict:
        return {
            "requests": [
                {
                    "model": f"models/{self._model}",
                    "content": {"parts": [{"text": text}]},
                    "outputDimensionality": self.dimensions,
                    **options,
                }
                for text in texts
            ]
        }

    def _vectors(self, response: dict, count: int) -> list[list[float]]:
        try:
            vectors = [item["values"] for item in response["embeddings"]]
        except (KeyError, TypeError) as error:
            raise ProviderUnavailable("Gemini sent an unreadable response") from error
        if [len(vector) for vector in vectors] != [self.dimensions] * count:
            raise ProviderRejected("Gemini returned an unexpected number of vectors or dimensions")
        return vectors


class MockEmbedder:
    """Deterministic and offline: texts are similar when they share words. Not semantic."""

    relevance_threshold = 0.15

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
