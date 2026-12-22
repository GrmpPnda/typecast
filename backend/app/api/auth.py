"""Auth endpoints: login, register, profile."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.engine import get_db
from app.models.user import User
from app.services import accounts, throttle
from app.services.auth import (
    AUTH_MODE,
    MIN_PASSWORD_LENGTH,
    NO_AUTOLOGIN,
    OPEN_REGISTRATION,
    TOKEN_EXPIRY_SECONDS,
    UPLOADS_COOKIE,
    count_users,
    create_access_token,
    create_user,
    get_or_create_local_user,
    get_user_by_email,
    set_password,
    verify_password,
)
from app.services.revisions import DEFAULT_RETENTION

logger = logging.getLogger(__name__)
router = APIRouter()


class LoginRequest(BaseModel):
    email: str
    password: str


class RegisterRequest(BaseModel):
    email: str = Field(min_length=5, max_length=320)
    username: str = Field(min_length=3, max_length=100)
    display_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=MIN_PASSWORD_LENGTH)


class TokenResponse(BaseModel):
    token: str
    user: UserResponse


class UserResponse(BaseModel):
    id: str
    email: str
    username: str
    display_name: str
    avatar_url: str | None
    bio: str | None
    is_admin: bool
    # "password", "microsoft", "google", "external", or None (not signed in yet).
    auth_provider: str | None = None
    # Revisions kept per scene and section: None = default (50), 0 = unlimited.
    revision_retention: int | None = None
    revision_retention_default: int = 50

    class Config:
        from_attributes = True


class UserUpdate(BaseModel):
    display_name: str | None = None
    bio: str | None = None
    avatar_url: str | None = None
    # Sending null restores the default; omitting it leaves the setting alone.
    revision_retention: int | None = None

    @field_validator("revision_retention")
    @classmethod
    def _retention(cls, value: int | None) -> int | None:
        from app.services.revisions import validate_retention
        return validate_retention(value)


class PasswordChangeRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=MIN_PASSWORD_LENGTH)


class SetupRequest(BaseModel):
    email: str = Field(min_length=5, max_length=320)
    username: str = Field(min_length=3, max_length=100)
    display_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=MIN_PASSWORD_LENGTH)


class AuthModeResponse(BaseModel):
    mode: str
    open_registration: bool
    setup_required: bool
    # Proxy mode only: where the authenticating proxy signs people in and out.
    login_url: str | None = None
    logout_url: str | None = None
    # Multi-user mode: the providers this server offers for signing in.
    providers: list[dict] = []


_SSO_ONLY = "Sign-in is handled by single sign-on on this server."


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _check_throttle(account: str, client: str) -> None:
    try:
        throttle.password_checks.check(account, client)
    except throttle.ThrottledError as exc:
        raise HTTPException(
            status_code=429,
            detail=throttle.retry_message(exc.retry_after),
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc


def _refuse_in_proxy_mode() -> None:
    if AUTH_MODE == "proxy":
        raise HTTPException(status_code=400, detail=_SSO_ONLY)


async def _setup_required(db: AsyncSession) -> bool:
    """Whether the deployment has no account yet and needs a first admin.

    Only meaningful in multi-user mode. Local mode creates its single user
    automatically on first use, so there is nothing to set up.
    """
    if AUTH_MODE != "multi":
        return False
    return await count_users(db) == 0


@router.get("/mode", response_model=AuthModeResponse)
async def get_auth_mode(db: AsyncSession = Depends(get_db)):
    effective = "multi" if (NO_AUTOLOGIN and AUTH_MODE == "local") else AUTH_MODE
    setup = await _setup_required(db)
    logger.debug(
        "Auth mode requested: effective=%s (actual=%s, no_autologin=%s, open_reg=%s, setup=%s)",
        effective, AUTH_MODE, NO_AUTOLOGIN, OPEN_REGISTRATION, setup,
    )
    # The frontend uses this on init to pick between the setup page, the login
    # page, and transparent local login.
    response = {
        "mode": effective,
        "open_registration": OPEN_REGISTRATION and AUTH_MODE != "proxy",
        "setup_required": setup,
    }
    if AUTH_MODE == "proxy":
        from app.services import sso

        response["login_url"] = sso.CONFIG.login_url
        response["logout_url"] = sso.CONFIG.logout_url
    elif AUTH_MODE == "multi":
        from app.services import oidc

        response["providers"] = [
            {"id": p.id, "name": p.name, "start_url": f"/api/auth/oidc/{p.id}/start"}
            for p in oidc.PROVIDERS.values()
        ]
    return response


@router.post("/setup", response_model=TokenResponse, status_code=201)
async def first_run_setup(data: SetupRequest, db: AsyncSession = Depends(get_db)):
    """Create the first administrator on a deployment that has no accounts.

    Unauthenticated by necessity, so the only thing standing between this and
    an open admin-signup endpoint is the empty-user-table check. It stops
    working permanently the moment any account exists, including one made by
    the TYPECAST_ADMIN_EMAIL bootstrap.
    """
    if AUTH_MODE != "multi":
        logger.debug("Setup refused: auth mode is %s, not multi", AUTH_MODE)
        raise HTTPException(
            status_code=400,
            detail="First-run setup applies to multi-user mode only.",
        )
    if not await _setup_required(db):
        logger.warning("Setup refused for %s: accounts already exist", data.email)
        raise HTTPException(
            status_code=409,
            detail="Setup has already been completed. Sign in instead.",
        )

    try:
        user = await create_user(
            db,
            email=data.email,
            username=data.username,
            display_name=data.display_name,
            password=data.password,
            is_admin=True,
        )
    except (ValueError, IntegrityError) as exc:
        # Two concurrent setup requests can both pass the count check; the
        # unique constraint on email and username settles which one wins.
        await db.rollback()
        logger.warning("Setup failed for %s: %s", data.email, exc)
        raise HTTPException(
            status_code=409, detail="Setup has already been completed. Sign in instead."
        ) from exc

    logger.warning("First-run setup created administrator %s", user.email)
    return {"token": create_access_token(user.id), "user": _user_response(user)}


@router.post("/login", response_model=TokenResponse)
async def login(data: LoginRequest, request: Request, db: AsyncSession = Depends(get_db)):
    _refuse_in_proxy_mode()
    if AUTH_MODE == "local" and not NO_AUTOLOGIN:
        logger.debug("Local auto-login for %s", data.email)
        user = await get_or_create_local_user(db)
        token = create_access_token(user.id)
        return {"token": token, "user": _user_response(user)}

    client = _client(request)
    logger.debug("Login attempt for %s from %s", data.email, client)
    # Before any lookup or hashing, so a refused attempt learns nothing and costs
    # the server nothing.
    _check_throttle(data.email, client)
    user = await get_user_by_email(db, data.email)
    refusal = accounts.password_refusal(user) if user else None
    if refusal:
        # Counted like a failure, so this cannot be used to probe freely for
        # which accounts use which provider.
        throttle.password_checks.record_failure(data.email, client)
        logger.info("Password sign-in refused for %s: %s", data.email, user.auth_provider)
        raise HTTPException(status_code=403, detail=refusal)
    if not user or not verify_password(data.password, user.hashed_password):
        throttle.password_checks.record_failure(data.email, client)
        logger.warning("Failed login attempt for %s from %s", data.email, client)
        raise HTTPException(status_code=401, detail="Invalid credentials")
    throttle.password_checks.record_success(data.email, client)
    if not user.is_active:
        logger.warning("Login attempt for disabled account: %s", data.email)
        raise HTTPException(status_code=403, detail="Account is disabled")

    logger.info("User logged in: %s", user.email)
    token = create_access_token(user.id)
    return {"token": token, "user": _user_response(user)}


@router.post("/register", response_model=TokenResponse, status_code=201)
async def register(data: RegisterRequest, db: AsyncSession = Depends(get_db)):
    """Self-service signup, off unless TYPECAST_OPEN_REGISTRATION=1.

    Closed by default: on a reachable deployment this endpoint would let anyone
    who finds the URL create an account. Accounts normally come from
    ``/api/users`` instead, which requires an admin.
    """
    _refuse_in_proxy_mode()
    if AUTH_MODE == "local" and not NO_AUTOLOGIN:
        logger.debug("Registration rejected: local mode without no-autologin")
        raise HTTPException(status_code=400, detail="Registration disabled in local mode")
    if not OPEN_REGISTRATION:
        logger.warning("Registration refused for %s: self-service signup is closed", data.email)
        raise HTTPException(
            status_code=403,
            detail="Self-service registration is disabled. Ask an administrator for an account.",
        )

    logger.debug("Registration attempt: email=%s, username=%s", data.email, data.username)
    try:
        user = await create_user(
            db,
            email=data.email,
            username=data.username,
            display_name=data.display_name,
            password=data.password,
        )
    except ValueError as exc:
        logger.info("Registration rejected for %s: %s", data.email, exc)
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    logger.info("New user registered: %s (%s)", user.email, user.username)
    token = create_access_token(user.id)
    return {"token": token, "user": _user_response(user)}


@router.post("/session", status_code=204)
async def open_uploads_session(
    request: Request, response: Response, user: User = Depends(get_current_user)
):
    """Set the cookie that lets the browser load this account's uploads.

    Called by the frontend once it has a session, because <img> and @font-face
    requests cannot carry the bearer token. The cookie is HttpOnly, so script
    cannot read it, and scoped to /uploads, where it is honoured only for reads.
    """
    response.set_cookie(
        UPLOADS_COOKIE,
        create_access_token(user.id),
        max_age=TOKEN_EXPIRY_SECONDS,
        path="/uploads",
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
    )
    logger.debug("Opened uploads session for %s", user.email)


@router.delete("/session", status_code=204)
async def close_uploads_session(response: Response):
    """Sign-out: forget the uploads cookie. Needs no session, so it always works."""
    response.delete_cookie(UPLOADS_COOKIE, path="/uploads")
    logger.debug("Closed uploads session")


@router.get("/me", response_model=UserResponse)
async def get_me(user: User = Depends(get_current_user)):
    return _user_response(user)


@router.put("/me", response_model=UserResponse)
async def update_me(
    data: UserUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if data.display_name is not None:
        user.display_name = data.display_name
    if data.bio is not None:
        user.bio = data.bio
    if data.avatar_url is not None:
        user.avatar_url = data.avatar_url
    if "revision_retention" in data.model_fields_set:
        user.revision_retention = data.revision_retention
        logger.info("Account %s keeps %s revision(s)", user.id, data.revision_retention)
    await db.commit()
    await db.refresh(user)
    return _user_response(user)


@router.put("/me/password", status_code=204)
async def change_my_password(
    data: PasswordChangeRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Change your own password, proving you know the current one.

    Verifying the current password matters because the token lives in
    localStorage: without it, any XSS that leaks a token could also take over
    the account permanently.
    """
    _refuse_in_proxy_mode()
    if accounts.password_refusal(user):
        raise HTTPException(
            status_code=400,
            detail="This account has no password to change: it signs in with "
            f"{accounts.LABELS.get(user.auth_provider or '', 'single sign-on')}.",
        )
    # Shares sign-in's counts: a stolen token must not become a way to guess the
    # password without limit.
    client = _client(request)
    _check_throttle(user.email, client)
    if not verify_password(data.current_password, user.hashed_password):
        throttle.password_checks.record_failure(user.email, client)
        logger.warning("Password change refused for %s: current password wrong", user.email)
        raise HTTPException(status_code=403, detail="Current password is incorrect")
    throttle.password_checks.record_success(user.email, client)
    try:
        await set_password(db, user, data.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _user_response(user: User) -> dict:
    return {
        "id": str(user.id),
        "email": user.email,
        "username": user.username,
        "display_name": user.display_name,
        "auth_provider": user.auth_provider,
        "avatar_url": user.avatar_url,
        "bio": user.bio,
        "is_admin": user.is_admin,
        "revision_retention": user.revision_retention,
        "revision_retention_default": DEFAULT_RETENTION,
    }
