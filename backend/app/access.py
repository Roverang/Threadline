"""Which documents a user may read. Every query that returns document content uses this.

Uploaded documents: a member may read one that is shared with the workspace, that they uploaded,
or that was shared with them by name. Owners and admins may read every upload: they can change
who has access, so hiding an upload from them could not be enforced.

Imported documents: the source decides. A member may read one only if the source gives it to
them (see DocumentPrincipal), whatever their role, and only while the connection it came through
is working and has recently confirmed who may read it. Nobody can widen this in Threadline.

The rule is a condition inside the query, so that hidden documents never affect results,
counts or ranking, and it is evaluated against membership as it is when the query runs.
"""

from datetime import timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, and_, func, or_, select

from app.config import get_settings
from app.models import (
    Connection,
    ConnectionStatus,
    Document,
    DocumentGrant,
    DocumentPrincipal,
    Membership,
    Role,
    User,
    Visibility,
)


def readable(user_id: UUID) -> ColumnElement[bool]:
    """A condition on Document for a query's WHERE clause."""
    return and_(
        _member(user_id),
        or_(
            and_(Document.connection_id.is_(None), _upload_rule(user_id)),
            and_(Document.connection_id.is_not(None), _source_current(), _source_gives(user_id)),
        ),
    )


# Each subquery is correlated to Document explicitly, because an uncorrelated one here would
# grant access to everything.


def _member(user_id: UUID, *conditions) -> ColumnElement[bool]:
    return (
        select(Membership.user_id)
        .where(
            Membership.workspace_id == Document.workspace_id,
            Membership.user_id == user_id,
            *conditions,
        )
        .correlate(Document)
        .exists()
    )


def _upload_rule(user_id: UUID) -> ColumnElement[bool]:
    granted = select(DocumentGrant.document_id).where(DocumentGrant.user_id == user_id)
    return or_(
        _member(user_id, Membership.role.in_([Role.OWNER, Role.ADMIN])),
        Document.visibility == Visibility.WORKSPACE,
        Document.uploaded_by == user_id,
        Document.id.in_(granted),
    )


def _source_current() -> ColumnElement[bool]:
    stale = timedelta(hours=get_settings().connector_max_staleness_hours)
    return (
        select(Connection.id)
        .where(
            Connection.id == Document.connection_id,
            Connection.status == ConnectionStatus.ACTIVE,
            Connection.confirmed_at > func.now() - stale,
        )
        .correlate(Document)
        .exists()
    )


def _source_gives(user_id: UUID) -> ColumnElement[bool]:
    address = or_(
        DocumentPrincipal.principal == func.concat("email:", User.email),
        DocumentPrincipal.principal == func.concat("domain:", func.split_part(User.email, "@", 2)),
        DocumentPrincipal.principal == "anyone",
    )
    return (
        select(DocumentPrincipal.document_id)
        .join(User, User.id == user_id)
        .where(
            DocumentPrincipal.document_id == Document.id,
            or_(DocumentPrincipal.expires_at.is_(None), DocumentPrincipal.expires_at > func.now()),
            or_(
                DocumentPrincipal.principal == f"user:{user_id}",
                # An address means nothing until its owner has proved it is theirs.
                and_(User.email_verified_at.is_not(None), address),
            ),
        )
        .correlate(Document)
        .exists()
    )
