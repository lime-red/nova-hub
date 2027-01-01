"""
Security utilities for Nova Hub

Provides authentication and authorization for both Service API (OAuth2)
and Management API (session-based JWT).
"""

import hashlib
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from sqlalchemy.orm import Session

from backend.core.clock import utcnow
from backend.core.config import get_config
from backend.core.database import get_db


# OAuth2 scheme for Service API
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/service/api/v1/auth/token")


def get_jwt_settings():
    """Get JWT settings from config"""
    config = get_config()
    return {
        "secret_key": config.security.jwt_secret,
        "algorithm": "HS256",
        "access_token_expire_minutes": config.security.jwt_expiry_hours * 60,
    }


_INSECURE_JWT_SECRETS = {
    "change-me-in-production",
    "secret",
    "changeme",
    "password",
    "",
}
_JWT_SECRET_MIN_LENGTH = 32


def validate_jwt_secret(secret: str) -> None:
    """
    Validate JWT secret strength.  Call at startup; raises ValueError if weak.
    """
    if secret.lower() in _INSECURE_JWT_SECRETS:
        raise ValueError(
            "JWT secret is set to an insecure default value. "
            "Generate a strong secret with: python generate_jwt_secret.py"
        )
    if len(secret) < _JWT_SECRET_MIN_LENGTH:
        raise ValueError(
            f"JWT secret must be at least {_JWT_SECRET_MIN_LENGTH} characters. "
            f"Current length: {len(secret)}. "
            "Generate a strong secret with: python generate_jwt_secret.py"
        )


# Fewer distinct characters than this is a pattern, not a password:
# "aaaaaaaaaaaa", "abababababab", "121212121212".
MIN_DISTINCT_CHARACTERS = 5


def validate_password(password: str, username: Optional[str] = None) -> None:
    """
    Enforce password policy.  Raises ValueError with a descriptive message if policy fails.

    Length, not composition, as NIST SP 800-63B has it (#248): at least
    [security] min_password_length characters, and no demand for capitals,
    digits or symbols, which turned away passphrases. What is refused besides
    is cheap to guess whatever its length: the username itself, and a run of a
    few characters repeated. bcrypt sets the upper bound.
    """
    config = get_config()
    min_len = config.security.min_password_length
    if len(password) < min_len:
        raise ValueError(f"Password must be at least {min_len} characters long. "
                         f"A few words make a good one.")
    # bcrypt reads at most 72 bytes and stops at a NUL; newer versions refuse both.
    if len(password.encode("utf-8")) > 72:
        raise ValueError("Password must be at most 72 bytes.")
    if "\x00" in password:
        raise ValueError("Password must not contain a NUL character.")
    # A short name ("al") turns up inside ordinary words; from four letters on
    # it is the first thing a guesser tries.
    name = (username or "").strip().casefold()
    if len(name) >= 4 and name in password.casefold():
        raise ValueError("Password must not contain the username.")
    if len(set(password.casefold())) < MIN_DISTINCT_CHARACTERS:
        raise ValueError("Password is too repetitive: use more different characters.")


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    """
    Create a JWT access token

    Args:
        data: Claims to include in the token
        expires_delta: Optional custom expiration time

    Returns:
        Encoded JWT token string
    """
    settings = get_jwt_settings()
    to_encode = data.copy()

    if expires_delta:
        expire = utcnow() + expires_delta
    else:
        expire = utcnow() + timedelta(minutes=settings["access_token_expire_minutes"])

    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, settings["secret_key"], algorithm=settings["algorithm"])
    return encoded_jwt


def verify_token(token: str, *, allow_expired: bool = False) -> Optional[dict]:
    """
    Verify and decode a JWT token

    Args:
        token: JWT token string
        allow_expired: accept a token past its exp (its signature is still
            checked). Only for logout, to revoke a session whose cookie ran
            out in transit while a renewal of it was on its way (#412 F5).

    Returns:
        Decoded token payload or None if invalid
    """
    settings = get_jwt_settings()
    try:
        payload = jwt.decode(token, settings["secret_key"], algorithms=[settings["algorithm"]],
                             options={"verify_exp": not allow_expired})
        return payload
    except JWTError:
        return None


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its hash using bcrypt.

    False, never an exception, for input bcrypt refuses (newer versions raise
    on more than 72 bytes) or a stored value that isn't a bcrypt hash: either
    way it is a failed sign-in, and must be counted as one.
    """
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), hashed_password.encode("utf-8"))
    except (ValueError, TypeError):
        return False


# Checked against when there is no account to check, so a miss takes as long
# as a wrong password and doesn't say which names exist.
_DUMMY_HASH = bcrypt.hashpw(b"nova-hub timing pad", bcrypt.gensalt()).decode("utf-8")


def burn_password_check(plain_password: str) -> None:
    """Spend a bcrypt check's time on nothing."""
    verify_password(plain_password, _DUMMY_HASH)


