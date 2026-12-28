"""HTTP access to the Gemini API, shared by embeddings and answers."""

import random
import re
import time

import httpx

BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models/"
MAX_TRIES = 3


class ProviderUnavailable(Exception):
    """A temporary failure, such as a rate limit. Worth retrying."""

    def __init__(self, message: str, retry_after: float = 0) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class ProviderRejected(Exception):
    """The request can never succeed, for instance because the API key is wrong."""


class GeminiClient:
    def __init__(self, api_key: str, transport: httpx.BaseTransport | None = None) -> None:
        # A header rather than a query parameter, so the key cannot end up in logged URLs.
        self._client = httpx.Client(headers={"x-goog-api-key": api_key}, transport=transport)

    def post(self, method: str, body: dict, *, timeout: float) -> dict:
        """One attempt, for callers that schedule their own retries."""
        try:
            response = self._client.post(BASE_URL + method, json=body, timeout=timeout)
        except httpx.HTTPError as error:
            raise ProviderUnavailable(f"Gemini unreachable: {error!r}") from error
        if response.status_code in (408, 429) or response.status_code >= 500:
            raise ProviderUnavailable(
                f"Gemini answered {response.status_code}", _retry_after(response)
            )
        if response.is_error:
            raise ProviderRejected(f"Gemini answered {response.status_code}: {response.text[:500]}")
        try:
            return response.json()
        except ValueError as error:
            raise ProviderUnavailable("Gemini sent an unreadable response") from error

    def post_with_retries(
        self, method: str, body: dict, *, timeout: float, deadline: float
    ) -> dict:
        """Several attempts while a user waits, giving up after `deadline` seconds in total."""
        end = time.monotonic() + deadline
        for tries in range(1, MAX_TRIES + 1):
            try:
                remaining = max(end - time.monotonic(), 0.1)
                return self.post(method, body, timeout=min(timeout, remaining))
            except ProviderUnavailable as error:
                backoff = 2 ** (tries - 1) * random.uniform(0.5, 1)  # noqa: S311
                delay = max(backoff, error.retry_after)
                if tries == MAX_TRIES or time.monotonic() + delay >= end:
                    raise
                time.sleep(delay)
        raise AssertionError("unreachable")


def _retry_after(response: httpx.Response) -> float:
    """The delay Google asks for in the error details, such as "retryDelay": "17s"."""
    found = re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', response.text)
    return float(found[1]) if found else 0
