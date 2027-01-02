"""Notion, through the public API with the read content capability.

The user picks pages on Notion's own authorization screen. Chosen pages are imported with the
pages below them. Notion's API does not say who else may see a page, so an imported page can be
read only by the person who connected the account.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from urllib.parse import urlencode

import httpx

from app.config import get_settings
from app.connectors.base import (
    Account,
    Api,
    ConnectorError,
    Item,
    NotFound,
    RateLimited,
    Resource,
    Tokens,
    Transient,
    Unauthorized,
    retry_after,
    token_request,
)

API = "https://api.notion.com/v1"
VERSION = {"Notion-Version": "2026-12-01"}
MAX_PAGES = 10_000
PARTIAL = "_Some of this page could not be imported._"


class Notion:
    provider = "notion"
    title = "Notion"

    def _auth(self) -> tuple[str, str]:
        settings = get_settings()
        return settings.notion_client_id, settings.notion_client_secret.get_secret_value()

    def authorize_url(self, state: str, verifier: str, redirect_uri: str) -> str:
        params = {
            "client_id": get_settings().notion_client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "owner": "user",
            "state": state,
        }
        return f"{API}/oauth/authorize?{urlencode(params)}"

    def _token(self, client: httpx.Client, body: dict) -> dict:
        return token_request(
            client, f"{API}/oauth/token", json=body, auth=self._auth(), headers=VERSION
        )

    def exchange(
        self, client: httpx.Client, code: str, verifier: str, redirect_uri: str
    ) -> tuple[Tokens, Account]:
        body = self._token(
            client,
            {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri},
        )
        user = (body.get("owner") or {}).get("user") or {}
        account = Account(
            f"{body['workspace_id']}:{user.get('id', body.get('bot_id'))}",
            body.get("workspace_name") or "Notion workspace",
        )
        return Tokens(body["access_token"], body.get("refresh_token")), account

    def refresh(self, client: httpx.Client, tokens: Tokens) -> Tokens:
        body = self._token(client, {"grant_type": "refresh_token", "refresh_token": tokens.refresh})
        return Tokens(body["access_token"], body.get("refresh_token") or tokens.refresh)

    def revoke(self, client: httpx.Client, tokens: Tokens) -> None:
        client.post(
            f"{API}/oauth/revoke",
            json={"token": tokens.access},
            auth=self._auth(),
            headers=VERSION,
        )

    def raise_for(self, response: httpx.Response) -> None:
        if response.is_success:
            return
        status = response.status_code
        try:
            body = response.json()
            code = body.get("code", "")
            reason = (body.get("additional_data") or {}).get("rate_limit_reason")
        except ValueError:
            code, reason = "", None
        if status == 401:
            raise Unauthorized("Notion did not accept the access token.")
        if status in (429, 529) and reason != "public_api_request_blocked":
            raise RateLimited("Notion asked to slow down.", retry_after(response))
        if status >= 500:
            raise Transient("Notion is unavailable.")
        if status == 404:
            raise NotFound("Not found in Notion.")
        raise ConnectorError(f"Notion refused the request ({code or status}).")

    def _search(self, api: Api) -> Iterator[dict]:
        """The pages shared with the connection."""
        body = {"filter": {"property": "object", "value": "page"}, "page_size": 100}
        count = 0
        while True:
            page = api.post(f"{API}/search", json=body, headers=VERSION).json()
            if (page.get("request_status") or {}).get("type") == "incomplete":
                raise ConnectorError("Notion could not list every page shared with Threadline.")
            for found in page["results"]:
                count += 1
                if count > MAX_PAGES:
                    raise ConnectorError("Too many pages are shared with Threadline.")
                yield found
            if not page.get("has_more"):
                return
            body["start_cursor"] = page["next_cursor"]

    def resources(self, api: Api, email: str) -> list[Resource]:
        pages = [Resource(page["id"], _title(page)) for page in self._search(api) if _live(page)]
        return sorted(pages, key=lambda page: page.name.casefold())

    def items(self, api: Api, selection: list[str], owner: str) -> Iterator[Item]:
        pages = {page["id"]: page for page in self._search(api)}
        # Notion does not promise that search lists everything, so chosen pages are asked for.
        for page_id in selection:
            if page_id not in pages:
                try:
                    found = api.get(f"{API}/pages/{page_id}", headers=VERSION)
                except NotFound:
                    continue
                pages[page_id] = found.json()
        children: dict[str, list[str]] = {}
        for page in pages.values():
            if parent := page.get("parent", {}).get("page_id"):
                children.setdefault(parent, []).append(page["id"])

        pending, seen = [page_id for page_id in selection if page_id in pages], set()
        while pending:
            page_id = pending.pop()
            if page_id in seen or not _live(pages[page_id]):
                continue  # what is below a deleted page is deleted with it
            seen.add(page_id)
            pending += children.get(page_id, [])
            page = pages[page_id]
            title = _title(page)
            yield Item(
                external_id=page_id,
                name=f"{title[:200]}.md",
                version=_version(page["last_edited_time"]),
                principals={owner: None},
                fetch=partial(self._page, api, page_id, title),
            )

    def _page(self, api: Api, page_id: str, title: str) -> bytes:
        body = api.get(f"{API}/pages/{page_id}/markdown", headers=VERSION).json()
        parts = [f"# {title}", body["markdown"]]
        if body.get("truncated") or body.get("unknown_block_ids"):
            parts.append(PARTIAL)
        return "\n\n".join(parts).replace("\x00", "").encode()


def _live(page: dict) -> bool:
    return not (page.get("in_trash") or page.get("is_archived"))


def _title(page: dict) -> str:
    for value in page.get("properties", {}).values():
        if value.get("type") == "title":
            text = "".join(part.get("plain_text", "") for part in value["title"]).strip()
            return text or "Untitled"
    return "Untitled"


def _version(edited: str) -> str | None:
    """Edit times are given to the minute, so a recent one may stand for a later edit too."""
    recent = datetime.now(UTC) - datetime.fromisoformat(edited) < timedelta(minutes=2)
    return None if recent else edited
