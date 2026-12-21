"""Two-factor authentication (TOTP) and second-factor login challenges.

TOTP is the standard authenticator-app flow (Google Authenticator,
Authy, 1Password, any RFC 6238 app): the user scans a QR code once,
then types the 6-digit code at sign-in. Backup codes are the recovery
path when the authenticator is lost; an admin can also reset 2FA for a
user (see the admin reset endpoint). Nothing here locks a user out
without a way back.

Storage: the TOTP secret is Fernet-encrypted at rest in the user doc
(key provider scope ``totp``), backup codes are stored as SHA-256
hashes and consumed on use, and the secret and code hashes are never
returned by any API (``normalize_user`` strips them, like the password
hash). The secret is shown exactly once, at setup.

Codes are single-use: the last accepted TOTP time step is stored on
the user doc and any code from that step or earlier is refused, so a
code seen once (login, reauth, disable, backup regeneration) cannot
be replayed inside its validity window for another action. Failed
attempts are capped: 5 wrong codes lock code verification for 15
minutes, backup codes included.

Login enforcement: a user with TOTP enabled cannot finish sign-in
with a password or Firebase token alone. Every login path (local
signin, Firebase exchange, SSO callback) returns a short-lived
challenge token instead of a session token, and ``POST
/auth/2fa/challenge`` trades a valid code (or an unused backup code)
for the real session token. The Bearer-token check in deps.py also
refuses Firebase tokens from TOTP-enabled users, so the challenge
cannot be skipped by calling the API directly with the Firebase token.
"""

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

import pyotp
import segno
from jose import JWTError, jwt

from app.core.config import settings
from app.core.db import AnyDB, now_iso
from app.services import auth_service
from app.services.key_provider import get_key_provider

# TOTP scope for the key provider (Fernet-encrypted secrets at rest).
_TOTP_SCOPE = "totp"

# Challenge tokens live 10 minutes: long enough to type a code, short
# enough that a leaked one is useless fast.
CHALLENGE_TOKEN_MINUTES = 10

# Backup codes: 10 codes, 10 chars from an unambiguous alphabet
# (no 0/O, 1/I/l). About 50 bits of entropy each, hashed at rest.
BACKUP_CODE_COUNT = 10
_BACKUP_CODE_LENGTH = 10
_BACKUP_CODE_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"

# Wrong-code cap shared by login challenge, reauth, disable and
# backup regeneration: 5 failures lock verification for 15 minutes.
# Without it a 6-digit code could be guessed online without limit
# (the challenge endpoint has no other throttle).
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_MINUTES = 15


class TwoFactorError(Exception):
    """Base 2FA error (message is safe to show the user)."""

    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


def _encrypt_secret(secret: str) -> str:
    """Encrypt a TOTP secret for storage."""
    return get_key_provider().encrypt(_TOTP_SCOPE, secret)


def _decrypt_secret(ciphertext: str) -> str:
    """Decrypt a stored TOTP secret."""
    return get_key_provider().decrypt(_TOTP_SCOPE, ciphertext)


def _raw_user(db: AnyDB, user_id: str) -> dict | None:
    """The raw user doc (with secrets), or None."""
    return db.get(auth_service.USERS, str(user_id))


def _save_raw_user(db: AnyDB, user: dict) -> None:
    """Write a raw user doc back, keeping the password hash intact."""
    db.set(auth_service.USERS, user["id"], dict(user))


def _backup_code_hash(code: str) -> str:
    """SHA-256 of a backup code (normalized: lowercase, no spaces)."""
    return hashlib.sha256(code.strip().lower().encode()).hexdigest()


def _new_backup_codes() -> tuple[list[str], list[str]]:
    """Ten fresh backup codes and their hashes."""
    codes = [
        "".join(
            secrets.choice(_BACKUP_CODE_ALPHABET) for _ in range(_BACKUP_CODE_LENGTH)
        )
        for _ in range(BACKUP_CODE_COUNT)
    ]
    return codes, [_backup_code_hash(c) for c in codes]


