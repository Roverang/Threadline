"""Stand-ins for the providers' APIs, behaving as their documentation describes.

They prove how Threadline treats the responses they give, not that the real services give them.
All names and contents are synthetic.
"""

import re
from collections import Counter
from urllib.parse import parse_qs

import httpx


def reply(body=None, status=200, headers=None, **kwargs) -> httpx.Response:
    return httpx.Response(status, json=body, headers=headers, **kwargs)


def form(request: httpx.Request) -> dict:
    return {key: values[0] for key, values in parse_qs(request.content.decode()).items()}


class Fake:
    def __init__(self) -> None:
        self.calls = Counter()
        self.failures: list[tuple[str, httpx.Response]] = []  # (path pattern, response)
        self.refresh_revoked = False
        self.issued = 0

    def fail(self, pattern: str, response: httpx.Response, times: int = 1) -> None:
        self.failures += [(pattern, response)] * times

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        for index, (pattern, response) in enumerate(self.failures):
            if re.search(pattern, path):
                del self.failures[index]
                return response
        return self.handle(request, path)

    def handle(self, request: httpx.Request, path: str) -> httpx.Response:
        raise NotImplementedError


FOLDER = "application/vnd.google-apps.folder"
DOC = "application/vnd.google-apps.document"


class FakeDrive(Fake):
    def __init__(self, account="uma@example.com") -> None:
        super().__init__()
        self.account = account
        self.files: dict[str, dict] = {}
        self.permissions: dict[str, list[dict]] = {}  # what permissions.list returns
        self.revoked: list[str] = []
        self.add_folder("shared", "Shared folder")

    def add_folder(self, file_id, name, parent="root"):
        self.files[file_id] = {"id": file_id, "name": name, "mimeType": FOLDER, "parent": parent}

    def add(self, file_id, name, content, *, parent="shared", mime=DOC, readers=None, **extra):
        """`readers` is what the API returns as permissions; None when the user may not share."""
        file = {"id": file_id, "name": name, "mimeType": mime, "parent": parent}
        file |= {"content": content, "modifiedTime": "2027-01-01T00:00:00Z", **extra}
        if readers is not None:
            file["permissions"] = [
                {"type": "user", "emailAddress": who} if isinstance(who, str) else who
                for who in readers
            ]
        file["capabilities"] = {"canShare": readers is not None}
        self.files[file_id] = file

    def edit(self, file_id, content):
        self.files[file_id] |= {"content": content, "modifiedTime": "2027-01-02T00:00:00Z"}

    def handle(self, request, path):
        if path == "/token":
            sent = form(request)
            if sent["grant_type"] == "refresh_token" and self.refresh_revoked:
                return reply({"error": "invalid_grant"}, 400)
            self.issued += 1
            body = {"access_token": f"drive-access-{self.issued}", "expires_in": 3600}
            if sent["grant_type"] == "authorization_code":
                scope = "https://www.googleapis.com/auth/drive.readonly"
                body |= {"refresh_token": "drive-refresh", "scope": scope}
            self.calls[sent["grant_type"]] += 1
            return reply(body)
        if path == "/revoke":
            self.revoked.append(form(request)["token"])
            return reply({})
        if not request.headers.get("authorization", "").startswith("Bearer drive-access-"):
            return reply({"error": {"errors": [{"reason": "authError"}]}}, 401)
        path = path.removeprefix("/drive/v3")
        if path == "/about":
            return reply({"user": {"permissionId": self.account, "emailAddress": self.account}})
        if path == "/files":
            self.calls["list"] += 1
            query = request.url.params["q"]
            if parent := re.match(r"'([\w-]+)' in parents", query):
                found = [f for f in self.files.values() if f["parent"] == parent[1]]
            else:
                found = [f for f in self.files.values() if f["mimeType"] == FOLDER]
            hidden = ("content", "parent")
            return reply(
                {"files": [{k: v for k, v in f.items() if k not in hidden} for f in found]}
            )
        file_id, _, action = path.removeprefix("/files/").partition("/")
        if action == "permissions":
            if file_id not in self.permissions:
                return reply(
                    {"error": {"errors": [{"reason": "insufficientFilePermissions"}]}}, 403
                )
            return reply({"permissions": self.permissions[file_id]})
        self.calls["content"] += 1
        if file_id not in self.files:
            return reply({"error": {"errors": [{"reason": "notFound"}]}}, 404)
        return httpx.Response(200, content=self.files[file_id]["content"].encode())


class FakeSlack(Fake):
    def __init__(self) -> None:
        super().__init__()
        self.users: dict[str, dict] = {}
        self.channels: dict[str, dict] = {}
        self.messages: dict[str, list[dict]] = {}
        self.replies: dict[tuple[str, str], list[dict]] = {}
        self.revoked: list[str] = []
        self.token_error: str | None = None

    def add_user(self, user_id, email, **flags):
        self.users[user_id] = {"id": user_id, "name": email.split("@")[0], **flags}
        self.users[user_id]["profile"] = {"email": email}

    def add_channel(self, channel_id, name, members, private=False):
        self.channels[channel_id] = {"id": channel_id, "name": name, "is_private": private}
        self.channels[channel_id] |= {"is_member": True, "members": members}
        self.messages[channel_id] = []

    def post(self, channel_id, user, text, ts, **extra):
        message = {"user": user, "text": text, "ts": f"{ts:.6f}", **extra}
        self.messages[channel_id].append(message)
        return message

    def handle(self, request, path):
        method = path.removeprefix("/api/")
        if method == "oauth.v2.access":
            body = {"ok": True, "access_token": "slack-bot", "team": {"id": "T1", "name": "Fern"}}
            scopes = "channels:read,channels:history,groups:read,groups:history,"
            return reply(body | {"scope": scopes + "users:read,users:read.email"})
        if method == "auth.revoke":
            self.revoked.append(request.headers["authorization"].removeprefix("Bearer "))
            return reply({"ok": True})
        if self.token_error:
            return reply({"ok": False, "error": self.token_error})
        self.calls[method] += 1
        params = request.url.params
        channel = self.channels.get(params.get("channel"))
        if method == "users.list":
            return reply({"ok": True, "members": list(self.users.values())})
        if method == "conversations.list":
            shown = [{k: v for k, v in c.items() if k != "members"} for c in self.channels.values()]
            return reply({"ok": True, "channels": shown})
        if channel is None:
            return reply({"ok": False, "error": "channel_not_found"})
        if method == "conversations.members":
            return reply({"ok": True, "members": channel["members"]})
        if method == "conversations.history":
            oldest, latest = float(params["oldest"]), float(params["latest"])
            found = [m for m in self.messages[channel["id"]] if oldest <= float(m["ts"]) <= latest]
            return reply({"ok": True, "messages": found[::-1]})
        key = (channel["id"], params["ts"])
        parent = next(m for m in self.messages[channel["id"]] if m["ts"] == params["ts"])
        return reply({"ok": True, "messages": [parent, *self.replies.get(key, [])]})
