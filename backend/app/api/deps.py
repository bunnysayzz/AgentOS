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

import logging
from contextvars import ContextVar

from fastapi import Depends, HTTPException, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import settings
from app.core.database import get_db
from app.core.db import AnyDB, AttrDict, now_iso
from app.core.firebase import verify_firebase_token
from app.core.rows import UserRow
from app.core.security import decode_token
from app.services import api_key_service, auth_service

# Security schemes
bearer_scheme = HTTPBearer(auto_error=False)
api_key_scheme = APIKeyHeader(name="X-API-Key", auto_error=False)

logger = logging.getLogger(__name__)

# The verified API key record for this request, or None when auth did
# not come via an ``agos_`` key (JWT, Firebase, local mode, guest).
# Set by ``_get_user_from_api_key``; the workspace access layer reads
# it to enforce key scopes. Scopes cap the KEY, never the user: a
# JWT/Firebase caller has no record here and is never scope-checked.
current_api_key: ContextVar[dict | None] = ContextVar(
    "agentos_api_key", default=None
)


def check_api_key_scope(*scopes: str) -> None:
    """Enforce API key scopes for one operation.

    No-op unless this request authed via an ``agos_`` key: JWT, Firebase,
    and local-mode callers are not scope-checked, and neither are guests
    (they hold no key). A key that lacks any required scope gets a 403.
    A key owned by a superuser is capped exactly the same way.
    """
    record = current_api_key.get()
    if record is None:
        return
    try:
        api_key_service.require_key_scopes(record, *scopes)
    except api_key_service.ApiKeyInsufficientScopeError as e:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=e.message
        )


def require_session_only() -> None:
    """Deny API-key callers outright, whatever their scopes.

    Account-security and credential-probe operations (2FA changes,
    profile updates, invite accept/decline, workspace creation,
    provider probes) are session-only: a leaked key, even an admin
    one, must not be able to weaken the account that owns it.
    """
    if current_api_key.get() is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API keys cannot do this. Sign in instead.",
        )


def session_only_dependency():
    """Dependency form of require_session_only."""
    async def _check() -> None:
        require_session_only()
    return _check


async def enforce_deletion_due(db: AnyDB, user) -> None:
    """Shared deletion-due gate for every auth path (REST, GraphQL,
    optional-user and guest-or-user). A scheduled deletion whose
    grace period passed executes on the next request from that
    account, whichever surface it arrives on."""
    if not user or user.get("is_guest"):
        return
    from app.services import account_security_service

    if account_security_service.deletion_due(db, str(user.get("id") or "")):
        await account_security_service.execute_deletion_if_due(db, user)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This account has been deleted.",
            headers={"WWW-Authenticate": "Bearer"},
        )


def require_api_key_scope(*scopes: str):
    """Dependency factory: the operation needs these key scopes.

    Use on endpoints that take no workspace id (key creation, unscoped
    chat, admin actions): workspace-scoped endpoints get their scope
    from the workspace access dependency instead. JWT callers pass
    through untouched; only ``agos_`` keys are capped.
    """

    async def _check_scope() -> None:
        check_api_key_scope(*scopes)

    return _check_scope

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


def get_guest_user() -> UserRow:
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


def is_guest_user(user: UserRow | None) -> bool:
    """True when ``user`` is the synthetic guest (read-only demo access)."""
    return bool(user and user.get("is_guest"))


def get_local_user(db: AnyDB | None = None) -> UserRow:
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
    db: AnyDB = Depends(get_db),
) -> UserRow:
    """Get the signed-in user for an internal REST request.

    REST is the frontend's own same-origin transport, not an external
    API: only a session Bearer token (local JWT or Firebase ID token)
    authenticates here. API keys are external credentials and work on
    GraphQL and MCP only, never on REST. In local mode this returns
    the synthetic local user without requiring any credential header.
    """
    current_api_key.set(None)
    if settings.is_local_mode:
        return get_local_user(db)

    if credentials:
        if credentials.credentials.startswith("agos_"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "API keys do not work on the internal REST API. "
                    "Use GraphQL (/graphql) or MCP (/mcp) with your API key."
                ),
            )
        user = _get_user_from_token(credentials.credentials, db)
        await enforce_deletion_due(db, user)
        return user

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated. Sign in to continue.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _get_user_from_local_token(token: str, db: AnyDB) -> UserRow | None:
    """Resolve a locally-issued JWT, or None when it is not one.

    Local JWTs carry ``type: access`` and a ``sub`` user id, signed with
    SECRET_KEY. A Firebase ID token fails this decode (wrong key) and
    falls through to Firebase verification in the caller. Never raises:
    an invalid local token just means "try Firebase next".

    Tokens issued since sessions landed also carry a ``sid`` claim.
    The session row behind it must still be live: a revoked session
    (logout), or one past session_timeout_hours, does not authenticate
    even though the JWT itself has not expired yet. Tokens without a
    ``sid`` predate sessions and keep the old behaviour.
    """
    if not settings.local_auth_enabled:
        return None
    try:
        payload = decode_token(token)
    except Exception:
        return None
    if not payload or payload.get("type") != "access":
        return None
    session_id = payload.get("sid")
    if session_id:
        from app.services import session_service

        if not session_service.session_is_usable(db, str(session_id)):
            return None
    user = auth_service.get_user_by_id(db, str(payload.get("sub") or ""))
    if user is None or not user.get("is_active"):
        return None
    return user