def hash_password(password: str) -> str:
    """Hash a password using bcrypt"""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


# Alias for consistency with naming conventions
get_password_hash = hash_password


# --- Service API Authentication (OAuth2) ---

async def get_current_client(
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db)
):
    """
    Get the current authenticated client from OAuth2 token

    For use in Service API endpoints.

    Raises:
        HTTPException: If token is invalid or client not found
    """
    from backend.models.database import Client

    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    payload = verify_token(token)
    if payload is None:
        raise credentials_exception

    # Enforce token type to prevent management tokens from being used here
    if payload.get("type") != "service":
        raise credentials_exception

    client_id: str = payload.get("sub")
    if client_id is None:
        raise credentials_exception

    client = db.query(Client).filter(Client.client_id == client_id).first()
    if client is None:
        raise credentials_exception

    from backend.services.client_secrets import token_revoked

    if token_revoked(client, payload.get("iat")):
        raise credentials_exception

    if not client.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Client is inactive"
        )

    return client


def verify_client_credentials(client_id: str, client_secret: str, db: Session):
    """
    Verify OAuth2 client credentials

    Args:
        client_id: Client identifier
        client_secret: Client secret (plaintext)
        db: Database session

    Returns:
        Client instance if valid, None otherwise
    """
    from backend.models.database import Client

    client = db.query(Client).filter(Client.client_id == client_id).first()

    if not client or not client.is_active:
        burn_password_check(client_secret)
        return None

    from backend.services.client_secrets import matches

    if not matches(client, client_secret):
        return None

    return client


# --- Management API Authentication (Session JWT) ---

COOKIE_NAME = "nova_hub_session"


async def get_current_user(request: Request, response: Response,
                           db: Session = Depends(get_db)):
    """
    Get the current authenticated user from session cookie

    For use in Management API endpoints.

    Raises:
        HTTPException: If not authenticated or user not found
    """
    from backend.models.database import SysopUser

    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated"
        )

    payload = verify_token(token)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session"
        )

    # Enforce token type to prevent service tokens from being used here
    if payload.get("type") != "management":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session"
        )

    username: str = payload.get("sub")
    if username is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid session"
        )

    user = db.query(SysopUser).filter(SysopUser.username == username).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found"
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User is inactive"
        )

    why = session_refusal(db, payload, token, user)
    if why is not None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=why)

    renew_session(response, payload, token, user)
    return user


async def get_current_user_optional(request: Request, db: Session = Depends(get_db)):
    """
    Get current user if authenticated, None otherwise

    For endpoints that work both authenticated and unauthenticated.
    """
    from backend.models.database import SysopUser

    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None

    payload = verify_token(token)
    if payload is None:
        return None

    # A service token is signed with the same key: only a session token counts here.
    if payload.get("type") != "management":
        return None

    username: str = payload.get("sub")
    if username is None:
        return None

    user = db.query(SysopUser).filter(SysopUser.username == username).first()
    if user is None or not user.is_active:
        return None
    if session_refusal(db, payload, token, user) is not None:
        return None

    return user


def create_session_response(response, user):
    """Sign `user` (a SysopUser) in: set a new session cookie on `response`."""
    set_session_cookie(response, create_session_token(user))
    return response


def clear_session_response(response):
    """Remove session cookie from response"""
    response.delete_cookie(key=COOKIE_NAME)
    return response


def create_service_token(client_id: str) -> str:
    """
    Create a service token for nova_client OAuth2 authentication.

    Args:
        client_id: Client identifier to encode in the token

    Returns:
        JWT token string with type="service"
    """
    # iat lets a secret rotation end the tokens issued before it.
    return create_access_token(data={"sub": client_id, "type": "service",
                                     "iat": time.time()})


# A session is renewed while it is used (#411), at most this often: each
# renewal is a new cookie, and the console polls every few seconds.
SESSION_RENEW_AFTER = timedelta(minutes=15)


def _now() -> int:
    """Seconds since the epoch: the session clock, which tests move."""
    return int(time.time())


def _session_times(payload: dict) -> tuple:
    """(issued, signed in) of a session token. One from before #411 has no
    iat or auth_time: it was issued jwt_expiry_hours before it expires, and
    its sign-in is taken as then. Raises on claims that aren't numbers."""
    security = get_config().security
    iat = int(payload.get("iat") or int(payload["exp"]) - security.jwt_expiry_hours * 3600)
    return iat, int(payload.get("auth_time") or iat)


