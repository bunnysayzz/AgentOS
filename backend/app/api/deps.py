"""FastAPI dependencies for authentication and authorization.

Shared mode is Firebase-only by default: Bearer tokens are Firebase Auth
ID tokens, verified against Google's public certs, and API keys are stored
(hashed) in the database and checked in constant time.

Local mode (``AGENTOS_MODE=local`` / ``LOCAL_MODE=1``) skips Firebase
entirely: every request authenticates as one synthetic local superuser, so
a single-user server works with no Firebase project or network access.

Firebase-less server mode (first-admin, or any install with no Firebase
project configured) uses local auth instead: email/password accounts with
bcrypt hashes, and locally-issued JWTs. A Bearer token is tried as a
local JWT first and as a Firebase token second, so both login paths work
on installs that have both.
"""

import hashlib
import hmac
import logging

from fastapi import Depends, HTTPException, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import settings
from app.core.database import get_db
from app.core.db import AnyDB, AttrDict, now_iso
from app.core.firebase import verify_firebase_token
from app.core.security import decode_token
from app.services import auth_service

# Security schemes
bearer_scheme = HTTPBearer(auto_error=False)
api_key_scheme = APIKeyHeader(name="X-API-Key", auto_error=False)

API_KEYS = "api_keys"

logger = logging.getLogger(__name__)

# Local mode: the single synthetic user. Not a UUID on purpose - it is a
# fixed well-known id, so response schemas carry user ids as plain strings
# (see app/schemas/user.py, app/schemas/workspace.py).
LOCAL_USER_ID = "local-user"
LOCAL_USER_EMAIL = "local@agentos.local"

# Guest mode: the single synthetic guest. Guests are real backend callers
# with a read-only role, not a frontend accident: they can read the public
# demo workspace and the public gallery, and nothing else. They have no
# secrets, no mutations, no workspace membership, and no stored keys.
# ``is_guest`` is the one flag every guest check keys off.
GUEST_USER_ID = "guest"
# Empty, not None: auth_service.normalize_user splits the email to derive a
# username fallback, and None would crash it. Guests have no email account.
GUEST_USER_EMAIL = ""


def get_guest_user() -> dict:
    """Build the synthetic guest user (never persisted, never a member).

    Same dict shape ``auth_service`` returns for real users, so downstream
    code reading ``current_user.id`` / ``["is_superuser"]`` works unchanged;
    ``is_guest`` marks it as the read-only guest role.
    """
    return auth_service.normalize_user(
        AttrDict(
            {
                "id": GUEST_USER_ID,
                "email": GUEST_USER_EMAIL,
                "username": "guest",
                "full_name": "Guest",
                "avatar_url": None,
                "is_active": True,
                "is_superuser": False,
                "is_verified": False,
                "is_guest": True,
                "last_login_at": None,
                "failed_login_attempts": 0,
                "firebase_uid": None,
                "created_at": now_iso(),
                "updated_at": now_iso(),
            }
        )
    )


def is_guest_user(user: dict | None) -> bool:
    """True when ``user`` is the synthetic guest (read-only demo access)."""
    return bool(user and user.get("is_guest"))


def get_local_user(db: AnyDB | None = None) -> dict:
    """Build (and best-effort persist) the synthetic local-mode user.

    Same dict shape ``auth_service`` returns for Firebase users, so all
    downstream code (``current_user.id``, ``["is_superuser"]``, membership
    checks) works unchanged. Persisting the doc means user-id lookups
    (workspace members, audit logs) resolve it like any other user. A
    persistence failure never blocks auth - the in-memory user is returned.
    """
    user = auth_service.normalize_user(
        AttrDict(
            {
                "id": LOCAL_USER_ID,
                "email": LOCAL_USER_EMAIL,
                "username": "local",
                "full_name": "Local User",
                "avatar_url": None,
                "is_active": True,
                "is_superuser": True,
                "is_verified": True,
                "last_login_at": now_iso(),
                "failed_login_attempts": 0,
                "firebase_uid": None,
                "created_at": now_iso(),
                "updated_at": now_iso(),
            }
        )
    )
    if db is not None:
        try:
            if db.get(auth_service.USERS, LOCAL_USER_ID) is None:
                db.set(auth_service.USERS, LOCAL_USER_ID, dict(user))
        except Exception as e:
            # Auth must never fail because the user doc could not be
            # persisted - the in-memory user below is still returned.
            logger.warning(f"Local user persistence skipped: {e}")
    return user


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    api_key: str | None = Depends(api_key_scheme),
    db: AnyDB = Depends(get_db),
) -> dict:
    """Get the currently authenticated user from a Bearer token or API key.

    In local mode this returns the synthetic local user without touching
    Firebase (or requiring any credential header). Otherwise a Bearer
    token is tried as a local JWT first, then as a Firebase ID token.
    """
    if settings.is_local_mode:
        return get_local_user(db)

    if credentials:
        return _get_user_from_token(credentials.credentials, db)

    if api_key:
        return _get_user_from_api_key(api_key, db)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated. Provide a Bearer token or X-API-Key header.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _get_user_from_local_token(token: str, db: AnyDB) -> dict | None:
    """Resolve a locally-issued JWT, or None when it is not one.

    Local JWTs carry ``type: access`` and a ``sub`` user id, signed with
    SECRET_KEY. A Firebase ID token fails this decode (wrong key) and
    falls through to Firebase verification in the caller. Never raises:
    an invalid local token just means "try Firebase next".
    """
    if not settings.local_auth_enabled:
        return None
    try:
        payload = decode_token(token)
    except Exception:
        return None
    if not payload or payload.get("type") != "access":
        return None
    user = auth_service.get_user_by_id(db, str(payload.get("sub") or ""))
    if user is None or not user.get("is_active"):
        return None
    return user


