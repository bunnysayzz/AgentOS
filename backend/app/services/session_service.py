"""Server-side login sessions for local JWT auth.

Local email/password sign-ins (and SSO / 2FA logins that finish with a
local JWT) now get a real session, stored in the ``sessions`` collection:

- one row per sign-in, keyed by the refresh token id,
- the access token carries the session id (``sid`` claim), so every
  request can check the session is still live,
- the refresh token carries the same id as its ``jti`` claim.

That makes three things possible that were frontend-only before:

- ``POST /auth/refresh`` mints a fresh access token from a valid
  refresh token (rotating the refresh token each time, so a stolen
  refresh token only works until the real owner refreshes),
- ``POST /auth/logout`` revokes the session server-side, so the
  refresh token stops working immediately,
- the session cap (``max_sessions_per_user``) and the session timeout
  (``session_timeout_hours``) are enforced here, on the server.

Scope note: Firebase ID tokens are verified against Google and this
server cannot revoke them, so none of this applies to Firebase
sign-ins. For those, the session timeout stays frontend-only (the
App-level watcher). Local JWT sessions are the ones with server-side
revocation, cap and timeout.
"""

import hashlib
import logging
from datetime import datetime, timedelta, timezone

from app.core.collections import SESSIONS
from app.core.config import settings
from app.core.db import AnyDB, new_id, now_iso
from app.core.security import create_access_token, create_refresh_token, decode_token

logger = logging.getLogger(__name__)


# Fallback when the deployment setting is missing or unusable. The
# setting itself lives in deployment.MODE_DEFAULTS (default 5).
DEFAULT_MAX_SESSIONS_PER_USER = 5


class SessionError(Exception):
    """A refresh token or session is not usable (bad, revoked, expired)."""


class SessionCapError(Exception):
    """The user already has the maximum number of live sessions."""


