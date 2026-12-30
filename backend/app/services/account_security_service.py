"""Account security gate for destructive / sensitive account actions.

Pattern follows the big platforms (GitHub typed confirmation plus
sudo-mode reauth, Google fresh sign-in before account changes, Stripe
reauth before sensitive settings): being signed in is never enough to
delete an account or export its data.

Flow:
1. Reauthenticate for one purpose ("delete" or "export") with whatever
   the account actually has: local password, TOTP/backup code, a
   6-digit email code (SMTP deployments), or a Firebase ID token whose
   ``auth_time`` is fresh (the client reauthenticates with Firebase
   first, password credential or Google popup). Success mints a
   purpose-bound reauth token that lives 5 minutes and works exactly
   once: the token id is stored hashed and consumed by the action it
   authorizes, so a captured token cannot be replayed.
2. Delete additionally needs typed DELETE plus the account email, then
   only *schedules* deletion 7 days out. Other sessions are revoked
   and API keys disabled immediately (the lock), an audit entry and
   (when SMTP exists) an email notice with a cancel token go out, and
   the signed-in user can cancel any time during the grace period.
   After the grace period the scheduler tick, or the next request from
   that user, executes the real deletion.
3. Export additionally mints a single-use download token that lives
   5 minutes. The export itself never contains raw secrets.

State lives in one ``account_security`` doc per user. Codes and tokens
are stored only as HMAC hashes, with expiry and attempt caps. Every
code and token here is single-use and bound to one purpose: email
codes, the reauth token itself, the export download token, and the
deletion cancel token are all consumed (or invalidated) on use, and
TOTP/backup codes are consumed in ``two_factor``.
"""

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from jose import JWTError, jwt

from app.core.collections import ACCOUNT_SECURITY, API_KEYS, USERS
from app.core.config import settings
from app.core.db import AnyDB, now_iso
from app.core.security import verify_password

PURPOSES = ("delete", "export", "admin_grant", "ownership_transfer")
REAUTH_TOKEN_MINUTES = 5
EMAIL_CODE_MINUTES = 10
EMAIL_CODE_MAX_ATTEMPTS = 5
EXPORT_TOKEN_MINUTES = 5
DELETION_GRACE_DAYS = 7
FIREBASE_REAUTH_MAX_AGE_SECONDS = 300


class AccountSecurityError(Exception):
    """User-safe account-security error."""

    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)



def _email_enabled(db) -> bool:
    from app.services import email_service

    return email_service.email_enabled(db)

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _hash(value: str) -> str:
    return hmac.new(
        settings.SECRET_KEY.encode(), value.encode(), hashlib.sha256
    ).hexdigest()


def _doc_id(user_id: str) -> str:
    return f"acctsec:{user_id}"


def _load(db: AnyDB, user_id: str) -> dict:
    return db.get(ACCOUNT_SECURITY, _doc_id(user_id)) or {
        "id": _doc_id(user_id),
        "user_id": str(user_id),
    }


def _save(db: AnyDB, doc: dict) -> None:
    db.set(ACCOUNT_SECURITY, doc["id"], dict(doc))


def _raw_user(db: AnyDB, user_id: str) -> dict | None:
    return db.get(USERS, str(user_id))


async def _audit(db, user_id, action, details=None):
    from app.services.telemetry_service import create_audit_log

    try:
        await create_audit_log(
            db, None, str(user_id), action, "account", str(user_id), details or {}
        )
    except Exception:
        pass  # audit must never block the security flow itself


# ─── What can this account reauthenticate with? ──────────────────────


def reauth_methods(db: AnyDB, user: dict) -> dict:
    raw = _raw_user(db, str(user["id"])) or {}
    return {
        "local_password": bool(raw.get("password_hash")),
        "totp": bool(raw.get("totp_enabled")),
        "email_code": _email_enabled(db),
        "firebase": bool(raw.get("firebase_uid")),
    }


def security_status(db: AnyDB, user: dict) -> dict:
    doc = _load(db, str(user["id"]))
    deletion = doc.get("deletion") or None
    return {
        "email": user.get("email"),
        "methods": reauth_methods(db, user),
        "deletion": (
            {
                "scheduled_at": deletion.get("scheduled_at"),
                "execute_after": deletion.get("execute_after"),
                "grace_days": DELETION_GRACE_DAYS,
            }
            if deletion
            else None
        ),
    }