def _get_user_from_token(token: str, db: AnyDB) -> UserRow:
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
        # 403, not 401: the token is valid, this is an operator
        # decision. A 401 made the frontend treat it as an expired
        # session, clear auth and drop the user to the guest demo
        # seconds after sign-in.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(e),
        )
    except auth_service.AuthError as e:
        # Unverified email, or the provider subject is bound to a
        # different account. Same reasoning: valid token, refused
        # claim, so 403 with the plain reason, never a 500.
        raise HTTPException(
            status_code=e.status_code,
            detail=e.message,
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


def _get_user_from_api_key(api_key: str, db: AnyDB) -> UserRow:
    """Authenticate using an API key.

    One verifier for both entry points: ``api_key_service.verify_api_key``
    is the same check the MCP Bearer middleware uses, so an expired,
    revoked, or deleted key is rejected identically over ``X-API-Key``
    and over MCP. The key row carries the owner; this function only
    resolves that owner to a user.
    """
    key = api_key_service.verify_api_key(db, api_key)
    if key is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )

    # Stash the verified record for this request so the operation layer
    # can enforce the key's scopes. Reset by the request task ending;
    # a later auth path in the same request overwrites it with its own.
    current_api_key.set(key)

    user = auth_service.get_user_by_id(db, key["user_id"])
    if user is None or not user.get("is_active"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )

    return user


# ─── Role-based permission checks ──────────────────────


async def require_superuser(current_user: UserRow = Depends(get_current_user)) -> UserRow:
    """Require the current user to be a superuser.

    A superuser-owned API key still needs the ``admin`` scope: scopes
    cap the key, never the user, so a read-only key cannot do admin
    things just because its owner is a superuser.
    """
    if not current_user.get("is_superuser"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Superuser privileges required",
        )
    check_api_key_scope("admin")
    return current_user


async def get_current_active_user(
    current_user: UserRow = Depends(get_current_user),
) -> UserRow:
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
) -> UserRow | None:
    """Get the current user if authenticated, None otherwise.

    In local mode always returns the synthetic local user, even with no
    credentials - there is no anonymous state on a single-user server.
    """
    if settings.is_local_mode:
        return get_local_user(db)
    if credentials is None:
        return None
    try:
        user = _get_user_from_token(credentials.credentials, db)
    except HTTPException:
        return None
    await enforce_deletion_due(db, user)
    return user


async def get_current_user_or_guest(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AnyDB = Depends(get_db),
) -> UserRow:
    """Internal REST form: session token or guest, never an API key."""
    return await _resolve_user_or_guest(credentials, None, db)


async def get_external_user_or_guest(
    credentials: HTTPAuthorizationCredentials | None,
    api_key: str | None,
    db: AnyDB,
) -> UserRow:
    """External form for GraphQL: session token, API key, or guest.

    This is the only user-or-guest resolver that accepts an ``agos_``
    key, from the X-API-Key header. REST routes must use
    ``get_current_user_or_guest`` instead.
    """
    return await _resolve_user_or_guest(credentials, api_key, db)


async def _resolve_user_or_guest(
    credentials: HTTPAuthorizationCredentials | None,
    api_key: str | None,
    db: AnyDB,
) -> UserRow:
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
    current_api_key.set(None)
    if credentials and credentials.credentials.startswith("agos_"):
        # Only the external (GraphQL) resolver converts a Bearer key;
        # reaching here means REST, where keys never authenticate.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "API keys do not work on the internal REST API. "
                "Use GraphQL (/graphql) or MCP (/mcp) with your API key."
            ),
        )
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
            user = _get_user_from_token(credentials.credentials, db)
            await enforce_deletion_due(db, user)
            return user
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
            user = _get_user_from_api_key(api_key, db)
            await enforce_deletion_due(db, user)
            return user
        except HTTPException:
            return _guest_or_401()
    return _guest_or_401()
