"""Auth service — Firebase-first user management over Firestore.

Passwords are handled entirely by Firebase Auth (never stored server-side).
Users are auto-created in Firestore on first authenticated request, and the
configured FIRST_SUPERUSER_EMAIL is promoted to superuser automatically.
"""

from typing import Any

from app.core.config import settings
from app.core.db import AttrDict, FirestoreDB, now_iso

USERS = "users"


class AuthError(Exception):
    """Base auth error."""

    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


class UserAlreadyExistsError(AuthError):
    pass


class InvalidCredentialsError(AuthError):
    def __init__(self):
        super().__init__("Invalid username or password", status_code=401)


class TokenExpiredError(AuthError):
    def __init__(self):
        super().__init__("Token has expired", status_code=401)


class UserNotFoundError(AuthError):
    def __init__(self):
        super().__init__("User not found", status_code=404)


_FALSY_STRINGS = {"", "none", "null", "nan", "undefined"}


def _clean_str(value: Any) -> str | None:
    """Return None for missing/empty/"None" string values, else the string."""
    if value is None:
        return None
    if isinstance(value, str) and value.strip().lower() in _FALSY_STRINGS:
        return None
    return str(value) if value else None


def _as_bool(value: Any, default: bool = False) -> bool:
    """Coerce a stored value to a real boolean (legacy docs may hold None)."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def normalize_user(user: dict) -> dict:
    """Sanitize a Firestore user doc so API schemas can validate it.

    Legacy user documents (created before the Firestore migration) may hold
    ``None`` where the API expects a bool (``is_superuser``) or the literal
    string ``"None"`` for optional fields (``avatar_url``). Coerce those so
    ``UserResponse`` validation never 500s.
    """
    user["is_active"] = _as_bool(user.get("is_active"), True)
    user["is_superuser"] = _as_bool(user.get("is_superuser"), False)
    user["is_verified"] = _as_bool(user.get("is_verified"), False)
    user["full_name"] = _clean_str(user.get("full_name"))
    user["avatar_url"] = _clean_str(user.get("avatar_url"))
    user["username"] = (
        _clean_str(user.get("username"))
        or user.get("email", "").split("@")[0]
        or "user"
    )
    # Legacy docs may be missing these keys entirely — the schema needs them
    # present (even as null) or validation fails with "field required".
    user.setdefault("last_login_at", None)
    user.setdefault("created_at", now_iso())
    user.setdefault("updated_at", None)
    return user


def get_user_by_id(db: FirestoreDB, user_id: str) -> dict | None:
    """Get a user by their UUID (as stored in Firestore)."""
    user = db.get(USERS, str(user_id))
    if user is None or user.get("deleted_at"):
        return None
    return normalize_user(user)


def get_user_by_email(db: FirestoreDB, email: str) -> dict | None:
    """Get a non-deleted user by email."""
    for row in db.query(USERS, "email", email):
        if not row.get("deleted_at"):
            return normalize_user(row)
    return None


def get_user_by_username(db: FirestoreDB, username: str) -> dict | None:
    """Get a non-deleted user by username."""
    for row in db.query(USERS, "username", username):
        if not row.get("deleted_at"):
            return row
    return None


def _unique_username(db: FirestoreDB, base: str) -> str:
    """Return a username that doesn't collide with an existing user."""
    import re

    # UserResponse.username only allows [a-zA-Z0-9_-] — emails often contain
    # dots or other chars, so sanitize the base first.
    base = re.sub(r"[^a-zA-Z0-9_-]", "_", base)
    candidate = base[:64] or "user"
    counter = 1
    while get_user_by_username(db, candidate) is not None:
        suffix = f"_{counter}"
        candidate = f"{base[: 64 - len(suffix)]}{suffix}"
        counter += 1
    return candidate


class RegistrationClosedError(ValueError):
    """Raised when a brand-new user signs in while registration is closed.

    The API translates this to 401 (not a 500): the operator closed
    sign-ups, the visitor is not at fault. Existing users are never
    affected — only account creation is gated.
    """