def _totp_for_secret(secret: str) -> pyotp.TOTP:
    """TOTP object for a base32 secret (30s step, 6 digits)."""
    return pyotp.TOTP(secret)


def _otpauth_url(secret: str, email: str) -> str:
    """The otpauth:// URL authenticator apps scan."""
    return _totp_for_secret(secret).provisioning_uri(
        name=email, issuer_name="AgentOS Studio"
    )


def _qr_svg_data_uri(otpauth_url: str) -> str:
    """QR code for the otpauth URL as an inline SVG data URI."""
    qr = segno.make(otpauth_url, error="m")
    return qr.svg_data_uri(scale=5)


def is_enrolled(db: AnyDB, user_id: str) -> bool:
    """True when the user has a TOTP secret stored (setup started)."""
    user = _raw_user(db, user_id)
    return bool(user and (user.get("totp_secret") or user.get("totp_pending_secret")))


def is_enabled(db: AnyDB, user_id: str) -> bool:
    """True when the user finished setup and TOTP is on."""
    user = _raw_user(db, user_id)
    return bool(user and user.get("totp_enabled"))


def get_status(db: AnyDB, user_id: str) -> dict:
    """2FA status for the settings/profile UI (no secrets in it)."""
    user = _raw_user(db, user_id) or {}
    codes = user.get("totp_backup_codes") or []
    return {
        "enabled": bool(user.get("totp_enabled")),
        "enrolled": bool(user.get("totp_secret")),
        "backup_codes_remaining": len(codes),
    }


def start_setup(db: AnyDB, user_id: str) -> dict:
    """Begin (or restart) TOTP setup: new secret, QR code, otpauth URL.

    The new secret is stored as a *pending* secret: an account that
    already has TOTP on keeps working with the old secret until
    ``verify_setup`` confirms a code from the new authenticator, so a
    half-finished re-enrolment never locks the account or silently
    drops the second factor. Returns the secret and QR exactly once:
    the UI shows them now and never fetches them again.
    """
    user = _raw_user(db, user_id)
    if user is None:
        raise TwoFactorError("User not found.", status_code=404)
    secret = pyotp.random_base32()
    user["totp_pending_secret"] = _encrypt_secret(secret)
    _save_raw_user(db, user)
    otpauth_url = _otpauth_url(secret, user.get("email") or "user")
    return {
        "secret": secret,
        "otpauth_url": otpauth_url,
        "qr_svg_data_uri": _qr_svg_data_uri(otpauth_url),
    }


def verify_setup(db: AnyDB, user_id: str, code: str) -> list[str]:
    """Confirm a setup code from the authenticator and turn TOTP on.

    The pending secret becomes the live one; the old secret (if any)
    stops working. Returns ten backup codes (plaintext, show once):
    the only recovery path if the authenticator is lost. A wrong code
    leaves the previous state untouched.
    """
    user = _raw_user(db, user_id)
    if user is None:
        raise TwoFactorError("User not found.", status_code=404)
    # Only a pending secret can be confirmed. Falling back to the live
    # secret would let a replayed setup code mint fresh backup codes
    # for an account that already has TOTP on.
    ciphertext = user.get("totp_pending_secret")
    if not ciphertext:
        raise TwoFactorError(
            "Two-factor setup has not started. Scan the QR code first."
        )
    try:
        secret = _decrypt_secret(ciphertext)
    except Exception:
        raise TwoFactorError("Two-factor setup is broken. Start setup again.")
    if not _totp_for_secret(secret).verify((code or "").strip(), valid_window=1):
        raise TwoFactorError(
            "That code is not right. Check the authenticator and try again."
        )
    codes, hashes = _new_backup_codes()
    user["totp_secret"] = _encrypt_secret(secret)
    user["totp_pending_secret"] = None
    user["totp_enabled"] = True
    user["totp_backup_codes"] = hashes
    user["totp_enrolled_at"] = now_iso()
    # New secret, new replay/attempt state. The setup code itself is
    # not consumed as a time step, so signing in right after enrolment
    # with the code still on screen works once; every use after that
    # is single-use via _verify_user_code.
    user["totp_last_counter"] = None
    user["totp_failed_attempts"] = 0
    user["totp_locked_until"] = None
    _save_raw_user(db, user)
    return codes


