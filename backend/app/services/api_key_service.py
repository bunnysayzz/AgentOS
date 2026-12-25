"""API Key service - create, list, revoke, and validate API keys (Firestore)."""

import hashlib
import secrets
from datetime import datetime, timezone

from app.core.collections import API_KEYS
from app.core.db import AnyDB, stamp
from app.schemas.user import ApiKeyCreate

# ─── Scopes ────────────────────────────────────────────
# The only three scope values a key can carry. ``admin`` implies the
# other two and ``write`` implies ``read``: a key that can write can
# always read. Scopes cap the KEY, never the user: a key owned by a
# superuser is still capped by its own scopes.
API_KEY_SCOPES = ("read", "write", "admin")

_SCOPE_IMPLIES = {
    "read": {"read"},
    "write": {"read", "write"},
    "admin": {"read", "write", "admin"},
}


def parse_key_scopes(scopes_value) -> set[str] | None:
    """Parse the stored comma-joined scopes of a key row.

    Returns None when the row carries no scope list at all: keys
    created before scopes shipped have ``scopes`` NULL. Those legacy
    keys are capped at read+write (never admin, and session-only
    operations refuse keys outright) so old integrations keep
    working without silently keeping full account access. Owners
    should rotate them into explicitly scoped keys. An explicitly
    empty string means the key was created with no scopes, and
    grants nothing.
    """
    if scopes_value is None:
        return None
    if isinstance(scopes_value, (list, tuple, set)):
        return {str(s).strip() for s in scopes_value if str(s).strip()}
    return {s.strip() for s in str(scopes_value).split(",") if s.strip()}


def key_has_scope(key_row: dict, *required: str) -> bool:
    """True when the key row grants every required scope.

    A row with no scope list (NULL, pre-scopes keys) grants
    read+write only, never admin. Unknown stored values grant
    nothing beyond what they literally name.
    """
    stored = parse_key_scopes(key_row.get("scopes"))
    if stored is None:
        return all(r in ("read", "write") for r in required)
    granted: set[str] = set()
    for scope in stored:
        granted |= _SCOPE_IMPLIES.get(scope, set())
    return all(r in granted for r in required)


def require_key_scopes(key_row: dict, *required: str) -> None:
    """Raise 403 when the key row lacks any required scope."""
    if not key_has_scope(key_row, *required):
        missing = [r for r in required if not key_has_scope(key_row, r)]
        raise ApiKeyInsufficientScopeError(
            f"API key does not have the required scope(s): {', '.join(missing)}"
        )


# ─── Errors ──────────────────────────────────────────


class ApiKeyError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


class ApiKeyNotFoundError(ApiKeyError):
    def __init__(self):
        super().__init__("API key not found", status_code=404)


class ApiKeyInsufficientScopeError(ApiKeyError):
    """The key is valid, but its scopes do not cover the operation.

    Raised by the scope check in :func:`verify_api_key` (and by
    :func:`require_key_scopes`); callers turn it into a 403, never a
    401, so a scope denial is never confused with a bad key.
    """

    def __init__(self, message: str = "API key does not have the required scope"):
        super().__init__(message, status_code=403)


# ─── Key Generation ─────────────────────────────────


def generate_api_key() -> tuple[str, str, str]:
    """Generate a new API key.

    Returns: (full_key, key_prefix, key_hash)
    Format: agos_{prefix}_{secret}
    """
    prefix = secrets.token_hex(4)  # 8 chars
    secret = secrets.token_hex(24)  # 48 chars
    full_key = f"agos_{prefix}_{secret}"
    key_prefix = f"agos_{prefix}"
    key_hash = hashlib.sha256(full_key.encode()).hexdigest()
    return full_key, key_prefix, key_hash


# ─── CRUD ──────────────────────────────────────────


