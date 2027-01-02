from fastapi import APIRouter, status
from sqlalchemy import select

from app.accounts import create_workspace
from app.db import Db
from app.deps import CurrentMembership, VerifiedUser
from app.models import Membership, Workspace
from app.schemas import WorkspaceIn, WorkspaceOut

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


def _out(workspace: Workspace, role: str) -> WorkspaceOut:
    return WorkspaceOut(
        id=workspace.id, name=workspace.name, role=role, created_at=workspace.created_at
    )


@router.get("")
def list_workspaces(user: VerifiedUser, db: Db) -> list[WorkspaceOut]:
    rows = db.execute(
        select(Workspace, Membership.role)
        .join(Membership, Membership.workspace_id == Workspace.id)
        .where(Membership.user_id == user.id)
        .order_by(Workspace.created_at, Workspace.id)
    )
    return [_out(workspace, role) for workspace, role in rows]


@router.post("", status_code=status.HTTP_201_CREATED)
def add_workspace(body: WorkspaceIn, user: VerifiedUser, db: Db) -> WorkspaceOut:
    workspace = create_workspace(db, user, body.name)
    db.commit()
    return _out(workspace, "owner")


@router.get("/{workspace_id}")
def get_workspace(membership: CurrentMembership, db: Db) -> WorkspaceOut:
    return _out(db.get_one(Workspace, membership.workspace_id), membership.role)