# ─── Email one-time code ─────────────────────────────────────────────


async def send_email_code(db: AnyDB, user: dict, purpose: str) -> dict:
    if purpose not in PURPOSES:
        raise AccountSecurityError("Unknown purpose.")
    if not _email_enabled(db):
        raise AccountSecurityError(
            "Email codes are not available on this deployment (email is "
            "not set up in Settings, Email). Use your password, authenticator code, or "
            "sign-in confirmation instead.",
            status_code=400,
        )
    code = f"{secrets.randbelow(1_000_000):06d}"
    doc = _load(db, str(user["id"]))
    codes = dict(doc.get("email_codes") or {})
    codes[purpose] = {
        "code_hash": _hash(f"{user['id']}:{purpose}:{code}"),
        "expires_at": (_now() + timedelta(minutes=EMAIL_CODE_MINUTES)).isoformat(),
        "attempts": 0,
    }
    doc["email_codes"] = codes
    _save(db, doc)

    from app.services.builtin_tools import _send_email

    result = await _send_email(
        {
            "to": user.get("email"),
            "subject": "Your AgentOS confirmation code",
            "message": (
                f"Your confirmation code is {code}. It expires in "
                f"{EMAIL_CODE_MINUTES} minutes.\n\n"
                "It was requested to "
                + {
                    "delete": "schedule deletion of your AgentOS account.",
                    "export": "export your AgentOS data.",
                    "admin_grant": "grant workspace admin access.",
                    "ownership_transfer": "start a workspace ownership transfer.",
                }[purpose]
                + "\nIf this was not you, ignore this email and change "
                "your password. Nothing happens without the code."
            ),
        }
    )
    if not result.get("ok"):
        raise AccountSecurityError(
            "Could not send the code email. Try another confirmation method.",
            status_code=502,
        )
    await _audit(db, user["id"], "account_reauth_code_sent", {"purpose": purpose})
    return {"sent": True, "expires_in_minutes": EMAIL_CODE_MINUTES}


def _verify_email_code(db: AnyDB, user: dict, purpose: str, code: str) -> bool:
    doc = _load(db, str(user["id"]))
    entry = (doc.get("email_codes") or {}).get(purpose)
    if not entry:
        return False
    expires = _parse(entry.get("expires_at"))
    if expires is None or expires < _now() or (
        int(entry.get("attempts") or 0) >= EMAIL_CODE_MAX_ATTEMPTS
    ):
        # Dead code: drop it so it can never be revived by a later
        # write of a stale doc, and a fresh code must be requested.
        codes = dict(doc.get("email_codes") or {})
        codes.pop(purpose, None)
        doc["email_codes"] = codes
        _save(db, doc)
        return False
    entry["attempts"] = int(entry.get("attempts") or 0) + 1
    ok = hmac.compare_digest(
        _hash(f"{user['id']}:{purpose}:{(code or '').strip()}"),
        str(entry.get("code_hash") or ""),
    )
    if ok:
        codes = dict(doc.get("email_codes") or {})
        codes.pop(purpose, None)
        doc["email_codes"] = codes
    else:
        codes = dict(doc.get("email_codes") or {})
        codes[purpose] = entry
        doc["email_codes"] = codes
    _save(db, doc)
    return ok


# ─── Reauthentication ────────────────────────────────────────────────


def _verify_firebase_reauth(db: AnyDB, user: dict, token: str) -> bool:
    """True when the Firebase token proves a sign-in in the last 5 min
    for this same account. The client reauthenticates first, which
    refreshes ``auth_time``; a long-lived session token alone fails.

    The subject must match the ``firebase_uid`` bound to the account
    and the email must be verified, same as sign-in: an email match
    alone proves nothing, because anyone can register an unverified
    Firebase account with someone else's address and get a fresh
    ``auth_time`` for it. That token must never reauthenticate the
    real account."""
    from app.core.firebase import verify_firebase_token
    from app.services.auth_service import claim_verified

    try:
        claims = verify_firebase_token(token or "")
    except Exception:
        return False
    raw = _raw_user(db, str(user["id"])) or {}
    bound_uid = str(raw.get("firebase_uid") or "").strip()
    claim_uid = str(
        claims.get("uid") or claims.get("user_id") or claims.get("sub") or ""
    ).strip()
    if not bound_uid or not claim_uid or claim_uid != bound_uid:
        return False
    if not claim_verified(claims.get("email_verified")):
        return False
    email = str(claims.get("email") or "").strip().lower()
    if not email or email != str(user.get("email") or "").strip().lower():
        return False
    auth_time = claims.get("auth_time")
    if not isinstance(auth_time, (int, float)):
        return False
    age = _now().timestamp() - float(auth_time)
    return -60 <= age <= FIREBASE_REAUTH_MAX_AGE_SECONDS


