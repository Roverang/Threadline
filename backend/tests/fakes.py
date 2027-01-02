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
