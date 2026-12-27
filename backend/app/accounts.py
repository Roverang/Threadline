from sqlalchemy.orm import Session

from app.models import Membership, Role, User, Workspace


def create_workspace(db: Session, user: User, name: str) -> Workspace:
    workspace = Workspace(name=name)
    db.add(workspace)
    db.flush()
    db.add(Membership(workspace_id=workspace.id, user_id=user.id, role=Role.OWNER))
    return workspace


def create_user(db: Session, *, email: str, name: str, password_hash: str | None) -> User:
    """Add a user and their first workspace. Raises IntegrityError if the email is taken."""
    user = User(email=email, name=name, password_hash=password_hash)
    db.add(user)
    db.flush()
    create_workspace(db, user, f"{name[:88]}'s workspace")
    return user