async def verify_reauth(
    db: AnyDB,
    user: dict,
    purpose: str,
    method: str,
    password: str = "",
    code: str = "",
    firebase_id_token: str = "",
) -> dict:
    """Verify one reauth method, mint a 5-minute purpose-bound token."""
    if purpose not in PURPOSES:
        raise AccountSecurityError("Unknown purpose.")
    raw = _raw_user(db, str(user["id"])) or {}
    ok = False
    if method == "password":
        stored = raw.get("password_hash")
        ok = bool(stored) and bool(password) and verify_password(password, stored)
    elif method == "totp":
        from app.services import two_factor

        ok = two_factor.verify_challenge_code(db, str(user["id"]), code)
    elif method == "email_code":
        ok = _verify_email_code(db, user, purpose, code)
    elif method == "firebase":
        ok = _verify_firebase_reauth(db, user, firebase_id_token)
    else:
        raise AccountSecurityError("Unknown confirmation method.")
    if not ok:
        await _audit(
            db, user["id"], "account_reauth_failed",
            {"purpose": purpose, "method": method},
        )
        raise AccountSecurityError(
            "That confirmation did not check out. Try again.",
            status_code=403,
        )
    now = _now()
    jti = secrets.token_hex(16)
    token = jwt.encode(
        {
            "sub": str(user["id"]),
            "exp": now + timedelta(minutes=REAUTH_TOKEN_MINUTES),
            "iat": now,
            "type": "account_reauth",
            "purpose": purpose,
            "jti": jti,
        },
        settings.SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )
    # Record the token id (hashed) so the action it authorizes can
    # consume it exactly once. Without this row the JWT alone would
    # be replayable for its whole 5 minutes. Expired rows are pruned
    # here so the doc stays small.
    doc = _load(db, str(user["id"]))
    live = {
        key: entry
        for key, entry in (doc.get("reauth_tokens") or {}).items()
        if (_parse((entry or {}).get("expires_at")) or now) > now
    }
    live[_hash(jti)] = {
        "purpose": purpose,
        "expires_at": (now + timedelta(minutes=REAUTH_TOKEN_MINUTES)).isoformat(),
    }
    doc["reauth_tokens"] = live
    _save(db, doc)
    await _audit(
        db, user["id"], "account_reauth_ok", {"purpose": purpose, "method": method}
    )
    return {"reauth_token": token, "expires_in_seconds": REAUTH_TOKEN_MINUTES * 60}


def require_purpose_reauth(db: AnyDB, user_id, purpose: str, token: str | None) -> None:
    """Purpose-bound reauth for member security actions (admin grant,
    ownership transfer). Local mode has one implicit user and no
    credential to re-prove, so it is exempt, same as its auth."""
    if settings.is_local_mode:
        return
    require_reauth_token(db, {"id": str(user_id)}, purpose, token or "")