def get_or_create_user_from_firebase(db: FirestoreDB, fb: dict) -> dict:
    """Find a user by Firebase email (or create them) and refresh login info.

    ``fb`` is the decoded Firebase ID token payload: ``uid``, ``email``,
    ``name``, ``picture``. Returns the Firestore user document dict.

    First-admin promotion: besides ``FIRST_SUPERUSER_EMAIL``, the email
    nominated as admin by first-run setup (/setup) is promoted to
    superuser on first sign-in — Firebase owns the account, so the setup
    can only nominate, and the promotion lands when that email signs in.
    """
    from app.core import deployment

    email = fb.get("email") or f"{fb.get('uid', 'user')}@agentos.studio"
    full_name = fb.get("name") or fb.get("email", "").split("@")[0]
    avatar_url = fb.get("picture")

    admin_email = deployment.get_admin_email(db)
    is_superuser = bool(
        settings.FIRST_SUPERUSER_EMAIL
        and email.lower() == settings.FIRST_SUPERUSER_EMAIL.lower()
    ) or bool(admin_email and email.lower() == admin_email.lower())

    user = get_user_by_email(db, email)
    if user is not None:
        # Refresh profile details and login bookkeeping. Google sign-in
        # supplies name/picture in the token claims — always adopt them when
        # the stored value is missing/placeholder ("None"), and keep a
        # user-set custom avatar/full name otherwise.
        updates: dict[str, Any] = {"last_login_at": now_iso()}
        if avatar_url and not user.get("avatar_url"):
            updates["avatar_url"] = avatar_url
        if full_name and not user.get("full_name"):
            updates["full_name"] = full_name
        # Reflect the token's real verification state: Google accounts are
        # always verified; email signups aren't until they click the link.
        updates["is_verified"] = bool(fb.get("email_verified"))
        # FIRST_SUPERUSER_EMAIL promotion is idempotent — re-apply on every
        # login so legacy accounts created before this rule get promoted.
        updates["is_superuser"] = is_superuser or bool(user.get("is_superuser"))
        updates["firebase_uid"] = fb.get("uid")
        user.update(updates)
        db.set(USERS, user["id"], user)
        return normalize_user(user)

    # New account: registration must be open on this deployment. The
    # default is open (current behaviour); the operator closes it from
    # first-run setup or the Admin UI. Checked only on creation, so
    # closing registration never locks out an existing user. The email
    # nominated as admin by first-run setup is always allowed in: closing
    # registration must never lock out the admin themselves.
    admin_email = deployment.get_admin_email(db)
    if not deployment.is_registration_open(db) and email.lower() != (admin_email or "").lower():
        raise RegistrationClosedError(
            "Registration is closed on this deployment. Ask the operator for an invite."
        )

    username = _unique_username(db, (fb.get("email") or "").split("@")[0] or "user")
    user = AttrDict({
        "id": _new_user_id(db),
        "email": email,
        "username": username,
        "full_name": _clean_str(full_name),
        "avatar_url": _clean_str(avatar_url),
        "is_active": True,
        "is_superuser": is_superuser,
        "is_verified": bool(fb.get("email_verified")),
        "last_login_at": now_iso(),
        "failed_login_attempts": 0,
        "firebase_uid": fb.get("uid"),
    })
    db.add(USERS, user)
    return normalize_user(user)


def _new_user_id(db: FirestoreDB) -> str:
    """Generate an unused UUID string for a user document."""
    import uuid

    while True:
        candidate = str(uuid.uuid4())
        if db.get(USERS, candidate) is None:
            return candidate


def update_user(db: FirestoreDB, user_id: str, updates: dict) -> dict | None:
    """Apply partial updates to a user document."""
    user = get_user_by_id(db, user_id)
    if user is None:
        return None
    # Never let an empty string or the literal "None" overwrite a real value.
    for field in ("full_name", "avatar_url", "username"):
        if field in updates:
            updates[field] = _clean_str(updates[field])
    user.update(updates)
    db.set(USERS, user["id"], user)
    return normalize_user(user)


def list_users(db: FirestoreDB, page: int = 1, page_size: int = 50) -> tuple[list[dict], int]:
    """List non-deleted users (superuser only), newest first."""
    rows = [r for r in db.query(USERS) if not r.get("deleted_at")]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    total = len(rows)
    start = (page - 1) * page_size
    return rows[start : start + page_size], total


def soft_delete_user(db: FirestoreDB, user_id: str) -> dict | None:
    """Soft-delete a user (deleted_at + is_active=False)."""
    user = get_user_by_id(db, user_id)
    if user is None:
        return None
    user["deleted_at"] = now_iso()
    user["is_active"] = False
    db.set(USERS, user["id"], user)
    return user
