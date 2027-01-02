"""Google Drive, through the Drive API v3 with the read-only scope.

Imports the files in chosen folders. A file's readers are taken from its permissions. Google
shows those only to users who may share the file; where they cannot be read, only the person who
connected the account can read the document here.
"""

import base64
import hashlib
import re
from collections.abc import Iterator
from datetime import datetime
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
    expiry,
    retry_after,
    token_request,
)

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/drive/v3"
SCOPE = "https://www.googleapis.com/auth/drive.readonly"

FOLDER = "application/vnd.google-apps.folder"
# Google's own formats are exported; each gets an extension that says what it became.
EXPORTS = {
    "application/vnd.google-apps.document": ("text/markdown", ".md"),
    "application/vnd.google-apps.spreadsheet": ("text/csv", ".csv.txt"),  # first sheet only
    "application/vnd.google-apps.presentation": ("text/plain", ".txt"),
}
DOWNLOADS = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "text/markdown": ".md",
    "text/plain": ".txt",
}
_PERMISSIONS = "type,emailAddress,domain,allowFileDiscovery,expirationTime,deleted,view"
_FILE = (
    "id,name,mimeType,modifiedTime,md5Checksum,driveId,capabilities/canShare,"
    f"permissions({_PERMISSIONS})"
)
_ID = re.compile(r"[\w-]{1,200}", re.ASCII)
MAX_FOLDERS = 500


