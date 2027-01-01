"""Management API authentication (session-based JWT)

Two ways in, one session. Sysops sign in through the identity provider
(/sso/start -> provider -> /sso/callback); the local username and password
(/login) is the hub operator's break-glass. Both end by setting the same
session cookie, so nothing past here knows which was used.
"""

import secrets
from datetime import timedelta
from typing import Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.api.management.claim import public_url
from backend.core.clock import utcnow
from backend.core.config import get_config
from backend.core.database import get_db
from backend.core.rate_limiter import _get_client_ip, check_rate_limit, record_failed_attempt
from backend.core.security import (
    COOKIE_NAME,
    burn_password_check,
    create_access_token,
    create_session_response,
    create_session_token,
    end_sessions,
    revoke_session,
    set_session_cookie,
    verify_token,
    get_current_user,
    get_password_hash,
    validate_password,
    verify_password,
    verify_token,
)
from backend.logging_config import get_logger
from backend.models.database import SysopUser
from backend.schemas.common import MessageResponse
from backend.schemas.auth import (
    AuthMethods,
    ChangePasswordRequest,
    LoginRequest,
    LoginResponse,
    OwnedClient,
    UserResponse,
)
from backend.services import relink_links, sysop_accounts
from backend.services.identity_provider import (
    IdentityError,
    IdentityProvider,
    get_identity_provider,
)

logger = get_logger(context="management_auth")

router = APIRouter()


@router.post("/login", response_model=LoginResponse, summary="Login")
async def login(
    http_request: Request,
    request: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
):
    """
    Authenticate user and set session cookie

    **Request Body:**
    - `username`: Sysop username
    - `password`: Sysop password

    **Returns:** User info and sets httpOnly session cookie

    **Example:**
    ```bash
    curl -X POST "https://hub.example.com/management/api/v1/auth/login" \\
      -H "Content-Type: application/json" \\
      -d '{"username": "admin", "password": "admin"}' \\
      -c cookies.txt
    ```
    """
    # Check rate limit before processing credentials
    check_rate_limit(http_request)

    user = db.query(SysopUser).filter(SysopUser.username == request.username).first()

    # An account with no password signs in only through the provider. A
    # disabled account is refused the same way, so it doesn't confirm the password.
    if not user or not user.hashed_password:
        burn_password_check(request.password)
        ok = False
    else:
        ok = verify_password(request.password, user.hashed_password) and user.is_active
    if not ok:
        record_failed_attempt(http_request)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )
    user.last_login = utcnow()
    db.commit()

    set_session_cookie(response, create_session_token(user))

    logger.info(f"User {user.username} logged in")

    return LoginResponse(user=user_response(user))


@router.post("/logout", response_model=MessageResponse, summary="Logout")
async def logout(http_request: Request, response: Response, db: Session = Depends(get_db)):
    """
    End this session and clear its cookie.

    The session is recorded as ended, so a renewal another tab was already
    being sent can't bring it back (#411).

    **Returns:** Success message

    **Example:**
    ```bash
    curl -X POST "https://hub.example.com/management/api/v1/auth/logout" \\
      -b cookies.txt
    ```
    """
    token = http_request.cookies.get(COOKIE_NAME)
    # An expired cookie is still revoked: a renewal of it may be on its way.
    payload = verify_token(token, allow_expired=True) if token else None
    try:
        if payload is not None and payload.get("type") == "management":
            revoke_session(db, payload, token)
            db.commit()
    except SQLAlchemyError:
        # The cookie is cleared all the same; say that the session may live
        # on elsewhere (another tab, a renewal in flight) until it expires.
        db.rollback()
        logger.exception("Could not record the end of a session at logout")
        failed = JSONResponse(status_code=503, content={
            "detail": "Signed out here, but the hub could not record it: the session "
                      "may still work elsewhere until it expires."})
        failed.delete_cookie(key=COOKIE_NAME)
        return failed
    response.delete_cookie(key=COOKIE_NAME)
    return {"message": "Logged out successfully"}


