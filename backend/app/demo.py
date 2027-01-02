"""Demonstration mode: one shared, read-only account with bundled sample documents.

Visitors are signed in without credentials, so this must never share a database with real accounts.

    python -m app.demo    # create or update the sample workspace
"""

import hashlib
import logging
import time
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import BinaryIO
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import ingestion
from app.config import get_settings
from app.extraction import detect_kind
from app.models import Document, DocumentStatus, Membership, Role, User, Workspace

FILES = Path(__file__).parent / "demo_files"
_NAMESPACE = uuid5(NAMESPACE_URL, "https://threadline.example/demo")
USER_ID = uuid5(_NAMESPACE, "user")
WORKSPACE_ID = uuid5(_NAMESPACE, "workspace")

# Paths below /api/v1. Everything else is refused, so a route added later is closed until it is
# listed here.
ALLOWED = {
    ("GET", "/health/live"),
    ("GET", "/health/ready"),
    ("GET", "/auth/me"),
    ("GET", "/auth/providers"),
    ("POST", "/auth/refresh"),
    ("GET", "/workspaces"),
    ("GET", "/workspaces/{workspace_id}"),
    ("GET", "/workspaces/{workspace_id}/documents"),
    ("GET", "/workspaces/{workspace_id}/documents/{document_id}"),
    ("GET", "/workspaces/{workspace_id}/documents/{document_id}/file"),
    ("POST", "/workspaces/{workspace_id}/search"),
    ("POST", "/workspaces/{workspace_id}/answers"),
}


def _id(filename: str) -> UUID:
    return uuid5(_NAMESPACE, f"document:{filename}")


def _files() -> dict[UUID, Path]:
    return {_id(path.name): path for path in sorted(FILES.iterdir()) if path.is_file()}


class DemoStorage:
    """Serves the bundled files, so a demonstration needs no file hosting."""

    def put(self, key: str, file: BinaryIO) -> None:
        raise PermissionError("demonstration storage is read-only")

    def open(self, key: str) -> BinaryIO:
        from app.storage import StorageError

        try:
            return _files()[UUID(key.rpartition("/")[2])].open("rb")
        except (KeyError, ValueError, OSError) as error:
            raise StorageError("could not read file") from error

    def delete(self, key: str) -> None:
        raise PermissionError("demonstration storage is read-only")


def seed(db: Session) -> None:
    """Make the workspace match the bundled files. Safe to run again."""
    others = db.scalar(select(func.count()).select_from(User).where(User.id != USER_ID))
    if others:
        raise RuntimeError("This database has other accounts. Use a separate one for the demo.")
    if db.get(User, USER_ID) is None:
        db.add(User(id=USER_ID, email="visitor@demo.invalid", name="Visitor"))
        db.add(Workspace(id=WORKSPACE_ID, name="Fernhill Outfitters (sample company)"))
        db.flush()
        db.add(Membership(workspace_id=WORKSPACE_ID, user_id=USER_ID, role=Role.MEMBER))
        db.commit()
    account = db.get_one(User, USER_ID)
    account.email_verified_at = account.email_verified_at or datetime.now(UTC)
    db.commit()

    files = _files()
    existing = {document.id: document for document in db.scalars(select(Document))}
    for document_id, document in existing.items():
        path = files.get(document_id)
        if path is None or document.content_hash != _hash(path):
            db.delete(document)
    db.commit()

    for document_id, path in files.items():
        document = db.get(Document, document_id)
        if document is None:
            data = path.read_bytes()
            document = Document(
                id=document_id,
                workspace_id=WORKSPACE_ID,
                uploaded_by=USER_ID,
                filename=path.name,
                kind=detect_kind(path.name, BytesIO(data)),
                size_bytes=len(data),
                content_hash=_hash(path),
            )
            db.add(document)
        elif document.status != DocumentStatus.READY:
            document.status, document.attempts = DocumentStatus.QUEUED, 0
        db.commit()
        _process(db, document_id)


def _process(db: Session, document_id: UUID) -> None:
    while True:
        try:
            ingestion.process(db, document_id)
        except ingestion.RetryLater as error:  # ends after ingestion.MAX_ATTEMPTS
            time.sleep(max(error.retry_after, get_settings().task_retry_seconds))
            continue
        db.expire_all()
        document = db.get_one(Document, document_id)
        if document.status != DocumentStatus.READY:
            raise RuntimeError(f"{document.filename}: {document.error}")
        return


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    from app.db import get_engine

    logging.basicConfig(level=logging.INFO)
    if not get_settings().demo_mode:
        raise SystemExit("Set DEMO_MODE=true to seed the demonstration.")
    with Session(get_engine(), expire_on_commit=False) as db:
        seed(db)
        print(f"{db.scalar(select(func.count()).select_from(Document))} documents ready")


if __name__ == "__main__":
    main()