class GoogleDrive:
    provider = "google_drive"
    title = "Google Drive"

    def _client_values(self) -> dict[str, str]:
        settings = get_settings()
        return {
            "client_id": settings.google_drive_client_id,
            "client_secret": settings.google_drive_client_secret.get_secret_value(),
        }

    def authorize_url(self, state: str, verifier: str, redirect_uri: str) -> str:
        digest = hashlib.sha256(verifier.encode()).digest()
        params = {
            "client_id": get_settings().google_drive_client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            "state": state,
            "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
            "code_challenge_method": "S256",
            "access_type": "offline",  # a refresh token, for synchronizing later
            "prompt": "consent select_account",  # which is only sent with consent
        }
        return f"{AUTHORIZE_URL}?{urlencode(params)}"

    def exchange(
        self, client: httpx.Client, code: str, verifier: str, redirect_uri: str
    ) -> tuple[Tokens, Account]:
        body = token_request(
            client,
            TOKEN_URL,
            {
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": redirect_uri,
                **self._client_values(),
            },
        )
        # People can refuse individual permissions and still complete the screen.
        if SCOPE not in body.get("scope", "").split() or not body.get("refresh_token"):
            raise ConnectorError("Google Drive access was not granted.")
        tokens = Tokens(body["access_token"], body["refresh_token"], expiry(body.get("expires_in")))
        api = Api(tokens, client, lambda current: current, self.raise_for)
        user = api.get(f"{API}/about", params={"fields": "user(emailAddress,permissionId)"}).json()[
            "user"
        ]
        return tokens, Account(user["permissionId"], user["emailAddress"])

    def refresh(self, client: httpx.Client, tokens: Tokens) -> Tokens:
        body = token_request(
            client,
            TOKEN_URL,
            {
                "grant_type": "refresh_token",
                "refresh_token": tokens.refresh,
                **self._client_values(),
            },
        )
        return Tokens(
            body["access_token"],
            body.get("refresh_token") or tokens.refresh,
            expiry(body.get("expires_in")),
        )

    def revoke(self, client: httpx.Client, tokens: Tokens) -> None:
        client.post(REVOKE_URL, data={"token": tokens.refresh or tokens.access})

    def raise_for(self, response: httpx.Response) -> None:
        if response.is_success:
            return
        status = response.status_code
        try:
            reason = response.json()["error"]["errors"][0]["reason"]
        except (ValueError, KeyError, IndexError, TypeError):
            reason = ""
        if status == 401:
            raise Unauthorized("Google Drive did not accept the access token.")
        if status == 429 or reason in ("rateLimitExceeded", "userRateLimitExceeded"):
            raise RateLimited("Google Drive asked to slow down.", retry_after(response))
        if status >= 500:
            raise Transient("Google Drive is unavailable.")
        if status == 404:
            raise NotFound("Not found in Google Drive.")
        raise ConnectorError(f"Google Drive refused the request ({reason or status}).")

    def _list(self, api: Api, query: str, fields: str) -> Iterator[dict]:
        params = {
            "q": query,
            "fields": f"nextPageToken,incompleteSearch,files({fields})",
            "pageSize": 100,
            "corpora": "allDrives",
            "includeItemsFromAllDrives": "true",
            "supportsAllDrives": "true",
        }
        while True:
            body = api.get(f"{API}/files", params=params).json()
            if body.get("incompleteSearch"):
                raise Transient("Google Drive returned an incomplete list.")
            yield from body.get("files", [])
            if not (token := body.get("nextPageToken")):
                return
            params["pageToken"] = token

    def resources(self, api: Api, email: str) -> list[Resource]:
        query = f"mimeType = '{FOLDER}' and trashed = false"
        folders = []
        for folder in self._list(api, query, "id,name"):
            folders.append(Resource(folder["id"], folder["name"]))
            if len(folders) == MAX_FOLDERS:
                break
        return sorted(folders, key=lambda folder: folder.name.casefold())

    def items(self, api: Api, selection: list[str], owner: str) -> Iterator[Item]:
        pending = [folder for folder in selection if _ID.fullmatch(folder)]
        seen_folders, seen_files = set(pending), set()
        while pending:
            folder = pending.pop()
            for file in self._list(api, f"'{folder}' in parents and trashed = false", _FILE):
                if file["mimeType"] == FOLDER:
                    if file["id"] not in seen_folders:
                        seen_folders.add(file["id"])
                        pending.append(file["id"])
                        if len(seen_folders) > MAX_FOLDERS:
                            raise ConnectorError("Too many folders. Choose fewer.")
                elif file["id"] not in seen_files:
                    seen_files.add(file["id"])
                    if item := self._item(api, file, owner):
                        yield item

    def _item(self, api: Api, file: dict, owner: str) -> Item | None:
        name, mime = file["name"], file["mimeType"]
        url = f"{API}/files/{file['id']}"
        if mime in EXPORTS:
            export, suffix = EXPORTS[mime]
            name += suffix
            request = partial(api.get, f"{url}/export", params={"mimeType": export})
        elif mime in DOWNLOADS:
            if not name.lower().endswith((DOWNLOADS[mime], ".markdown")):
                name += DOWNLOADS[mime]
            request = partial(api.get, url, params={"alt": "media", "supportsAllDrives": "true"})
        else:
            return None  # images, videos and other formats without readable text
        return Item(
            external_id=file["id"],
            name=name[-255:],
            version=f"{file.get('modifiedTime')} {file.get('md5Checksum', '')}",
            principals={owner: None, **self._readers(api, file)},
            fetch=lambda: request().content,
        )

    def _readers(self, api: Api, file: dict) -> dict[str, datetime | None]:
        """Who Google would show this file to, as far as that can be established."""
        permissions = file.get("permissions")
        # Items in shared drives do not carry their permissions, which are listed separately.
        if permissions is None and (file.get("driveId") or file["capabilities"].get("canShare")):
            permissions = []
            params = {
                "fields": f"nextPageToken,permissions({_PERMISSIONS})",
                "supportsAllDrives": "true",
                "pageSize": 100,
            }
            try:
                while True:
                    body = api.get(f"{API}/files/{file['id']}/permissions", params=params).json()
                    permissions += body.get("permissions", [])
                    if not (token := body.get("nextPageToken")):
                        break
                    params["pageToken"] = token
            except RateLimited:
                raise
            except ConnectorError as error:
                if isinstance(error, Transient):
                    raise
                return {}  # not ours to see
        readers: dict[str, datetime | None] = {}
        for permission in permissions or []:
            if permission.get("deleted") or permission.get("view"):
                continue  # gone, or only a published or metadata view
            kind = permission.get("type")
            # Without discovery, a link is needed to find the file. Threadline would give it
            # to people who never had the link.
            discoverable = permission.get("allowFileDiscovery") is True
            if kind == "user" and (address := permission.get("emailAddress")):
                principal = f"email:{address.lower()}"
            elif kind == "domain" and discoverable and permission.get("domain"):
                principal = f"domain:{permission['domain'].lower()}"
            elif kind == "anyone" and discoverable:
                principal = "anyone"
            else:
                continue  # including groups, whose members this scope cannot list
            ends = permission.get("expirationTime")
            readers[principal] = datetime.fromisoformat(ends) if ends else None
        return readers