def session_id(payload: dict, token: str) -> str:
    """The id a session keeps across renewals: its sid, or for a token from
    before #411, one derived from the token itself (and then carried on)."""
    return str(payload.get("sid") or hashlib.sha256(token.encode()).hexdigest()[:32])


def create_session_token(user, auth_time: Optional[int] = None,
                         sid: Optional[str] = None) -> str:
    """A console session token (type "management") for `user` (a SysopUser).

    It carries when it was issued (iat), when its user signed in (auth_time)
    and the session's id (sid), the last two kept across renewals, and the
    account's session generation (gen). It expires jwt_expiry_hours from now,
    but never later than session_max_days after the sign-in (#411).
    """
    security = get_config().security
    now = _now()
    auth_time = now if auth_time is None else int(auth_time)
    exp = min(now + security.jwt_expiry_hours * 3600,
              auth_time + security.session_max_days * 86400)
    claims = {"sub": user.username, "type": "management", "iat": now,
              "auth_time": auth_time, "exp": exp, "sid": sid or secrets.token_hex(16)}
    if user.session_generation is not None:
        claims["gen"] = user.session_generation
    settings = get_jwt_settings()
    return jwt.encode(claims, settings["secret_key"], algorithm=settings["algorithm"])


def session_refusal(db, payload: dict, token: str, user) -> Optional[str]:
    """Why this session no longer stands for `user`, or None if it does.

    - past session_max_days since the sign-in, whatever its exp says (a cap
      lowered since, or a token from before the cap: #411 F3);
    - issued before the account's sessions were ended: a new password, a
      provider identity replaced or removed, a rename, a disable (F2);
    - logged out, though a renewal still in flight set it again (F1).
    """
    from backend.models.database import RevokedSession
    security = get_config().security
    try:
        _, auth_time = _session_times(payload)
    except (KeyError, TypeError, ValueError):
        return "Invalid session"
    if _now() >= auth_time + security.session_max_days * 86400:
        return "Session ended: sign in again"
    if payload.get("gen") != user.session_generation:
        return "Session ended: sign in again"
    if db.get(RevokedSession, session_id(payload, token)) is not None:
        return "Session ended: sign in again"
    return None


def end_sessions(user) -> None:
    """End every session `user` has: the next request of each is refused."""
    user.session_generation = secrets.token_hex(16)


def revoke_session(db, payload: dict, token: str) -> None:
    """Refuse this session from now on, until it would have run out anyway.
    Drops the records of sessions that have run out. The caller commits."""
    from backend.models.database import RevokedSession
    security = get_config().security
    try:
        _, auth_time = _session_times(payload)
        until = datetime.fromtimestamp(auth_time + security.session_max_days * 86400,
                                       tz=timezone.utc).replace(tzinfo=None)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        until = utcnow() + timedelta(days=security.session_max_days)
    db.query(RevokedSession).filter(RevokedSession.expires_at < utcnow()).delete()
    sid = session_id(payload, token)
    if db.get(RevokedSession, sid) is None:
        db.add(RevokedSession(sid=sid, expires_at=until))


def set_session_cookie(response, token: str) -> None:
    """Set the session cookie to `token`, to last as long as the token does."""
    security = get_config().security
    try:
        exp = int(jwt.get_unverified_claims(token)["exp"])
        max_age = max(0, exp - _now())
    except (JWTError, KeyError, TypeError, ValueError):
        max_age = security.jwt_expiry_hours * 3600
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        secure=security.cookie_secure,
        samesite="lax",
        max_age=max_age,
    )


def renew_session(response, payload: dict, token: str, user) -> None:
    """Give a session that was just used, and still stands (session_refusal),
    a fresh cookie, if it is due one.

    Due: issued more than SESSION_RENEW_AFTER ago, and a new token would
    outlast it (it can't once session_max_days after the sign-in is near).
    The new token keeps the session's sign-in time and id. Never fails the
    request.
    """
    try:
        iat, auth_time = _session_times(payload)
        if _now() - iat < SESSION_RENEW_AFTER.total_seconds():
            return
        new = create_session_token(user, auth_time=auth_time, sid=session_id(payload, token))
        if int(jwt.get_unverified_claims(new)["exp"]) <= int(payload["exp"]):
            return          # at its cap: it runs out when it was going to
        set_session_cookie(response, new)
    except Exception as e:            # a renewal is a courtesy, never a fault
        from loguru import logger
        logger.warning(f"Could not renew the session of {user.username}: {e}")


async def require_admin(current_user=Depends(get_current_user)):
    """
    Dependency that requires the current user to be an admin

    For use in Management API endpoints that need admin privileges.

    Raises:
        HTTPException: If user is not an admin
    """
    if not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required"
        )
    return current_user
