from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.models import EmailToken, Membership, Role, User, Workspace
from app.security import hash_secret, new_secret

VERIFY, RESET = "verify", "reset"
TOKEN_LIFETIMES = {VERIFY: timedelta(hours=24), RESET: timedelta(hours=1)}


def issue_token(db: Session, user_id: UUID, purpose: str) -> str:
    """A new secret for an emailed link. Earlier links for the same purpose stop working."""
    db.execute(
        delete(EmailToken).where(EmailToken.user_id == user_id, EmailToken.purpose == purpose)
    )
    secret = new_secret()
    expires_at = datetime.now(UTC) + TOKEN_LIFETIMES[purpose]
    db.add(
        EmailToken(
            token_hash=hash_secret(secret),
            user_id=user_id,
            purpose=purpose,
            expires_at=expires_at,
        )
    )
    return secret


def consume_token(
    db: Session, secret: str, purpose: str, *, user_id: UUID | None = None
) -> UUID | None:
    """Use up a link, returning whose it was. One statement, so it cannot be used twice."""
    query = delete(EmailToken).where(
        EmailToken.token_hash == hash_secret(secret),
        EmailToken.purpose == purpose,
        EmailToken.expires_at > datetime.now(UTC),
    )
    if user_id is not None:
        query = query.where(EmailToken.user_id == user_id)
    return db.scalar(query.returning(EmailToken.user_id))


def create_workspace(db: Session, user: User, name: str) -> Workspace:
    workspace = Workspace(name=name)
    db.add(workspace)
    db.flush()
    db.add(Membership(workspace_id=workspace.id, user_id=user.id, role=Role.OWNER))
    return workspace


def create_user(
    db: Session, *, email: str, name: str, password_hash: str | None, verified: bool = False
) -> User:
    """Add a user and their first workspace. Raises IntegrityError if the email is taken."""
    user = User(
        email=email,
        name=name,
        password_hash=password_hash,
        email_verified_at=datetime.now(UTC) if verified else None,
    )
    db.add(user)
    db.flush()
    create_workspace(db, user, f"{name[:88]}'s workspace")
    return user
