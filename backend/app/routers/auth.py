import logging
from datetime import timedelta
from hmac import compare_digest
from typing import Annotated

from fastapi import APIRouter, Cookie, HTTPException, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import demo, google, sessions
from app.accounts import create_user
from app.config import get_settings
from app.db import Db
from app.deps import CurrentUser
from app.models import OAuthAccount, User
from app.schemas import AuthOut, LoginIn, ProvidersOut, RegisterIn, UserOut
from app.security import (
    create_access_token,
    hash_password,
    new_secret,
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


def _auth_out(user: User) -> AuthOut:
    return AuthOut(
        access_token=create_access_token(user.id),
        expires_in=get_settings().access_token_minutes * 60,
        user=UserOut.model_validate(user),
        demo=get_settings().demo_mode,
    )


def _sign_in(db: Db, response: Response, user: User) -> AuthOut:
    session, cookie = sessions.start(db, user.id)
    db.commit()
    sessions.set_cookie(response, session, cookie)
    return _auth_out(user)


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register(body: RegisterIn, response: Response, db: Db) -> AuthOut:
    try:
        user = create_user(
            db, email=body.email, name=body.name, password_hash=hash_password(body.password)
        )
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "An account with this email already exists"
        ) from None
    return _sign_in(db, response, user)


@router.post("/login")
def login(body: LoginIn, response: Response, db: Db) -> AuthOut:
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
        return _auth_out(visitor)
    try:
        session, value = sessions.rotate(db, cookie)
    except sessions.RefreshConflict:
        raise HTTPException(status.HTTP_409_CONFLICT, "Session was just refreshed, retry") from None
    except sessions.InvalidSession:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session expired") from None
    sessions.set_cookie(response, session, value)
    return _auth_out(db.get_one(User, session.user_id))


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(response: Response, db: Db, cookie: SessionCookie = None) -> None:
    sessions.revoke(db, cookie)
    sessions.clear_cookie(response)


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
        # An existing password account is never linked by email alone. Its email is unverified,
        # so whoever registered it could otherwise keep access to the Google user's account.
        try:
            user = create_user(db, email=profile.email, name=profile.name, password_hash=None)
            db.add(OAuthAccount(provider="google", subject=profile.subject, user_id=user.id))
            db.flush()
        except IntegrityError:
            db.rollback()
            return finish("/login?error=account_exists")

    response = finish("/")
    _sign_in(db, response, user)
    return response
