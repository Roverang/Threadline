"""Which documents a user may read. Every query that returns document content uses this.

A member may read a document that is shared with the workspace, that they uploaded, or that
was shared with them by name. Owners and admins may read every document in their workspace:
they can change who has access, so hiding a document from them could not be enforced.

The rule is a condition inside the query, so that hidden documents never affect results,
counts or ranking, and it is evaluated against membership as it is when the query runs.
"""

from uuid import UUID

from sqlalchemy import ColumnElement, or_, select

from app.models import Document, DocumentGrant, Membership, Role, Visibility


def readable(user_id: UUID) -> ColumnElement[bool]:
    """A condition on Document for a query's WHERE clause."""
    granted = select(DocumentGrant.document_id).where(DocumentGrant.user_id == user_id)
    return (
        select(Membership.user_id)
        .where(
            Membership.workspace_id == Document.workspace_id,
            Membership.user_id == user_id,
            or_(
                Membership.role.in_([Role.OWNER, Role.ADMIN]),
                Document.visibility == Visibility.WORKSPACE,
                Document.uploaded_by == user_id,
                Document.id.in_(granted),
            ),
        )
        # Explicit, because an uncorrelated subquery here would grant access to everything.
        .correlate(Document)
        .exists()
    )
