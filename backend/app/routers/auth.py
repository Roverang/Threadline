import logging
from datetime import UTC, datetime, timedelta
from hmac import compare_digest
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Cookie, HTTPException, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app import demo, google, limits, mail, sessions
from app.accounts import RESET, VERIFY, consume_token, create_user, issue_token
from app.config import get_settings
from app.db import Db
from app.deps import CurrentUser, Network, enforce
from app.models import EmailToken, OAuthAccount, User
from app.schemas import (
    AuthOut,
    ForgotPasswordIn,
    LoginIn,
    ProvidersOut,
    RegisterIn,
    ResetPasswordIn,
    TokenIn,
    UserOut,
)
from app.security import (
    create_access_token,
    hash_password,
    new_secret,
    pseudonym,
    read_token,
    sign_token,
    verify_password,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

OAUTH_COOKIE = "threadline_oauth"
OAUTH_AUDIENCE = "threadline-oauth"
OAUTH_LIFETIME = timedelta(minutes=10)

SessionCookie = Annotated[str | None, Cookie(alias=sessions.COOKIE_NAME)]


def _auth_out(user: User, session_id: UUID | None) -> AuthOut:
    return AuthOut(
        access_token=create_access_token(user.id, session_id),
        expires_in=get_settings().access_token_minutes * 60,
        user=UserOut.model_validate(user),
        demo=get_settings().demo_mode,
    )


def _sign_in(db: Db, response: Response, user: User) -> AuthOut:
    session, cookie = sessions.start(db, user.id)
    db.commit()
    sessions.set_cookie(response, session, cookie)
    return _auth_out(user, session.id)


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register(
    body: RegisterIn, response: Response, db: Db, network: Network, later: BackgroundTasks
) -> AuthOut:
    enforce(limits.for_registration, network)
    try:
        user = create_user(
            db, email=body.email, name=body.name, password_hash=hash_password(body.password)
        )
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "An account with this email already exists"
        ) from None
    token = issue_token(db, user.id, VERIFY)
    result = _sign_in(db, response, user)
    later.add_task(mail.send_verification, user.email, token)
    return result


@router.post("/login")
def login(body: LoginIn, response: Response, db: Db, network: Network) -> AuthOut:
    # Before the password is checked, so that guessing is limited and so is the hashing it costs.
    enforce(limits.for_sign_in, pseudonym("account", body.email), network)
    user = db.scalar(select(User).where(User.email == body.email))
    if not verify_password(user.password_hash if user else None, body.password):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Incorrect email or password")
    return _sign_in(db, response, user)


@router.post("/refresh")
def refresh(response: Response, db: Db, cookie: SessionCookie = None) -> AuthOut:
    if get_settings().demo_mode:
        # Every visitor is signed in to the sample account. No session is stored.
        visitor = db.get(User, demo.USER_ID)
        if visitor is None:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "The demonstration is being set up."
            )
        return _auth_out(visitor, None)
    try:
        session, value = sessions.rotate(db, cookie)
    except sessions.RefreshConflict:
        raise HTTPException(status.HTTP_409_CONFLICT, "Session was just refreshed, retry") from None
    except sessions.InvalidSession:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session expired") from None
    sessions.set_cookie(response, session, value)
    return _auth_out(db.get_one(User, session.user_id), session.id)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(response: Response, db: Db, cookie: SessionCookie = None) -> None:
    sessions.revoke(db, cookie)
    sessions.clear_cookie(response)


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
def logout_all(user: CurrentUser, response: Response, db: Db) -> None:
    sessions.revoke_all(db, user.id)
    db.commit()
    sessions.clear_cookie(response)


@router.post("/verify-email")
def verify_email(body: TokenIn, user: CurrentUser, db: Db) -> UserOut:
    """Needs the link and a signed-in session of the same account. Opening a link is then not
    enough to confirm an address that somebody else registered."""
    if not user.email_verified:
        if consume_token(db, body.token, VERIFY, user_id=user.id) is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "This link has expired, was already used, or belongs to another account.",
            )
        user.email_verified_at = datetime.now(UTC)
        db.commit()
    return UserOut.model_validate(user)


