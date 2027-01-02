from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException, status
from sqlalchemy import delete, select

from app import limits, mail, members
from app.db import Db
from app.deps import CurrentMembership, CurrentUser, Network, enforce
from app.models import Invitation, Membership, Role, User, Workspace
from app.schemas import (
    InvitationIn,
    InvitationOut,
    InvitationPreview,
    MemberOut,
    RoleIn,
    TokenIn,
    WorkspaceOut,
)
from app.security import hash_secret, new_secret
from app.worker import enqueue_sync

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["members"])
# The people using these are not members of the workspace yet.
invitations = APIRouter(prefix="/invitations", tags=["invitations"])

_FORBIDDEN = HTTPException(status.HTTP_403_FORBIDDEN, "Your role does not allow this.")
_NO_INVITATION = HTTPException(
    status.HTTP_404_NOT_FOUND, "This invitation has expired, was withdrawn or was already used."
)


def _locked(db: Db, membership: Membership) -> Membership:
    """The caller's membership, re-read once no one else can change the workspace's."""
    members.lock(db, membership.workspace_id)
    current = members.find(db, membership.workspace_id, membership.user_id)
    if current is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workspace not found")
    return current


def _manager(membership: Membership) -> Membership:
    if membership.role == Role.MEMBER:
        raise _FORBIDDEN
    return membership


def _member_out(user: User, role: str) -> MemberOut:
    return MemberOut(user_id=user.id, name=user.name, email=user.email, role=role)


@router.get("/members")
def list_members(membership: CurrentMembership, db: Db) -> list[MemberOut]:
    rows = db.execute(
        select(User, Membership.role)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.workspace_id == membership.workspace_id)
        .order_by(User.name, User.id)
    )
    return [_member_out(user, role) for user, role in rows]


def _change(db: Db, membership: Membership, user_id: UUID, change) -> tuple[Membership, list]:
    actor = _locked(db, membership)
    target = members.find(db, actor.workspace_id, user_id)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Member not found")
    try:
        purge = change(db, actor, target) or []
    except members.Forbidden:
        raise _FORBIDDEN from None
    except members.LastOwner:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "A workspace needs an owner. Make someone else an owner first.",
        ) from None
    db.commit()
    return target, purge


@router.patch("/members/{user_id}")
def change_member(user_id: UUID, body: RoleIn, membership: CurrentMembership, db: Db) -> MemberOut:
    def change(db, actor, target):
        members.change_role(db, actor, target, body.role)

    target, _ = _change(db, membership, user_id, change)
    return _member_out(db.get_one(User, user_id), target.role)


@router.delete("/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(user_id: UUID, membership: CurrentMembership, db: Db) -> None:
    """Removes a member, or with one's own id leaves the workspace."""
    _, purge = _change(db, membership, user_id, members.remove)
    for connection_id in purge:
        enqueue_sync(connection_id)  # if this fails, the schedule picks it up


@router.get("/invitations")
def list_invitations(membership: CurrentMembership, db: Db) -> list[InvitationOut]:
    _manager(membership)
    pending = db.scalars(
        select(Invitation)
        .where(
            Invitation.workspace_id == membership.workspace_id,
            Invitation.expires_at > datetime.now(UTC),
        )
        .order_by(Invitation.email)
    )
    return [InvitationOut.model_validate(invitation) for invitation in pending]


@router.post("/invitations", status_code=status.HTTP_201_CREATED)
def invite(
    body: InvitationIn, membership: CurrentMembership, db: Db, later: BackgroundTasks
) -> InvitationOut:
    """The link goes only to the invited address. Returning it here would let the sender
    confirm, and so claim, an address that is not theirs."""
    actor = _manager(membership)
    enforce(limits.for_invitations, str(actor.user_id))
    actor = _locked(db, actor)
    if not members.can_assign(actor.role, body.role):
        raise _FORBIDDEN
    joined = db.scalar(
        select(Membership.user_id)
        .join(User, User.id == Membership.user_id)
        .where(Membership.workspace_id == actor.workspace_id, User.email == body.email)
    )
    if joined is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "They are already a member.")

    # Inviting again replaces the earlier invitation and its link.
    db.execute(
        delete(Invitation).where(
            Invitation.workspace_id == actor.workspace_id, Invitation.email == body.email
        )
    )
    secret = new_secret()
    invitation = Invitation(
        workspace_id=actor.workspace_id,
        email=body.email,
        role=body.role,
        token_hash=hash_secret(secret),
        invited_by=actor.user_id,
        expires_at=datetime.now(UTC) + members.INVITATION_LIFETIME,
    )
    db.add(invitation)
    workspace = db.get_one(Workspace, actor.workspace_id)
    inviter = db.get_one(User, actor.user_id)
    db.commit()
    later.add_task(mail.send_invitation, body.email, inviter.name, workspace.name, secret)
    return InvitationOut.model_validate(invitation)


@router.delete("/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT)
def withdraw_invitation(invitation_id: UUID, membership: CurrentMembership, db: Db) -> None:
    actor = _locked(db, _manager(membership))
    invitation = db.scalar(
        select(Invitation).where(
            Invitation.id == invitation_id, Invitation.workspace_id == actor.workspace_id
        )
    )
    if invitation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation not found")
    if not members.can_assign(actor.role, invitation.role):
        raise _FORBIDDEN
    db.delete(invitation)
    db.commit()


def _pending(db: Db, secret: str) -> Invitation:
    invitation = db.scalar(
        select(Invitation)
        .where(
            Invitation.token_hash == hash_secret(secret),
            Invitation.expires_at > datetime.now(UTC),
        )
        .execution_options(populate_existing=True)
    )
    if invitation is None:
        raise _NO_INVITATION
    return invitation


# POST, because the token must not appear in URLs, which end up in logs.
@invitations.post("/preview")
def preview_invitation(body: TokenIn, db: Db, network: Network) -> InvitationPreview:
    enforce(limits.for_invitation_preview, network)
    invitation = _pending(db, body.token)
    return InvitationPreview(
        workspace_name=db.get_one(Workspace, invitation.workspace_id).name,
        email=invitation.email,
        role=invitation.role,
    )


@invitations.post("/accept")
def accept_invitation(body: TokenIn, user: CurrentUser, db: Db) -> WorkspaceOut:
    """Open to unverified accounts: holding the link proves the address it was sent to."""
    workspace_id = _pending(db, body.token).workspace_id
    members.lock(db, workspace_id)
    invitation = _pending(db, body.token)  # it may have been withdrawn or used meanwhile
    if invitation.email != user.email:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "This invitation was sent to another address. Sign in with that one.",
        )
    # It lapses if whoever sent it has since lost the right to.
    inviter = members.find(db, workspace_id, invitation.invited_by)
    if inviter is None or not members.can_assign(inviter.role, invitation.role):
        raise _NO_INVITATION

    membership = members.find(db, workspace_id, user.id)
    if membership is None:
        membership = Membership(workspace_id=workspace_id, user_id=user.id, role=invitation.role)
        db.add(membership)
    user.email_verified_at = user.email_verified_at or datetime.now(UTC)
    db.delete(invitation)
    workspace = db.get_one(Workspace, workspace_id)
    db.commit()
    return WorkspaceOut(
        id=workspace.id,
        name=workspace.name,
        role=membership.role,
        created_at=workspace.created_at,
    )
