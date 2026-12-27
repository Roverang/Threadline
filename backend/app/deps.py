from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.db import Db
from app.models import Membership, User
from app.security import read_access_token

_bearer = HTTPBearer(auto_error=False)


def current_user(
    db: Db, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
) -> User:
    user_id = read_access_token(credentials.credentials) if credentials else None
    user = db.get(User, user_id) if user_id else None
    if user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


CurrentUser = Annotated[User, Depends(current_user)]


def current_membership(workspace_id: UUID, user: CurrentUser, db: Db) -> Membership:
    """Gate for every /workspaces/{workspace_id} route.

    Responds 404 rather than 403 so outsiders cannot learn which workspace ids exist.
    """
    membership = db.get(Membership, (workspace_id, user.id))
    if membership is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workspace not found")
    return membership


CurrentMembership = Annotated[Membership, Depends(current_membership)]
