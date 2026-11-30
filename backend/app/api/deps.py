"""FastAPI dependencies for authentication and authorization.

Shared mode is Firebase-only: Bearer tokens are Firebase Auth ID tokens,
verified against Google's public certs, and API keys are stored (hashed) in
Firestore and checked in constant time.

Local mode (``AGENTOS_MODE=local`` / ``LOCAL_MODE=1``) skips Firebase
entirely: every request authenticates as one synthetic local superuser, so
a single-user server works with no Firebase project or network access.
"""

import hashlib
import hmac
import logging

from fastapi import Depends, HTTPException, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import settings
from app.core.database import get_db
from app.core.db import AttrDict, FirestoreDB, SQLiteDB, now_iso
from app.core.firebase import verify_firebase_token
from app.services import auth_service

# Security schemes
bearer_scheme = HTTPBearer(auto_error=False)
api_key_scheme = APIKeyHeader(name="X-API-Key", auto_error=False)

API_KEYS = "api_keys"

logger = logging.getLogger(__name__)

# Local mode: the single synthetic user. Not a UUID on purpose — it is a
# fixed well-known id, so response schemas carry user ids as plain strings
# (see app/schemas/user.py, app/schemas/workspace.py).
LOCAL_USER_ID = "local-user"
LOCAL_USER_EMAIL = "local@agentos.local"


def get_local_user(db: FirestoreDB | SQLiteDB | None = None) -> dict:
    """Build (and best-effort persist) the synthetic local-mode user.

    Same dict shape ``auth_service`` returns for Firebase users, so all
    downstream code (``current_user.id``, ``["is_superuser"]``, membership
    checks) works unchanged. Persisting the doc means user-id lookups
    (workspace members, audit logs) resolve it like any other user. A
    persistence failure never blocks auth — the in-memory user is returned.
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
            # persisted — the in-memory user below is still returned.
            logger.warning(f"Local user persistence skipped: {e}")
    return user


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    api_key: str | None = Depends(api_key_scheme),
    db: FirestoreDB | SQLiteDB = Depends(get_db),
) -> dict:
    """Get the currently authenticated user from a Firebase token or API key.

    In local mode this returns the synthetic local user without touching
    Firebase (or requiring any credential header).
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


def _get_user_from_token(token: str, db: FirestoreDB) -> dict:
    """Validate a Firebase Auth ID token and resolve/create the user."""
    try:
        claims = verify_firebase_token(token)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = auth_service.get_or_create_user_from_firebase(db, claims)

    if not user.get("is_active"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is deactivated",
        )

    return user


def _extract_api_key_prefix(api_key: str) -> str:
    """Extract the prefix from an API key (format: ag_{prefix}_{random})."""
    parts = api_key.split("_")
    if len(parts) >= 2:
        return f"{parts[0]}_{parts[1]}"
    return api_key


def _get_user_from_api_key(api_key: str, db: FirestoreDB) -> dict:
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


async def get_current_active_user(current_user: dict = Depends(get_current_user)) -> dict:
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
    db: FirestoreDB | SQLiteDB = Depends(get_db),
) -> dict | None:
    """Get the current user if authenticated, None otherwise.

    In local mode always returns the synthetic local user, even with no
    credentials — there is no anonymous state on a single-user server.
    """
    if settings.is_local_mode:
        return get_local_user(db)
    if credentials is None:
        return None
    try:
        return _get_user_from_token(credentials.credentials, db)
    except HTTPException:
        return None
