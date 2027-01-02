"""What a connector must provide, and the HTTP handling they share.

A connector knows one provider: how to authorize, what can be chosen, and which documents the
choice currently contains together with who may read each. app.sync does everything else, so a
new source needs one module and an entry in app.connectors.
"""

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import ClassVar, Protocol

import httpx


class ConnectorError(Exception):
    """The provider refused a request. The message may be shown to the user."""


class NotFound(ConnectorError):
    pass


class Unauthorized(ConnectorError):
    """The access token was not accepted. A refresh may help."""


class Revoked(ConnectorError):
    """Authorization is gone. Only reconnecting helps."""


class Transient(ConnectorError):
    """Worth trying again."""


class RateLimited(Transient):
    def __init__(self, message: str, retry_after: float = 60) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True)
class Tokens:
    access: str
    refresh: str | None = None
    expires_at: float | None = None  # unix time; None if it does not expire


@dataclass(frozen=True)
class Account:
    id: str
    label: str


@dataclass(frozen=True)
class Resource:
    """Something the user can choose to import: a folder, channel or page."""

    id: str
    name: str


@dataclass(frozen=True)
class Item:
    """One document as the source has it now."""

    external_id: str
    name: str  # with an extension Threadline can read
    # Unchanged versions are not fetched again. None: fetch and compare the content.
    version: str | None
    # Who may read it, with optional expiry: see DocumentPrincipal.
    principals: dict[str, datetime | None] = field(default_factory=dict)
    # Returns None if there is nothing to import.
    fetch: Callable[[], bytes | None] = lambda: None


def expiry(seconds: float | None) -> float | None:
    return time.time() + float(seconds) if seconds else None


def retry_after(response: httpx.Response, default: float = 60) -> float:
    try:
        return max(float(response.headers.get("retry-after", default)), 1)
    except ValueError:
        return default


class Api:
    """Authorized requests to one provider, renewing the access token when needed.

    `renew` must return fresh tokens and store them before they are used, because some providers
    accept a refresh token only once.
    """

    def __init__(
        self,
        tokens: Tokens,
        client: httpx.Client,
        renew: Callable[[Tokens], Tokens],
        raise_for: Callable[[httpx.Response], None],
    ) -> None:
        self.tokens = tokens
        self._client = client
        self._renew = renew
        self._raise_for = raise_for

    def get(self, url: str, **kwargs) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    def request(self, method: str, url: str, headers=None, **kwargs) -> httpx.Response:
        renewed = False
        if self.tokens.expires_at and self.tokens.expires_at < time.time() + 60:
            self.tokens, renewed = self._renew(self.tokens), True
        while True:
            authorized = {**(headers or {}), "Authorization": f"Bearer {self.tokens.access}"}
            try:
                response = self._client.request(method, url, headers=authorized, **kwargs)
            except httpx.HTTPError as error:
                raise Transient("The source could not be reached.") from error
            try:
                self._raise_for(response)
            except Unauthorized:
                if renewed or not self.tokens.refresh:
                    raise Revoked("Access was revoked.") from None
                self.tokens, renewed = self._renew(self.tokens), True
                continue
            return response


class Connector(Protocol):
    provider: ClassVar[str]
    title: ClassVar[str]

    def authorize_url(self, state: str, verifier: str, redirect_uri: str) -> str: ...

    def exchange(
        self, client: httpx.Client, code: str, verifier: str, redirect_uri: str
    ) -> tuple[Tokens, Account]: ...

    def refresh(self, client: httpx.Client, tokens: Tokens) -> Tokens:
        """Raise Revoked if the refresh token is no longer accepted."""
        ...

    def revoke(self, client: httpx.Client, tokens: Tokens) -> None:
        """Best effort: tell the provider to forget the authorization."""
        ...

    def raise_for(self, response: httpx.Response) -> None:
        """Turn an unsuccessful response into one of the errors above."""
        ...

    def resources(self, api: Api, email: str) -> list[Resource]:
        """What the user with this verified address may choose."""
        ...

    def items(self, api: Api, selection: list[str], owner: str) -> Iterator[Item]:
        """Every document in the selection. Must raise rather than return an incomplete list,
        because whatever is missing from it is deleted. `owner` is the principal of the user
        who connected the account."""
        ...


def token_request(client: httpx.Client, url: str, data=None, **kwargs) -> dict:
    """POST to an OAuth token endpoint."""
    try:
        response = client.post(url, data=data, **kwargs)
        body = response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise Transient("The source could not be reached.") from error
    if response.status_code == 429:
        raise RateLimited("The source asked to slow down.", retry_after(response))
    if response.status_code >= 500:
        raise Transient("The source is unavailable.")
    if body.get("error") in ("invalid_grant", "invalid_refresh_token", "token_revoked"):
        raise Revoked("Access was revoked.")
    if not response.is_success or body.get("ok") is False:
        raise ConnectorError("The source refused the authorization.")
    return body