async def create_api_key(
    db: AnyDB, user_id: str, key_in: ApiKeyCreate
) -> tuple[dict, str]:
    """Create a new API key for a user. Returns (key_record, full_key)."""
    full_key, key_prefix, key_hash = generate_api_key()
    if key_in.expires_at is not None:
        expires = key_in.expires_at
        if expires.tzinfo is None:
            from datetime import timezone as _tz

            expires = expires.replace(tzinfo=_tz.utc)
        now = datetime.now(timezone.utc)
        if expires <= now:
            raise ApiKeyError("expires_at must be in the future", status_code=400)
        if (expires - now).days > 366:
            raise ApiKeyError(
                "expires_at must be within one year. Create a shorter-lived key "
                "and rotate it instead.",
                status_code=400,
            )

    # Scopes are stored comma-joined, as before. No scopes passed
    # defaults to read-only: full access must be an explicit choice,
    # never the omission default. An explicit empty list is a real
    # choice (a key that can do nothing) and stores as an empty
    # string. Anything outside the vocabulary is rejected.
    if key_in.scopes is None:
        scopes = ["read"]
    else:
        scopes = list(dict.fromkeys(key_in.scopes))
        bad = sorted(set(scopes) - set(API_KEY_SCOPES))
        if bad:
            raise ApiKeyError(
                f"Unknown API key scope(s): {', '.join(bad)}. "
                f"Use one of: {', '.join(API_KEY_SCOPES)}",
                status_code=400,
            )

    api_key = stamp({
        "user_id": str(user_id),
        "name": key_in.name,
        "key_hash": key_hash,
        "key_prefix": key_prefix,
        "scopes": ",".join(scopes),
        "expires_at": key_in.expires_at.isoformat() if key_in.expires_at else None,
        "is_active": True,
        "last_used_at": None,
    })
    db.add(API_KEYS, api_key)
    return api_key, full_key


async def list_user_api_keys(db: AnyDB, user_id: str) -> list[dict]:
    """List all API keys for a user."""
    rows = [r for r in db.query(API_KEYS, "user_id", str(user_id)) if not r.get("deleted_at")]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    for row in rows:
        if row.get("scopes") is None:
            # Show the effective legacy cap, not a blank that reads
            # as no access while the key still works.
            row["scopes"] = "read,write"
    return rows


async def get_api_key_by_id(db: AnyDB, key_id: str, user_id: str) -> dict | None:
    """Get a specific API key by ID (scoped to user)."""
    api_key = db.get(API_KEYS, str(key_id))
    if api_key is None or str(api_key.get("user_id") or "") != str(user_id):
        return None
    return api_key


def verify_api_key(
    db: AnyDB, full_key: str, required_scopes: list[str] | tuple[str, ...] | None = None
) -> dict | None:
    """Validate a full API key (sync - used by the MCP auth middleware).

    Returns the key record when the hash matches, the key is active and not
    expired; otherwise None. Bumps ``last_used_at`` on success.

    When ``required_scopes`` is given, the key must also grant every one
    of them (``admin`` implies ``write`` implies ``read``); a valid key
    that falls short raises :class:`ApiKeyInsufficientScopeError` (403)
    instead of returning None, so callers never report a scope denial
    as a bad key. A superuser-owned key is capped exactly the same way.
    Keys created before scopes shipped carry no scope list and are not
    capped; every key created now stores an explicit list.
    """
    if not full_key or not full_key.startswith("agos_"):
        return None

    # Storage hash for a 192-bit random token (secrets.token_hex(24)
    # in generate_api_key), not a password: a fast SHA-256 lookup
    # hash is the right tool here, same as GitHub token storage.
    # There is no low-entropy secret to stretch.
    key_hash = hashlib.sha256(full_key.encode()).hexdigest()
    now = datetime.now(timezone.utc)
    for row in db.query(API_KEYS, "key_hash", key_hash):
        if not row.get("is_active"):
            continue
        if row.get("deleted_at"):
            continue
        # Rotation grace (batch 12): an old key rotated away from
        # works until grace_expires_at, then fails even if active.
        grace = row.get("grace_expires_at")
        if grace:
            try:
                if datetime.fromisoformat(str(grace).replace("Z", "+00:00")) < now:
                    continue
            except Exception:
                continue
        expires = row.get("expires_at")
        if expires:
            try:
                if datetime.fromisoformat(expires.replace("Z", "+00:00")) < now:
                    continue
            except Exception:
                continue
        # Incident kill switch (#413): a killed key fails next call.
        try:
            from app.services import governance_service

            if governance_service.quarantine_for(
                    db, row.get("workspace_id"), "api_key", str(row["id"])):
                continue
        except Exception:
            pass
        if required_scopes:
            require_key_scopes(row, *required_scopes)
        row["last_used_at"] = now.isoformat()
        db.set(API_KEYS, row["id"], row)
        return row
    return None


async def revoke_api_key(db: AnyDB, key_id: str, user_id: str) -> None:
    """Revoke (soft-delete) an API key."""
    api_key = await get_api_key_by_id(db, key_id, user_id)
    if api_key is None:
        raise ApiKeyNotFoundError()
    api_key["is_active"] = False
    db.set(API_KEYS, api_key["id"], api_key)


async def delete_api_key(db: AnyDB, key_id: str, user_id: str) -> None:
    """Permanently delete an API key."""
    api_key = await get_api_key_by_id(db, key_id, user_id)
    if api_key is None:
        raise ApiKeyNotFoundError()
    db.delete(API_KEYS, api_key["id"])