def _get_user_from_token(token: str, db: AnyDB) -> dict:
    """Validate a Bearer token and resolve/create the user.

    Local JWT first (Firebase-less installs), Firebase ID token second.
    A Firebase token alone is not a finished login for a TOTP-enabled
    user: the login page trades the challenge token + code for a local
    JWT, and only that JWT opens the API. Without this check the
    Firebase token would bypass two-factor auth entirely.
    """
    local_user = _get_user_from_local_token(token, db)
    if local_user is not None:
        return local_user
    try:
        claims = verify_firebase_token(token)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        user = auth_service.get_or_create_user_from_firebase(db, claims)
    except auth_service.RegistrationClosedError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(e),
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.get("is_active"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is deactivated",
        )

    from app.services import two_factor

    if two_factor.is_enabled(db, str(user.get("id") or "")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=(
                "Two-factor authentication required. "
                "Complete the second-factor challenge to continue."
            ),
            headers={"WWW-Authenticate": "Bearer"},
        )

    return user


def _extract_api_key_prefix(api_key: str) -> str:
    """Extract the prefix from an API key (format: ag_{prefix}_{random})."""
    parts = api_key.split("_")
    if len(parts) >= 2:
        return f"{parts[0]}_{parts[1]}"
    return api_key


def _get_user_from_api_key(api_key: str, db: AnyDB) -> dict:
    """Authenticate using an API key with prefix-filtered lookup."""
    prefix = _extract_api_key_prefix(api_key)

    key = None
    for row in db.query(API_KEYS, "key_prefix", prefix):
        if row.get("is_active") and not row.get("deleted_at"):
            key = row
            break

    if key is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )

    # Verify the full key against the stored hash (SHA-256, constant-time)
    expected = hashlib.sha256(api_key.encode()).hexdigest()
    if not hmac.compare_digest(expected, key.get("key_hash", "")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )

    # Update last used timestamp
    key["last_used_at"] = now_iso()
    db.set(API_KEYS, key["id"], key)

    user = auth_service.get_user_by_id(db, key["user_id"])
    if user is None or not user.get("is_active"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )

    return user


# ─── Role-based permission checks ──────────────────────


async def require_superuser(current_user: dict = Depends(get_current_user)) -> dict:
    """Require the current user to be a superuser."""
    if not current_user.get("is_superuser"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Superuser privileges required",
        )
    return current_user


async def get_current_active_user(
    current_user: dict = Depends(get_current_user),
) -> dict:
    """Require the current user to be active.

    Passes for the local user (``is_active=True``) with no extra work.
    """
    if not current_user.get("is_active"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inactive user account",
        )
    return current_user


async def get_optional_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AnyDB = Depends(get_db),
) -> dict | None:
    """Get the current user if authenticated, None otherwise.

    In local mode always returns the synthetic local user, even with no
    credentials - there is no anonymous state on a single-user server.
    """
    if settings.is_local_mode:
        return get_local_user(db)
    if credentials is None:
        return None
    try:
        return _get_user_from_token(credentials.credentials, db)
    except HTTPException:
        return None


async def get_current_user_or_guest(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    api_key: str | None = Depends(api_key_scheme),
    db: AnyDB = Depends(get_db),
) -> dict:
    """Get the current user, or the synthetic guest when unauthenticated.

    Never raises for a missing/invalid credential: callers that accept
    guests get the read-only guest role instead of a 401. Local mode still
    returns the synthetic local user - there is no guest state on a
    single-user server. An invalid token is treated as no token (guest),
    never as an error, so a stale stored token cannot lock a visitor out
    of the public demo. When the operator turned guest mode off
    (AGENTOS_GUEST_ENABLED=false / config file / Admin UI), unauthenticated
    requests get a 401 here instead of a guest role.
    """
    if settings.is_local_mode:
        return get_local_user(db)

    def _guest_or_401() -> dict:
        from app.core import deployment

        if not deployment.is_guest_enabled(db):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Guest mode is disabled on this deployment. Sign in to continue.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return get_guest_user()

    if credentials:
        try:
            return _get_user_from_token(credentials.credentials, db)
        except HTTPException as e:
            # A stale/expired token falls back to the guest role so a
            # visitor can still browse the public demo. A real auth
            # decision (registration closed, account deactivated) is
            # re-raised so the visitor sees the reason, not a silent demo.
            if e.detail == "Invalid or expired token":
                return _guest_or_401()
            raise
    if api_key:
        try:
            return _get_user_from_api_key(api_key, db)
        except HTTPException:
            return _guest_or_401()
    return _guest_or_401()
