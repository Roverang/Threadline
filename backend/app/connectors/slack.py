"""Slack, through the Web API with a bot token.

The bot sees only channels it has been invited to. Each chosen channel becomes one document per
calendar month. A private channel can be read by its members; a public one also by every full
member of the Slack workspace. Slack accounts are matched to Threadline by email address.

Each synchronization reads the current and previous month again, which picks up edits,
deletions and new replies. Older months are read once a day.
"""

import html
import re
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
    Revoked,
    Tokens,
    Transient,
    Unauthorized,
    expiry,
    retry_after,
    token_request,
)

AUTHORIZE_URL = "https://slack.com/oauth/v2/authorize"
API = "https://slack.com/api"
SCOPES = (
    "channels:read",
    "channels:history",
    "groups:read",
    "groups:history",
    "users:read",
    "users:read.email",
)
# Messages people wrote; not joins, topic changes and the like.
SUBTYPES = {None, "bot_message", "me_message", "file_share"}
_REFERENCE = re.compile(r"<([^<>]+)>")


class Slack:
    provider = "slack"
    title = "Slack"

    def _auth(self) -> tuple[str, str]:
        settings = get_settings()
        return settings.slack_client_id, settings.slack_client_secret.get_secret_value()

    def authorize_url(self, state: str, verifier: str, redirect_uri: str) -> str:
        params = {
            "client_id": get_settings().slack_client_id,
            "scope": ",".join(SCOPES),
            "redirect_uri": redirect_uri,
            "state": state,
        }
        return f"{AUTHORIZE_URL}?{urlencode(params)}"

    def exchange(
        self, client: httpx.Client, code: str, verifier: str, redirect_uri: str
    ) -> tuple[Tokens, Account]:
        data = {"code": code, "redirect_uri": redirect_uri}
        body = token_request(client, f"{API}/oauth.v2.access", data, auth=self._auth())
        if not set(SCOPES) <= set(body.get("scope", "").split(",")):
            raise ConnectorError("Slack did not grant the permissions needed.")
        if not body.get("team"):
            raise ConnectorError("Install the app to a single Slack workspace.")
        tokens = Tokens(
            body["access_token"], body.get("refresh_token"), expiry(body.get("expires_in"))
        )
        return tokens, Account(body["team"]["id"], body["team"]["name"])

    def refresh(self, client: httpx.Client, tokens: Tokens) -> Tokens:
        data = {"grant_type": "refresh_token", "refresh_token": tokens.refresh}
        body = token_request(client, f"{API}/oauth.v2.access", data, auth=self._auth())
        return Tokens(body["access_token"], body["refresh_token"], expiry(body.get("expires_in")))

    def revoke(self, client: httpx.Client, tokens: Tokens) -> None:
        client.post(f"{API}/auth.revoke", headers={"Authorization": f"Bearer {tokens.access}"})

    def raise_for(self, response: httpx.Response) -> None:
        if response.status_code == 429:
            raise RateLimited("Slack asked to slow down.", retry_after(response))
        if response.status_code >= 500:
            raise Transient("Slack is unavailable.")
        try:
            body = response.json()
        except ValueError:
            raise Transient("Slack sent an unreadable response.") from None
        if body.get("ok"):
            return
        error = body.get("error", "unknown_error")
        if error == "ratelimited":
            raise RateLimited("Slack asked to slow down.", retry_after(response))
        if error in ("token_expired", "invalid_auth"):
            raise Unauthorized("Slack did not accept the access token.")
        if error in ("token_revoked", "account_inactive", "not_authed"):
            raise Revoked("Access was revoked.")
        if error in ("channel_not_found", "not_in_channel", "thread_not_found"):
            raise NotFound("Not found in Slack.")
        if error in ("internal_error", "fatal_error", "service_unavailable", "request_timeout"):
            raise Transient("Slack is unavailable.")
        raise ConnectorError(f"Slack refused the request ({error}).")

    def _pages(self, api: Api, method: str, key: str, **params) -> Iterator:
        params = {"limit": 200, **params}
        while True:
            body = api.get(f"{API}/{method}", params=params).json()
            yield from body[key]
            if not (cursor := body.get("response_metadata", {}).get("next_cursor")):
                return
            params["cursor"] = cursor

    def _users(self, api: Api) -> dict[str, dict]:
        return {user["id"]: user for user in self._pages(api, "users.list", "members")}

    def _channels(self, api: Api) -> Iterator[dict]:
        types = "public_channel,private_channel"
        for channel in self._pages(api, "conversations.list", "channels", types=types):
            if channel.get("is_member"):
                yield channel

    def _members(self, api: Api, channel: str, users: dict[str, dict]) -> set[str]:
        """The addresses of the people in a channel."""
        members = self._pages(api, "conversations.members", "members", channel=channel)
        return {address for member in members if (address := _address(users.get(member)))}

    def resources(self, api: Api, email: str) -> list[Resource]:
        users = self._users(api)
        own = [user for user in users.values() if _address(user) == email]
        if not own:
            raise ConnectorError(f"No Slack account in this workspace uses {email}.")
        full_member = any(_full_member(user) for user in own)
        found = []
        for channel in self._channels(api):
            # A private channel's name is shown only to people who are in it.
            public = full_member and not channel.get("is_private")
            if public or email in self._members(api, channel["id"], users):
                found.append(Resource(channel["id"], f"#{channel['name']}"))
        return sorted(found, key=lambda channel: channel.name)

    def items(self, api: Api, selection: list[str], owner: str) -> Iterator[Item]:
        users = self._users(api)
        everyone = {_address(user) for user in users.values() if _full_member(user)} - {None}
        now = datetime.now(UTC)
        oldest = now - timedelta(days=get_settings().slack_history_days)
        previous = now.replace(day=1) - timedelta(days=1)
        recent = {(now.year, now.month), (previous.year, previous.month)}
        for channel in self._channels(api):
            if channel["id"] not in selection:
                continue
            try:
                readers = self._members(api, channel["id"], users)
            except NotFound:
                continue
            if not channel.get("is_private"):
                readers |= everyone
            # Only what Slack says: connecting the app does not make someone a reader.
            principals = {f"email:{address}": None for address in sorted(readers)}
            for year, month in _months(oldest, now):
                yield Item(
                    external_id=f"{channel['id']}:{year}-{month:02}",
                    name=f"#{channel['name']} {year}-{month:02}.md",
                    version=None if (year, month) in recent else f"{now:%Y-%m-%d}",
                    principals=principals,
                    fetch=partial(self._month, api, channel, users, year, month),
                )

    def _month(
        self, api: Api, channel: dict, users: dict[str, dict], year: int, month: int
    ) -> bytes | None:
        start = datetime(year, month, 1, tzinfo=UTC)
        end = datetime(year + month // 12, month % 12 + 1, 1, tzinfo=UTC)
        bounds = {"channel": channel["id"], "oldest": start.timestamp(), "latest": end.timestamp()}
        messages = self._pages(api, "conversations.history", "messages", inclusive="true", **bounds)
        entries = []
        for message in sorted(messages, key=lambda found: float(found["ts"])):
            if float(message["ts"]) >= end.timestamp() or message.get("subtype") not in SUBTYPES:
                continue
            entries.append(_render(message, users))
            if message.get("reply_count"):
                replies = self._pages(
                    api,
                    "conversations.replies",
                    "messages",
                    channel=channel["id"],
                    ts=message["ts"],
                )
                for reply in replies:
                    if reply["ts"] != message["ts"]:
                        entries.append("> " + _render(reply, users).replace("\n", "\n> "))
        if not entries:
            return None
        title = f"# #{channel['name']}, {year}-{month:02}"
        return "\n\n".join([title, *entries]).replace("\x00", "").encode()


def _address(user: dict | None) -> str | None:
    if not user or user.get("deleted") or user.get("is_bot"):
        return None
    return (user.get("profile", {}).get("email") or "").lower() or None


def _full_member(user: dict) -> bool:
    """Not a guest, who sees only the channels they are in."""
    return not (user.get("is_restricted") or user.get("is_ultra_restricted"))


def _months(first: datetime, last: datetime) -> Iterator[tuple[int, int]]:
    year, month = first.year, first.month
    while (year, month) <= (last.year, last.month):
        yield year, month
        year, month = year + month // 12, month % 12 + 1


def _name(users: dict[str, dict], user_id: str | None) -> str | None:
    user = users.get(user_id)
    if user is None:
        return None
    return user.get("real_name") or user.get("name")


def _render(message: dict, users: dict[str, dict]) -> str:
    author = _name(users, message.get("user")) or message.get("username") or "Someone"
    when = datetime.fromtimestamp(float(message["ts"]), UTC)

    def readable(match: re.Match) -> str:
        target, _, label = match[1].partition("|")
        if target.startswith("@"):
            return f"@{_name(users, target[1:]) or label or 'someone'}"
        if target.startswith("#"):
            return f"#{label or 'channel'}"
        if target.startswith("!"):
            return f"@{target[1:]}"
        return f"{label} ({target})" if label else target

    text = html.unescape(_REFERENCE.sub(readable, message.get("text", "")))
    files = ", ".join(file.get("name", "file") for file in message.get("files", []))
    if files:
        text = f"{text}\nAttached: {files}".strip()
    return f"**{author}**, {when:%Y-%m-%d %H:%M} UTC:\n{text}"