@router.post("/verify-email/resend", status_code=status.HTTP_202_ACCEPTED)
def resend_verification(user: CurrentUser, db: Db, later: BackgroundTasks) -> None:
    if user.email_verified:
        return
    enforce(limits.for_verification_email, str(user.id))
    token = issue_token(db, user.id, VERIFY)
    db.commit()
    later.add_task(mail.send_verification, user.email, token)


@router.post("/forgot-password", status_code=status.HTTP_202_ACCEPTED)
def forgot_password(
    body: ForgotPasswordIn, db: Db, network: Network, later: BackgroundTasks
) -> None:
    """Answers the same whether or not the account exists, and sends after answering."""
    enforce(limits.for_reset_request, pseudonym("account", body.email), network)
    user = db.scalar(select(User).where(User.email == body.email))
    if user is not None:
        token = issue_token(db, user.id, RESET)
        db.commit()
        later.add_task(mail.send_password_reset, user.email, token)


@router.post("/reset-password", status_code=status.HTTP_204_NO_CONTENT)
def reset_password(body: ResetPasswordIn, db: Db, network: Network) -> None:
    enforce(limits.for_reset, network)
    user_id = consume_token(db, body.token, RESET)
    if user_id is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "This link has expired or was already used."
        )
    user = db.get_one(User, user_id)
    user.password_hash = hash_password(body.password)
    # Receiving the link proves the address, and whoever else was signed in is signed out.
    user.email_verified_at = user.email_verified_at or datetime.now(UTC)
    sessions.revoke_all(db, user.id)
    db.execute(delete(EmailToken).where(EmailToken.user_id == user.id))
    db.commit()


@router.get("/me")
def me(user: CurrentUser) -> UserOut:
    return UserOut.model_validate(user)


@router.get("/providers")
def providers() -> ProvidersOut:
    return ProvidersOut(google=get_settings().google_enabled)


@router.get("/google/start")
def google_start() -> RedirectResponse:
    settings = get_settings()
    if not settings.google_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Google sign-in is not configured")
    state, verifier = new_secret(), new_secret()
    response = RedirectResponse(google.authorize_url(state, verifier), status.HTTP_302_FOUND)
    response.set_cookie(
        OAUTH_COOKIE,
        sign_token(
            {"state": state, "verifier": verifier},
            audience=OAUTH_AUDIENCE,
            lifetime=OAUTH_LIFETIME,
        ),
        max_age=int(OAUTH_LIFETIME.total_seconds()),
        path=sessions.COOKIE_PATH,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
    )
    return response


@router.get("/google/callback")
def google_callback(
    db: Db,
    code: str | None = None,
    state: str | None = None,
    oauth: Annotated[str | None, Cookie(alias=OAUTH_COOKIE)] = None,
) -> RedirectResponse:
    settings = get_settings()
    if not settings.google_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Google sign-in is not configured")

    def finish(path: str) -> RedirectResponse:
        response = RedirectResponse(settings.public_url + path, status.HTTP_302_FOUND)
        response.delete_cookie(OAUTH_COOKIE, path=sessions.COOKIE_PATH)
        return response

    pending = read_token(oauth, audience=OAUTH_AUDIENCE) if oauth else None
    if not (code and state and pending) or not compare_digest(
        state.encode(), pending["state"].encode()
    ):
        return finish("/login?error=google_failed")

    try:
        profile = google.fetch_profile(code, pending["verifier"])
    except google.GoogleError:
        logger.warning("Google sign-in failed", exc_info=True)
        return finish("/login?error=google_failed")

    account = db.get(OAuthAccount, ("google", profile.subject))
    if account:
        user = db.get_one(User, account.user_id)
    else:
        # An existing password account is never linked by email alone. Its email may be
        # unverified, so whoever registered it could otherwise keep access to this account.
        try:
            user = create_user(
                db, email=profile.email, name=profile.name, password_hash=None, verified=True
            )
            db.add(OAuthAccount(provider="google", subject=profile.subject, user_id=user.id))
            db.flush()
        except IntegrityError:
            db.rollback()
            return finish("/login?error=account_exists")

    response = finish("/")
    _sign_in(db, response, user)
    return response