def require_reauth_token(db: AnyDB, user: dict, purpose: str, token: str) -> None:
    """Consume a reauth token, or raise.

    The token must be a live JWT for this user and purpose AND its id
    must still be on file from when it was minted. The row is removed
    here, before the authorized action runs, so the same token can
    never authorize a second action (replay inside the 5-minute
    window included). A token minted before single-use rows existed
    has no row and is refused; it would have expired in 5 minutes
    anyway, and the user just confirms again.
    """
    try:
        payload = jwt.decode(
            token or "", settings.SECRET_KEY, algorithms=[settings.JWT_ALGORITHM]
        )
    except JWTError:
        raise AccountSecurityError(
            "Confirmation expired. Confirm it is you again.", status_code=403
        )
    if (
        payload.get("type") != "account_reauth"
        or payload.get("purpose") != purpose
        or str(payload.get("sub") or "") != str(user["id"])
        or not payload.get("jti")
    ):
        raise AccountSecurityError(
            "Confirmation expired. Confirm it is you again.", status_code=403
        )
    doc = _load(db, str(user["id"]))
    rows = dict(doc.get("reauth_tokens") or {})
    entry = rows.pop(_hash(str(payload["jti"])), None)
    expires = _parse((entry or {}).get("expires_at"))
    if (
        entry is None
        or entry.get("purpose") != purpose
        or expires is None
        or expires < _now()
    ):
        raise AccountSecurityError(
            "Confirmation expired. Confirm it is you again.", status_code=403
        )
    doc["reauth_tokens"] = rows
    _save(db, doc)


# ─── Scheduled deletion with grace period ────────────────────────────


async def schedule_deletion(
    db: AnyDB,
    user: dict,
    *,
    reauth_token: str,
    confirm_text: str,
    confirm_email: str,
    reason: str = "",
    current_session_id: str = "",
) -> dict:
    # Validate the typed confirmation before consuming the single-use
    # reauth token, so a typo does not burn it.
    if (confirm_text or "").strip() != "DELETE":
        raise AccountSecurityError('Type DELETE exactly to confirm.')
    if (confirm_email or "").strip().lower() != str(
        user.get("email") or ""
    ).strip().lower():
        raise AccountSecurityError("The email you typed does not match this account.")
    if _load(db, str(user["id"])).get("deletion"):
        raise AccountSecurityError("Deletion is already scheduled for this account.")
    require_reauth_token(db, user, "delete", reauth_token)
    doc = _load(db, str(user["id"]))
    cancel_token = secrets.token_urlsafe(32)
    execute_after = _now() + timedelta(days=DELETION_GRACE_DAYS)
    doc["deletion"] = {
        "scheduled_at": now_iso(),
        "execute_after": execute_after.isoformat(),
        "reason": (reason or "").strip()[:500],
        "cancel_token_hash": _hash(cancel_token),
    }
    _save(db, doc)

    # The lock: kill every other session and disable API keys now, so a
    # hijacked session cannot keep using the account during the grace
    # period. The current session stays so the owner can cancel.
    from app.services import session_service

    revoked = 0
    for row in session_service.active_sessions(db, str(user["id"])):
        if str(row["id"]) != str(current_session_id or ""):
            if session_service.revoke_session(db, str(row["id"])):
                revoked += 1
    disabled_keys = 0
    for key in db.query(API_KEYS, "user_id", str(user["id"])):
        if key.get("is_active"):
            db.set(
                API_KEYS,
                key["id"],
                {**dict(key), "is_active": False, "disabled_by_deletion": True},
            )
            disabled_keys += 1

    await _audit(
        db, user["id"], "account_deletion_scheduled",
        {
            "execute_after": execute_after.isoformat(),
            "sessions_revoked": revoked,
            "api_keys_disabled": disabled_keys,
        },
    )
    if _email_enabled(db):
        from app.services.builtin_tools import _send_email

        await _send_email(
            {
                "to": user.get("email"),
                "subject": "Your AgentOS account is scheduled for deletion",
                "message": (
                    "Deletion of your AgentOS account was scheduled. It "
                    f"will happen after {execute_after.date().isoformat()} "
                    f"({DELETION_GRACE_DAYS} days). Other sessions were "
                    "signed out and API keys disabled.\n\n"
                    "If this was not you, sign in and cancel from "
                    "Settings, Profile, Danger Zone. Cancel token: "
                    f"{cancel_token}\n"
                ),
            },
            {"db": db, "user": user},
        )
    return {
        "scheduled": True,
        "execute_after": execute_after.isoformat(),
        "grace_days": DELETION_GRACE_DAYS,
        "sessions_revoked": revoked,
        "api_keys_disabled": disabled_keys,
    }


