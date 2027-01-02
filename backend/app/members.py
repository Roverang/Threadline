"""Who may change a workspace's membership.

    owner   invites admins and members, changes roles, removes anyone
    admin   invites and removes members
    member  nothing

Anyone may leave, and a workspace always keeps an owner. Every change locks the workspace first
and reads roles again, so simultaneous changes cannot both rest on what was true before either.
"""

from datetime import timedelta
from uuid import UUID

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.models import (
    Connection,
    ConnectionStatus,
    Document,
    Invitation,
    Membership,
    Role,
    User,
    Workspace,
)

INVITATION_LIFETIME = timedelta(days=7)


class Forbidden(Exception):
    pass


class LastOwner(Exception):
    pass


def can_assign(actor: str, role: str) -> bool:
    """Whether a member with role `actor` may invite someone as `role`."""
    return actor == Role.OWNER or (actor == Role.ADMIN and role == Role.MEMBER)


def lock(db: Session, workspace_id: UUID) -> None:
    # "No key update", so that rows referring to the workspace can still be added meanwhile.
    query = select(Workspace.id).where(Workspace.id == workspace_id)
    db.execute(query.with_for_update(key_share=True))


def find(db: Session, workspace_id: UUID, user_id: UUID) -> Membership | None:
    """As it is now, not as this request first saw it."""
    return db.get(Membership, (workspace_id, user_id), populate_existing=True)


def _keep_an_owner(db: Session, membership: Membership) -> None:
    if membership.role != Role.OWNER:
        return
    owners = select(func.count()).where(
        Membership.workspace_id == membership.workspace_id, Membership.role == Role.OWNER
    )
    if db.scalar(owners) < 2:
        raise LastOwner


def change_role(db: Session, actor: Membership, target: Membership, role: str) -> None:
    if actor.role != Role.OWNER:
        raise Forbidden
    if role != Role.OWNER:
        _keep_an_owner(db, target)
    target.role = role


def remove(db: Session, actor: Membership, target: Membership) -> list[UUID]:
    """Returns the ids of connections that are now to be purged."""
    leaving = actor.user_id == target.user_id
    if not leaving and not (
        actor.role == Role.OWNER or (actor.role == Role.ADMIN and target.role == Role.MEMBER)
    ):
        raise Forbidden
    _keep_an_owner(db, target)
    # Neither invitations they sent nor one still addressed to them may bring them back.
    email = db.scalar(select(User.email).where(User.id == target.user_id))
    db.execute(
        delete(Invitation).where(
            Invitation.workspace_id == target.workspace_id,
            or_(Invitation.invited_by == target.user_id, Invitation.email == email),
        )
    )
    # Their documents stay, but no longer count as theirs: rejoining restores no access.
    # Grants to them are removed by the database along with the membership.
    db.execute(
        update(Document)
        .where(Document.workspace_id == target.workspace_id, Document.uploaded_by == target.user_id)
        .values(uploaded_by=None, updated_at=Document.updated_at)
    )
    # Nothing their accounts imported stays, and it is hidden from this moment.
    connections = db.scalars(
        update(Connection)
        .where(Connection.workspace_id == target.workspace_id, Connection.user_id == target.user_id)
        .values(status=ConnectionStatus.DISCONNECTED, user_id=None)
        .returning(Connection.id)
    ).all()
    db.delete(target)
    return list(connections)