@router.get("/me", response_model=UserResponse, summary="Get Current User")
async def get_me(current_user: SysopUser = Depends(get_current_user)):
    """
    Get current authenticated user info

    **Requires:** Valid session cookie

    **Returns:** Current user details

    **Example:**
    ```bash
    curl -X GET "https://hub.example.com/management/api/v1/auth/me" \\
      -b cookies.txt
    ```
    """
    return user_response(current_user)


@router.post("/change-password", response_model=MessageResponse, summary="Change Password")
async def change_password(
    request: ChangePasswordRequest,
    response: Response,
    current_user: SysopUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Change current user's password

    **Request Body:**
    - `current_password`: Current password
    - `new_password`: New password
    - `confirm_password`: Confirm new password

    **Returns:** Success message

    **Example:**
    ```bash
    curl -X POST "https://hub.example.com/management/api/v1/auth/change-password" \\
      -H "Content-Type: application/json" \\
      -d '{"current_password": "old", "new_password": "new", "confirm_password": "new"}' \\
      -b cookies.txt
    ```
    """
    if not current_user.hashed_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This account has no password: it signs in through the sign-in provider.",
        )

    # Verify current password
    if not verify_password(request.current_password, current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect",
        )

    # Verify new passwords match
    if request.new_password != request.confirm_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New passwords do not match",
        )

    # Enforce password policy
    try:
        validate_password(request.new_password, current_user.username)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    # Update password
    current_user.hashed_password = get_password_hash(request.new_password)
    # Every other session of this account ends; this one starts afresh (#411).
    end_sessions(current_user)
    db.commit()
    set_session_cookie(response, create_session_token(current_user))

    logger.info(f"User {current_user.username} changed password")

    return {"message": "Password changed successfully"}


def user_response(user: SysopUser) -> UserResponse:
    return UserResponse(
        id=user.id,
        username=user.username,
        is_admin=user.is_superuser,
        is_active=bool(user.is_active),
        email=user.email,
        full_name=user.full_name,
        has_password=bool(user.hashed_password),
        sso_linked=bool(user.idp_subject),
        owned_clients=[OwnedClient(id=c.id, bbs_name=c.bbs_name) for c in user.owned_clients],
        created_at=user.created_at.strftime("%Y-%m-%d") if user.created_at else None,
        last_login=user.last_login.strftime("%Y-%m-%d %H:%M") if user.last_login else None,
    )


# --- Sign-in through the identity provider ---

SSO_COOKIE = "nova_hub_sso"
SSO_COOKIE_PATH = "/management/api/v1/auth/sso"
SSO_STATE_TTL = timedelta(minutes=10)


def _callback_url(request: Request) -> str:
    return f"{public_url(request)}/management/api/v1/auth/sso/callback"


def _safe_next(next_path: Optional[str]) -> str:
    """Only a path on this hub: never another site, so the redirect can't be borrowed.

    Browsers drop tabs and newlines from a URL before reading it, so "/\t/evil"
    becomes "//evil": whitespace and control characters are refused outright.
    """
    if (next_path and next_path.startswith("/") and not next_path.startswith("//")
            and "\\" not in next_path
            and not any(ord(c) <= 0x20 or ord(c) == 0x7F for c in next_path)
            and not urlsplit(next_path).netloc):
        return next_path
    return "/dashboard"


def _to_login(error: str) -> RedirectResponse:
    response = RedirectResponse(f"/login?sso_error={error}", status_code=302)
    response.delete_cookie(SSO_COOKIE, path=SSO_COOKIE_PATH)
    return response


@router.get("/methods", response_model=AuthMethods, summary="Sign-in Methods")
async def methods(provider: Optional[IdentityProvider] = Depends(get_identity_provider)):
    """Which sign-in methods the login page should offer. Public."""
    return AuthMethods(password=True, sso=provider is not None)


@router.get("/sso/start", summary="Start Provider Sign-in",
            response_class=RedirectResponse, status_code=status.HTTP_302_FOUND,
            responses={status.HTTP_302_FOUND: {"description": "Redirect to Identity Provider"}})
async def sso_start(
    request: Request,
    next: Optional[str] = Query(None, description="Console path to land on afterwards"),
    relink: Optional[str] = Query(None, description="A re-link link's token: bind this "
                                  "sign-in to the account it was issued for"),
    provider: Optional[IdentityProvider] = Depends(get_identity_provider),
    db: Session = Depends(get_db),
):
    """Send the browser to the identity provider to sign in.

    A random state goes both into the provider URL and, signed, into a short-lived
    cookie; the callback accepts only a state that matches its own browser's
    cookie, so a sign-in cannot be started in one browser and finished in another.
    """
    if provider is None:
        raise HTTPException(status_code=404, detail="Sign-in through a provider is not enabled.")
    claims = {"type": "sso_state", "next": _safe_next(next)}
    if relink:
        check_rate_limit(request)
        link = relink_links.find(db, relink)
        if link is None:
            record_failed_attempt(request)
            return _to_login("relink_invalid")
        if relink_links.state(link) != relink_links.READY:
            return _to_login("relink_used")
        claims["relink"] = relink
    state = secrets.token_urlsafe(24)
    cookie = create_access_token({**claims, "state": state}, expires_delta=SSO_STATE_TTL)
    response = RedirectResponse(provider.authorization_url(_callback_url(request), state),
                                status_code=302)
    response.set_cookie(
        SSO_COOKIE, cookie,
        max_age=int(SSO_STATE_TTL.total_seconds()),
        path=SSO_COOKIE_PATH,
        httponly=True,
        secure=get_config().security.cookie_secure,
        samesite="lax",  # sent on the provider's top-level redirect back
    )
    return response


@router.get("/sso/callback", summary="Finish Provider Sign-in", include_in_schema=False)
async def sso_callback(
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    provider: Optional[IdentityProvider] = Depends(get_identity_provider),
    db: Session = Depends(get_db),
):
    """Where the provider sends the browser back. Ends on a console page either way.

    On failure the browser lands on /login?sso_error=<code>, which the login page
    turns into a message.
    """
    check_rate_limit(request)
    if provider is None:
        return _to_login("disabled")
    if error:
        logger.info(f"Provider sign-in ended with error={error!r}")
        return _to_login("cancelled")

    if SSO_COOKIE not in request.cookies:
        # Usually the browser dropping a Secure cookie on plain http, which
        # breaks every sign-in rather than the odd stale one.
        logger.warning(
            "Provider sign-in came back without its state cookie"
            + (" -- [security] cookie_secure is true but this request is plain http"
               if get_config().security.cookie_secure and request.url.scheme == "http" else "")
        )
    claims = verify_token(request.cookies.get(SSO_COOKIE, ""))
    if (not claims or claims.get("type") != "sso_state" or not state or not code
            or not secrets.compare_digest(claims.get("state", ""), state)):
        record_failed_attempt(request)
        return _to_login("state")

    try:
        identity = await provider.finish(code)
    except IdentityError as e:
        logger.warning(f"Provider sign-in failed: {e}")
        return _to_login("provider")

    try:
        if claims.get("relink"):
            link = relink_links.find(db, claims["relink"])
            if link is None:
                return _to_login("relink_invalid")
            user = sysop_accounts.link(db, identity, link, _get_client_ip(request), request)
        else:
            user = sysop_accounts.sign_in(db, identity, request)
    except sysop_accounts.SignInRefused as e:
        logger.info(f"Sign-in refused for {identity.email} ({identity.subject}): {e.code}")
        return _to_login(e.code)

    logger.info(f"User {user.username} signed in through {provider.name}")
    response = RedirectResponse(_safe_next(claims.get("next")), status_code=302)
    response.delete_cookie(SSO_COOKIE, path=SSO_COOKIE_PATH)
    return create_session_response(response, user)