def disable(db: AnyDB, user_id: str, code: str) -> None:
    """Turn TOTP off. Needs a current code (or an unused backup code)."""
    user = _raw_user(db, user_id)
    if user is None:
        raise TwoFactorError("User not found.", status_code=404)
    if not user.get("totp_enabled"):
        raise TwoFactorError("Two-factor authentication is not on for this account.")
    if not _verify_user_code(user, code):
        _save_raw_user(db, user)  # persist the failed-attempt count
        raise TwoFactorError(
            "That code is not right. Check the authenticator and try again."
        )
    user["totp_enabled"] = False
    user["totp_secret"] = None
    user["totp_pending_secret"] = None
    user["totp_backup_codes"] = []
    user["totp_enrolled_at"] = None
    user["totp_last_counter"] = None
    user["totp_failed_attempts"] = 0
    user["totp_locked_until"] = None
    _save_raw_user(db, user)


def regenerate_backup_codes(db: AnyDB, user_id: str, code: str = "") -> list[str]:
    """Replace all backup codes with ten fresh ones (old ones stop working).

    Requires a current TOTP or unused backup code: a stolen session
    alone must not mint fresh recovery codes.
    """
    user = _raw_user(db, user_id)
    if user is None:
        raise TwoFactorError("User not found.", status_code=404)
    if not user.get("totp_enabled"):
        raise TwoFactorError("Two-factor authentication is not on for this account.")
    if not _verify_user_code(user, code):
        _save_raw_user(db, user)  # persist the failed-attempt count
        raise TwoFactorError(
            "Type a current code from your authenticator app to make new backup codes."
        )
    codes, hashes = _new_backup_codes()
    user["totp_backup_codes"] = hashes
    _save_raw_user(db, user)
    return codes


def reset_for_user(db: AnyDB, user_id: str) -> None:
    """Admin reset: clear TOTP entirely so a locked-out user can sign in.

    Used by the superuser reset endpoint only. The user signs in with
    just their password afterwards and can re-enroll if they want.
    """
    user = _raw_user(db, user_id)
    if user is None:
        raise TwoFactorError("User not found.", status_code=404)
    user["totp_enabled"] = False
    user["totp_secret"] = None
    user["totp_pending_secret"] = None
    user["totp_backup_codes"] = []
    user["totp_enrolled_at"] = None
    user["totp_last_counter"] = None
    user["totp_failed_attempts"] = 0
    user["totp_locked_until"] = None
    _save_raw_user(db, user)


def _match_totp_counter(secret: str, code: str) -> int | None:
    """The TOTP time step ``code`` belongs to, or None.

    Accepts the previous, current and next step (clock skew), same
    window as ``valid_window=1`` before, but returns which step
    matched so the caller can refuse replays of a step already used.
    """
    totp = _totp_for_secret(secret)
    now = datetime.now(timezone.utc)
    counter = int(now.timestamp()) // totp.interval
    for offset in (0, -1, 1):
        at = datetime.fromtimestamp(
            (counter + offset) * totp.interval, tz=timezone.utc
        )
        if hmac.compare_digest(totp.at(at), code):
            return counter + offset
    return None


def _record_failure(user: dict) -> None:
    attempts = int(user.get("totp_failed_attempts") or 0) + 1
    user["totp_failed_attempts"] = attempts
    if attempts >= MAX_FAILED_ATTEMPTS:
        user["totp_locked_until"] = (
            datetime.now(timezone.utc) + timedelta(minutes=LOCKOUT_MINUTES)
        ).isoformat()


