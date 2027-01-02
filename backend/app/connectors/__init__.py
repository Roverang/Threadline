"""The sources Threadline can import from."""

import httpx

from app.config import get_settings
from app.connectors.base import Connector
from app.connectors.google_drive import GoogleDrive
from app.connectors.notion import Notion
from app.connectors.slack import Slack

REGISTRY: dict[str, Connector] = {
    connector.provider: connector for connector in (GoogleDrive(), Slack(), Notion())
}

# Tests replace this to stand in for the providers.
transport: httpx.BaseTransport | None = None


def client() -> httpx.Client:
    return httpx.Client(timeout=30, transport=transport, follow_redirects=True)


def enabled(provider: str) -> bool:
    settings = get_settings()
    return (
        provider in REGISTRY
        and not settings.demo_mode
        and getattr(settings, f"{provider}_client_id") is not None
    )


def redirect_uri(provider: str) -> str:
    return f"{get_settings().public_url}/api/v1/connectors/{provider}/callback"