async def cancel_deletion(db: AnyDB, user: dict) -> dict:
    doc = _load(db, str(user["id"]))
    if not doc.get("deletion"):
        raise AccountSecurityError("No deletion is scheduled for this account.")
    doc["deletion"] = None
    _save(db, doc)
    restored = 0
    for key in db.query(API_KEYS, "user_id", str(user["id"])):
        if key.get("disabled_by_deletion"):
            row = {**dict(key), "is_active": True}
            row.pop("disabled_by_deletion", None)
            db.set(API_KEYS, key["id"], row)
            restored += 1
    await _audit(
        db, user["id"], "account_deletion_cancelled", {"api_keys_restored": restored}
    )
    return {"cancelled": True, "api_keys_restored": restored}


async def cancel_deletion_with_token(db: AnyDB, user_id: str, token: str) -> dict:
    """Cancel via the emailed token (no session needed: cancelling is
    the safe direction, and the token is 256-bit, hashed at rest)."""
    doc = _load(db, str(user_id))
    deletion = doc.get("deletion") or {}
    execute_after = _parse(deletion.get("execute_after"))
    if execute_after is not None and execute_after <= _now():
        # Grace period is over; the token dies with it.
        raise AccountSecurityError("That cancel token is not valid.", status_code=403)
    if not deletion or not hmac.compare_digest(
        _hash(token or ""), str(deletion.get("cancel_token_hash") or "")
    ):
        raise AccountSecurityError("That cancel token is not valid.", status_code=403)
    from app.services import auth_service

    user = auth_service.get_user_by_id(db, str(user_id))
    if user is None:
        raise AccountSecurityError("Account not found.", status_code=404)
    return await cancel_deletion(db, user)


def deletion_due(db: AnyDB, user_id: str) -> bool:
    deletion = (_load(db, str(user_id)).get("deletion") or {})
    execute_after = _parse(deletion.get("execute_after"))
    return bool(execute_after and execute_after <= _now())


async def execute_deletion_if_due(db: AnyDB, user: dict) -> bool:
    """Run the real deletion once the grace period has passed."""
    if not deletion_due(db, str(user["id"])):
        return False
    from app.services import account_service, session_service

    await _audit(db, user["id"], "account_deletion_executed", {})
    session_service.revoke_all_sessions(db, str(user["id"]))
    await account_service.delete_user_data(db, user)
    db.delete(ACCOUNT_SECURITY, _doc_id(str(user["id"])))
    return True


async def execute_due_deletions(db: AnyDB) -> int:
    """Scheduler entry point: execute every deletion past its grace."""
    from app.services import auth_service

    count = 0
    for doc in db.query(ACCOUNT_SECURITY):
        user_id = str(doc.get("user_id") or "")
        if not user_id or not deletion_due(db, user_id):
            continue
        user = auth_service.get_user_by_id(db, user_id)
        if user is not None and await execute_deletion_if_due(db, user):
            count += 1
    return count


# ─── Export download token (single use, short lived) ─────────────────


async def issue_export_token(db: AnyDB, user: dict, reauth_token: str) -> dict:
    require_reauth_token(db, user, "export", reauth_token)
    token = secrets.token_urlsafe(32)
    doc = _load(db, str(user["id"]))
    doc["export_token"] = {
        "token_hash": _hash(token),
        "expires_at": (_now() + timedelta(minutes=EXPORT_TOKEN_MINUTES)).isoformat(),
        "used_at": None,
    }
    _save(db, doc)
    await _audit(db, user["id"], "account_export_token_issued", {})
    return {"download_token": token, "expires_in_seconds": EXPORT_TOKEN_MINUTES * 60}


async def consume_export_token(db: AnyDB, user: dict, token: str) -> None:
    doc = _load(db, str(user["id"]))
    entry = doc.get("export_token") or {}
    expires = _parse(entry.get("expires_at"))
    valid = (
        entry
        and not entry.get("used_at")
        and expires is not None
        and expires >= _now()
        and hmac.compare_digest(
            _hash(token or ""), str(entry.get("token_hash") or "")
        )
    )
    if not valid:
        await _audit(db, user["id"], "account_export_token_rejected", {})
        raise AccountSecurityError(
            "That download link is expired or already used. "
            "Confirm it is you and request a fresh export.",
            status_code=403,
        )
    entry["used_at"] = now_iso()
    doc["export_token"] = entry
    _save(db, doc)
    await _audit(db, user["id"], "account_export_downloaded", {})