def _verify_user_code(user: dict, code: str) -> bool:
    """Check a TOTP code, else an unused backup code (consumed on use).

    Single-use and attempt-capped: a TOTP code from a time step that
    already verified once is refused, a backup code is removed on
    use, and 5 failures lock verification for 15 minutes. The caller
    saves the user doc afterwards in both outcomes: this helper
    mutates the doc in place (consumed code, last time step, failure
    count). A blank code never verifies.
    """
    code = (code or "").strip()
    if not code:
        return False
    locked_until = user.get("totp_locked_until")
    if locked_until:
        try:
            until = datetime.fromisoformat(str(locked_until).replace("Z", "+00:00"))
        except ValueError:
            until = None
        if until is not None and until > datetime.now(timezone.utc):
            return False
        user["totp_locked_until"] = None
        user["totp_failed_attempts"] = 0
    ciphertext = user.get("totp_secret")
    if ciphertext:
        try:
            secret = _decrypt_secret(ciphertext)
        except Exception:
            secret = None
        if secret:
            counter = _match_totp_counter(secret, code)
            if counter is not None:
                last = user.get("totp_last_counter")
                if last is not None and counter <= int(last):
                    _record_failure(user)  # replay of a spent code
                    return False
                user["totp_last_counter"] = counter
                user["totp_failed_attempts"] = 0
                return True
    # Backup codes: compare hashes in constant time, consume on match.
    hashes = list(user.get("totp_backup_codes") or [])
    digest = _backup_code_hash(code)
    for stored in hashes:
        if hmac.compare_digest(digest, stored):
            hashes.remove(stored)
            user["totp_backup_codes"] = hashes
            user["totp_failed_attempts"] = 0
            return True
    _record_failure(user)
    return False


def verify_challenge_code(db: AnyDB, user_id: str, code: str) -> bool:
    """Verify a login-challenge code (TOTP or backup code)."""
    user = _raw_user(db, user_id)
    if user is None:
        return False
    if not user.get("totp_enabled"):
        return False
    ok = _verify_user_code(user, code)
    # Save either way: success consumes the code/time step, failure
    # counts toward the lockout.
    _save_raw_user(db, user)
    return ok


# ─── Challenge tokens (login second step) ────────────────────────────


def create_challenge_token(user_id: str, setup_required: bool) -> str:
    """Short-lived JWT that proves step one of login passed.

    The login endpoints return this instead of a session token when
    2FA is needed. ``setup_required`` means the instance requires 2FA
    and this user has none enrolled yet: the challenge flow enrolls
    them first instead of asking for a code they do not have.
    """
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "exp": now + timedelta(minutes=CHALLENGE_TOKEN_MINUTES),
        "iat": now,
        "type": "2fa_challenge",
        "setup_required": bool(setup_required),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def verify_challenge_token(token: str) -> dict | None:
    """Decode a challenge token, or None when it is not one."""
    try:
        payload = jwt.decode(
            token, settings.SECRET_KEY, algorithms=[settings.JWT_ALGORITHM]
        )
    except JWTError:
        return None
    if payload.get("type") != "2fa_challenge":
        return None
    return payload


def login_2fa_decision(db: AnyDB, user: dict) -> dict | None:
    """What the second step of login looks like for this user, if any.

    Returns None when login can finish now. Otherwise
    ``{"required": True, "setup_required": bool}``: ``setup_required``
    is True only when the instance requires 2FA (``require_2fa``) and
    this user has not enrolled yet - the challenge flow then enrolls
    them instead of asking for a code.
    """
    from app.core import deployment

    user_id = str(user.get("id") or "")
    if is_enabled(db, user_id):
        return {"required": True, "setup_required": False}
    try:
        required = bool(deployment.effective_values(db).get("require_2fa", False))
    except Exception:
        required = False
    if required and not is_enrolled(db, user_id):
        return {"required": True, "setup_required": True}
    return None
