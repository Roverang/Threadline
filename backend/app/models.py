from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from pgvector.sqlalchemy import HALFVEC
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {datetime: DateTime(timezone=True)}


class Role(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    MEMBER = "member"


class User(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True)  # always stored lowercase
    name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str | None] = mapped_column(String(255))  # null for OAuth-only users
    email_verified_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    @property
    def email_verified(self) -> bool:
        return self.email_verified_at is not None


class EmailToken(Base):
    """A single-use link sent by email. Only the hash of its secret is stored."""

    __tablename__ = "email_tokens"
    __table_args__ = (CheckConstraint("purpose IN ('verify', 'reset')", name="purpose"),)

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    purpose: Mapped[str] = mapped_column(String(16))
    expires_at: Mapped[datetime]


class OAuthAccount(Base):
    __tablename__ = "oauth_accounts"

    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    subject: Mapped[str] = mapped_column(String(255), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AuthSession(Base):
    """One signed-in browser. Holds hashes of the refresh secret, never the secret itself."""

    __tablename__ = "auth_sessions"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    current_hash: Mapped[str] = mapped_column(String(64))
    previous_hash: Mapped[str | None] = mapped_column(String(64))
    rotated_at: Mapped[datetime | None]
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Workspace(Base):
    """The tenant boundary. Every tenant-owned table must carry a workspace_id."""

    __tablename__ = "workspaces"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (CheckConstraint("role IN ('owner', 'admin', 'member')", name="role"),)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    role: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Invitation(Base):
    """An offer of membership, waiting to be accepted by whoever reads mail at an address."""

    __tablename__ = "invitations"
    __table_args__ = (
        UniqueConstraint("workspace_id", "email"),
        CheckConstraint("role IN ('admin', 'member')", name="role"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    email: Mapped[str] = mapped_column(String(320))  # lowercase
    role: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    invited_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    expires_at: Mapped[datetime]


class DocumentStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class Visibility(StrEnum):
    WORKSPACE = "workspace"  # every member
    RESTRICTED = "restricted"  # the uploader, named members, owners and admins


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id",
            "content_hash",
            "uploaded_by",
            name="uq_documents_workspace_content_uploader",
        ),
        # Lets chunks reference both columns, so a chunk cannot name the wrong workspace.
        UniqueConstraint("id", "workspace_id", name="uq_documents_id_workspace"),
        Index("ix_documents_workspace_created", "workspace_id", "created_at"),
        CheckConstraint("status IN ('queued', 'processing', 'ready', 'failed')", name="status"),
        CheckConstraint("kind IN ('pdf', 'docx', 'md', 'txt')", name="kind"),
        CheckConstraint("visibility IN ('workspace', 'restricted')", name="visibility"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workspace_id: Mapped[UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    uploaded_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    filename: Mapped[str] = mapped_column(String(255))  # for display only, never used as a path
    # Who may read it: see app.access.
    visibility: Mapped[str] = mapped_column(
        String(16), default=Visibility.WORKSPACE, server_default=Visibility.WORKSPACE
    )
    kind: Mapped[str] = mapped_column(String(8))
    size_bytes: Mapped[int]
    content_hash: Mapped[str] = mapped_column(String(64))  # SHA-256 of the uploaded bytes
    status: Mapped[str] = mapped_column(String(16), default=DocumentStatus.QUEUED)
    error: Mapped[str | None] = mapped_column(String(300))  # shown to users
    attempts: Mapped[int] = mapped_column(default=0)
    # The processing run that currently owns the document. Results from any other are discarded.
    run_id: Mapped[UUID | None]
    # PDF pages are separated by form feeds, so page numbers can be recovered later.
    extracted_text: Mapped[str | None] = mapped_column(Text, deferred=True)
    character_count: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    @property
    def storage_key(self) -> str:
        """Built only from server-generated ids, so uploads cannot influence the path."""
        return f"{self.workspace_id}/{self.id}"


class DocumentGrant(Base):
    """A member a restricted document is shared with."""

    __tablename__ = "document_grants"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["documents.id", "documents.workspace_id"],
            ondelete="CASCADE",
            name="fk_document_grants_document",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "user_id"],
            ["memberships.workspace_id", "memberships.user_id"],
            ondelete="CASCADE",
            name="fk_document_grants_membership",
        ),
        Index("ix_document_grants_member", "workspace_id", "user_id"),
    )

    document_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID]
    user_id: Mapped[UUID] = mapped_column(primary_key=True)


class Chunk(Base):
    """A searchable passage of a document. Search ignores it until the document is ready."""

    __tablename__ = "chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["documents.id", "documents.workspace_id"],
            ondelete="CASCADE",
            name="fk_chunks_document",
        ),
        UniqueConstraint("document_id", "position", name="uq_chunks_document_position"),
        # Finds the embedding of identical text, and serves exact search in small workspaces.
        Index("ix_chunks_reuse", "workspace_id", "embedding_key", "content_hash"),
        # Approximate index for the default dimensions; app.reindex adds one for any other.
        Index(
            "ix_chunks_embedding_768",
            text("(embedding::halfvec(768)) halfvec_cosine_ops"),
            postgresql_using="hnsw",
            postgresql_where=text("vector_dims(embedding) = 768"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    document_id: Mapped[UUID]
    workspace_id: Mapped[UUID]
    position: Mapped[int]  # order within the document, from 0
    page: Mapped[int | None]  # from 1; PDFs only
    start: Mapped[int]  # character offset into the document's extracted_text
    text: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))  # SHA-256 of text
    embedding_key: Mapped[str] = mapped_column(String(200))  # see Embedder.key
    # No fixed length, so the dimensions stay configurable.
    embedding: Mapped[list[float]] = mapped_column(HALFVEC(), deferred=True)
