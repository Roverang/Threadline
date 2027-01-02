from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field, StringConstraints

from app.models import DocumentStatus, Role, Visibility


def _printable(value: str) -> str:
    if not value.isprintable():
        raise ValueError("must not contain control characters")
    return value


Email = Annotated[EmailStr, AfterValidator(str.lower)]
Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    AfterValidator(_printable),
]


NewPassword = Annotated[str, Field(min_length=12, max_length=128)]
Token = Annotated[str, Field(min_length=1, max_length=100)]


class ProviderOut(BaseModel):
    id: str
    title: str


class ConnectionOut(BaseModel):
    id: UUID
    provider: str
    title: str
    account: str
    owner: str | None
    mine: bool
    status: str
    syncing: bool
    selected: int
    last_synced_at: datetime | None
    error: str | None
    warning: str | None


class ConnectorsOut(BaseModel):
    providers: list[ProviderOut]  # those that can be connected
    connections: list[ConnectionOut]


class AuthorizeOut(BaseModel):
    authorize_url: str


class ResourceOut(BaseModel):
    id: str
    name: str
    selected: bool


class SelectionIn(BaseModel):
    ids: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(max_length=200)


class RegisterIn(BaseModel):
    email: Email
    name: Name
    password: NewPassword


class TokenIn(BaseModel):
    token: Token


class ForgotPasswordIn(BaseModel):
    email: Email


class ResetPasswordIn(BaseModel):
    token: Token
    password: NewPassword


class LoginIn(BaseModel):
    email: Email
    password: str = Field(max_length=128)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    name: str
    email_verified: bool


class AuthOut(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105
    expires_in: int
    user: UserOut
    demo: bool


class ProvidersOut(BaseModel):
    google: bool


class WorkspaceIn(BaseModel):
    name: Name


class WorkspaceOut(BaseModel):
    id: UUID
    name: str
    role: Role
    created_at: datetime


class MemberOut(BaseModel):
    user_id: UUID
    name: str
    email: str
    role: Role


class RoleIn(BaseModel):
    role: Role


class InvitationIn(BaseModel):
    email: Email
    # Ownership is given to members, not offered to addresses.
    role: Literal[Role.ADMIN, Role.MEMBER] = Role.MEMBER


class InvitationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    role: Role
    expires_at: datetime


class InvitationPreview(BaseModel):
    workspace_name: str
    email: str
    role: Role


class DocumentOut(BaseModel):
    id: UUID
    filename: str
    kind: str
    size_bytes: int
    status: DocumentStatus
    error: str | None
    character_count: int | None
    visibility: Visibility
    can_retry: bool
    can_delete: bool
    can_share: bool
    source: str | None  # the connector it was imported by
    created_at: datetime
    updated_at: datetime


class AccessIn(BaseModel):
    visibility: Visibility
    # Ignored unless restricted. Owners, admins and the uploader need no entry.
    user_ids: list[UUID] = Field(default=[], max_length=500)


class AccessOut(BaseModel):
    visibility: Visibility
    user_ids: list[UUID]


class DocumentPage(BaseModel):
    items: list[DocumentOut]
    total: int
    max_upload_bytes: int


class SearchIn(BaseModel):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    limit: int = Field(default=10, ge=1, le=20)


class SearchResult(BaseModel):
    document_id: UUID
    filename: str
    page: int | None
    position: int
    excerpt: str
    score: float  # cosine similarity; comparable only within one search


class SearchOut(BaseModel):
    results: list[SearchResult]


class TurnIn(BaseModel):
    question: str = Field(max_length=500)
    answer: str = Field(max_length=8000)


class QuestionIn(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    # Conversations are not stored, so the client repeats the earlier turns.
    history: list[TurnIn] = Field(default=[], max_length=10)


class StatementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    text: str
    citations: list[int]  # numbers of the answer's citations, from 1


class CitationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    document_id: UUID
    filename: str
    page: int | None
    quote: str
    excerpt: str


class AnswerOut(BaseModel):
    """No statements means the documents do not contain enough to answer."""

    model_config = ConfigDict(from_attributes=True)

    statements: list[StatementOut]
    citations: list[CitationOut]
    omitted: int