def _parse_iso(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def session_timeout_hours(db: AnyDB | None) -> float | None:
    """Absolute session lifetime in hours, or None when unset/disabled."""
    try:
        from app.core import deployment

        value = deployment.effective_values(db).get("session_timeout_hours")
    except Exception:
        value = None
    if value is None:
        return None
    try:
        hours = float(value)
    except (TypeError, ValueError):
        return None
    if hours <= 0:
        return None
    return hours


def max_sessions_per_user(db: AnyDB | None) -> int:
    """How many live sessions one user may hold at once."""
    try:
        from app.core import deployment

        value = deployment.effective_values(db).get("max_sessions_per_user")
    except Exception:
        value = None
    try:
        cap = int(value) if value is not None else DEFAULT_MAX_SESSIONS_PER_USER
    except (TypeError, ValueError):
        cap = DEFAULT_MAX_SESSIONS_PER_USER
    return cap if cap > 0 else DEFAULT_MAX_SESSIONS_PER_USER


def _absolute_expires_at(created: datetime, db: AnyDB | None) -> str | None:
    """Absolute end of this session, from the timeout setting at login."""
    hours = session_timeout_hours(db)
    if hours is None:
        return None
    return (created + timedelta(hours=hours)).isoformat()


def _row_is_live(row: dict, now: datetime | None = None) -> bool:
    """True when the session row still allows refresh / API use."""
    now = now or datetime.now(timezone.utc)
    if row.get("revoked_at"):
        return False
    refresh_expires = _parse_iso(row.get("refresh_expires_at"))
    if refresh_expires is not None and now >= refresh_expires:
        return False
    absolute_expires = _parse_iso(row.get("absolute_expires_at"))
    if absolute_expires is not None and now >= absolute_expires:
        return False
    return True


def active_sessions(db: AnyDB, user_id: str) -> list[dict]:
    """Live (not revoked, not expired) session rows for one user."""
    now = datetime.now(timezone.utc)
    return [
        row
        for row in db.query(SESSIONS, "user_id", str(user_id))
        if _row_is_live(row, now)
    ]


def session_is_usable(db: AnyDB, session_id: str) -> bool:
    """True when the session behind an access token is still live.

    Used on every request for local JWTs (see deps). A missing row
    means the session was revoked or never existed.
    """
    row = db.get(SESSIONS, str(session_id))
    if row is None:
        return False
    return _row_is_live(row)


def _store_session(
    db: AnyDB,
    session_id: str,
    user_id: str,
    refresh_token: str,
    absolute_expires_at: str | None,
    user_agent: str | None = None,
    ip: str | None = None,
) -> dict:
    now = datetime.now(timezone.utc)
    row = {
        "id": session_id,
        "user_id": str(user_id),
        "refresh_token_sha256": hashlib.sha256(refresh_token.encode()).hexdigest(),
        "created_at": now.isoformat(),
        "refresh_expires_at": (
            now + timedelta(days=settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS)
        ).isoformat(),
        "absolute_expires_at": absolute_expires_at,
        "last_used_at": now.isoformat(),
        "revoked_at": None,
        "user_agent": user_agent,
        "ip": ip,
    }
    db.set(SESSIONS, session_id, row)
    return row


def issue_session(
    db: AnyDB,
    user_id: str,
    user_agent: str | None = None,
    ip: str | None = None,
    enforce_cap: bool = True,
    absolute_expires_at: str | None = None,
) -> dict:
    """Create a session and return its tokens.

    Raises SessionCapError when the user already holds the maximum
    number of live sessions. Rotation passes enforce_cap=False: it
    replaces a session, so the count does not grow.
    """
    if enforce_cap:
        live = active_sessions(db, user_id)
        if len(live) >= max_sessions_per_user(db):
            raise SessionCapError(
                "Too many active sessions. Sign out from another device "
                "first, or use POST /auth/logout-all to end all sessions."
            )
    now = datetime.now(timezone.utc)
    if absolute_expires_at is None:
        absolute_expires_at = _absolute_expires_at(now, db)
    # The session id is minted first: it is the refresh token's jti
    # and the access token's sid, so both tokens point at this row.
    session_id = new_id()
    refresh_token = create_refresh_token(
        subject=str(user_id), session_id=session_id
    )
    row = _store_session(
        db,
        session_id,
        user_id,
        refresh_token,
        absolute_expires_at,
        user_agent=user_agent,
        ip=ip,
    )
    return {
        "access_token": create_access_token(
            subject=str(user_id), session_id=row["id"]
        ),
        "refresh_token": refresh_token,
        "session_id": row["id"],
    }


def refresh_session(db: AnyDB, refresh_token: str) -> dict:
    """Trade a refresh token for a fresh token pair (rotating it).

    The old refresh token is revoked as part of the trade, so a
    replayed refresh token is rejected. Raises SessionError when the
    token is bad, revoked, or past the session timeout.
    """
    payload = decode_token(refresh_token or "")
    if not payload or payload.get("type") != "refresh":
        raise SessionError("That refresh token is not valid.")
    user_id = str(payload.get("sub") or "")
    session_id = str(payload.get("jti") or "")
    if not user_id or not session_id:
        raise SessionError("That refresh token is not valid.")
    row = db.get(SESSIONS, session_id)
    if row is None or str(row.get("user_id") or "") != user_id:
        raise SessionError("That refresh token is not valid.")
    presented_hash = hashlib.sha256(refresh_token.encode()).hexdigest()
    if presented_hash != row.get("refresh_token_sha256"):
        raise SessionError("That refresh token is not valid.")
    if not _row_is_live(row):
        raise SessionError("That session has ended. Sign in again.")
    # Rotate: revoke the old row first, then issue a replacement that
    # keeps the original absolute expiry, so refresh can never stretch
    # a session past session_timeout_hours.
    db.set(SESSIONS, session_id, {**dict(row), "revoked_at": now_iso()})
    tokens = issue_session(
        db,
        user_id,
        user_agent=row.get("user_agent"),
        ip=row.get("ip"),
        enforce_cap=False,
        absolute_expires_at=row.get("absolute_expires_at"),
    )
    tokens["user_id"] = user_id
    return tokens


def revoke_session(db: AnyDB, session_id: str) -> bool:
    """Revoke one session. True when a live session was revoked."""
    row = db.get(SESSIONS, str(session_id))
    if row is None or row.get("revoked_at"):
        return False
    db.set(SESSIONS, str(session_id), {**dict(row), "revoked_at": now_iso()})
    return True


def revoke_all_sessions(db: AnyDB, user_id: str) -> int:
    """Revoke every live session for a user. Returns how many."""
    count = 0
    for row in active_sessions(db, user_id):
        if revoke_session(db, str(row["id"])):
            count += 1
    return count


def revoke_session_for_access_token(db: AnyDB, access_token: str) -> bool:
    """Revoke the session behind an access token, if it has one.

    Tokens without a session id (issued before sessions existed, or
    Firebase ID tokens) have nothing to revoke and return False.
    """
    payload = decode_token(access_token or "")
    session_id = str(payload.get("sid") or "")
    if not session_id:
        return False
    return revoke_session(db, session_id)
