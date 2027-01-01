"""Auth service - user management over any storage backend.

Firebase Auth owns passwords in shared mode (never stored server-side).
Local email/password auth exists for Firebase-less installs (server mode
without a Firebase project): passwords are bcrypt-hashed and stored on
the user doc, and the API issues local JWTs. Users are auto-created on
first authenticated request, and the configured FIRST_SUPERUSER_EMAIL is
promoted to superuser automatically.

Email ownership rule, same on every path: an account is created,
linked to a provider, given an invite, or promoted to admin only for a
verified email. Firebase/SSO must carry a true ``email_verified``
claim (missing counts as unverified), and the provider subject
(Firebase uid, OIDC sub+issuer) binds to the account immutably: a
different subject for the same email is refused, never overwritten.
Without this, anyone could register an unverified account with
someone else's email and pre-claim their invite or the admin seat.
Local password accounts have no mail verification, so a plain local
signup is unverified: it cannot claim admin by email match or accept
an invite by id. The first account on an empty install and the
setup-token admin claim are operator-proved, so those are verified,
and a local invitee proves the email with the invite link token.
"""

from typing import Any

from app.core.collections import TEAM_INVITES, USERS
from app.core.config import settings
from app.core.db import AnyDB, AttrDict, now_iso
from app.core.security import hash_password, verify_password

#: Minimum local password length when the deployment has no stored value.
LOCAL_PASSWORD_MIN_LENGTH = 8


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


class EmailNotVerifiedError(AuthError):
    """The provider did not verify this email, so nothing is claimed."""

    def __init__(self):
        super().__init__(
            "Verify your email address first, then sign in again. "
            "Accounts, invites and admin access need a verified email.",
            status_code=403,
        )


class ProviderSubjectMismatchError(AuthError):
    """This email or provider subject is already bound elsewhere."""

    def __init__(self, message: str):
        super().__init__(message, status_code=403)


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


def _claim_verified(value: Any) -> bool:
    """True only for an explicit verified claim.

    Missing, null, false, or anything unrecognized is unverified.
    Some IdPs send the string "true", so that one spelling counts;
    a truthy accident never does.
    """
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes")
    return False


#: Public name for callers that pre-check a claim (admin setup).
claim_verified = _claim_verified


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
    # Secrets must never leave the server: strip the password hash and
    # the TOTP secret / backup-code hashes from every user dict handed
    # to an API schema, including local-auth users.
    user.pop("password_hash", None)
    user.pop("totp_secret", None)
    user.pop("totp_pending_secret", None)
    user.pop("totp_backup_codes", None)
    user.pop("totp_last_counter", None)
    user.pop("totp_failed_attempts", None)
    user.pop("totp_locked_until", None)
    user.setdefault("totp_enabled", False)
    user["full_name"] = _clean_str(user.get("full_name"))
    user["avatar_url"] = _clean_str(user.get("avatar_url"))
    user["username"] = (
        _clean_str(user.get("username"))
        or user.get("email", "").split("@")[0]
        or "user"
    )
    # Legacy docs may be missing these keys entirely - the schema needs them
    # present (even as null) or validation fails with "field required".
    # A stored None or empty string is the same as missing: setdefault
    # would leave it, and the profile would show "Joined -" forever.
    user.setdefault("last_login_at", None)
    if not user.get("created_at"):
        user["created_at"] = now_iso()
    user.setdefault("updated_at", None)
    return user


def get_user_by_id(db: AnyDB, user_id: str) -> dict | None:
    """Get a user by their UUID (as stored in Firestore)."""
    user = db.get(USERS, str(user_id))
    if user is None or user.get("deleted_at"):
        return None
    return normalize_user(user)


def get_user_by_email(db: AnyDB, email: str) -> dict | None:
    """Get a non-deleted user by email."""
    for row in db.query(USERS, "email", email):
        if not row.get("deleted_at"):
            return normalize_user(row)
    return None


def get_user_by_username(db: AnyDB, username: str) -> dict | None:
    """Get a non-deleted user by username."""
    for row in db.query(USERS, "username", username):
        if not row.get("deleted_at"):
            return row
    return None


def _unique_username(db: AnyDB, base: str) -> str:
    """Return a username that doesn't collide with an existing user."""
    import re

    # UserResponse.username only allows [a-zA-Z0-9_-] - emails often contain
    # dots or other chars, so sanitize the base first.
    base = re.sub(r"[^a-zA-Z0-9_-]", "_", base)
    candidate = base[:64] or "user"
    counter = 1
    while get_user_by_username(db, candidate) is not None:
        suffix = f"_{counter}"
        candidate = f"{base[: 64 - len(suffix)]}{suffix}"
        counter += 1
    return candidate


def has_pending_invite(db: AnyDB, email: str) -> bool:
    """True when a live workspace invite is addressed to this email.

    An invite is the operator-approved way in while public
    registration is closed, so a pending, unexpired invite bypasses
    the closed-registration gate for that exact email. Expired,
    accepted or declined invites do not.
    """
    email = (email or "").strip().lower()
    if not email:
        return False
    for row in db.query(TEAM_INVITES, "email", email):
        if row.get("status") != "pending":
            continue
        expires_at = row.get("expires_at")
        if expires_at and str(expires_at) <= now_iso():
            continue
        return True
    return False


class RegistrationClosedError(ValueError):
    """Raised when a brand-new user signs in while registration is closed.

    The API translates this to 401 (not a 500): the operator closed
    sign-ups, the visitor is not at fault. Existing users are never
    affected - only account creation is gated.
    """


def get_or_create_user_from_firebase(db: AnyDB, fb: dict, signup_ip: str | None = None) -> dict:
    """Find a user by Firebase email (or create them) and refresh login info.

    ``fb`` is the decoded Firebase ID token payload: ``uid``, ``email``,
    ``name``, ``picture``. Returns the Firestore user document dict.

    First-admin promotion: besides ``FIRST_SUPERUSER_EMAIL``, the email
    nominated as admin by first-run setup (/setup) is promoted to
    superuser on first sign-in - Firebase owns the account, so the setup
    can only nominate, and the promotion lands when that email signs in.
    """
    email = (fb.get("email") or "").strip().lower()
    if not email or "@" not in email:
        raise AuthError(
            "Your sign-in did not include an email address, so no account "
            "can be created.",
            status_code=403,
        )
    full_name = fb.get("name") or email.split("@")[0]
    return _get_or_create_external_user(
        db,
        email=email,
        full_name=full_name,
        avatar_url=fb.get("picture"),
        is_verified=_claim_verified(fb.get("email_verified")),
        provider_field="firebase_uid",
        provider_value=fb.get("uid"),
        provider_label="Firebase",
        signup_ip=signup_ip,
        signup_method="google",
    )


def get_or_create_user_from_sso(db: AnyDB, sso: dict, signup_ip: str | None = None) -> dict:
    """Find a user by SSO email (or create them) and refresh login info.

    ``sso`` is the verified OIDC claim set: ``email``, ``name``,
    ``picture``, ``email_verified``, ``sub`` (the IdP subject) and
    ``issuer``. The OIDC subject and issuer are stored on the user doc,
    so a later login with the same IdP links the same account, and an
    existing local/Firebase account with the same email is reused, not
    duplicated. Same registration rule as Firebase: registration must
    be open, or the email is the nominated admin.
    """
    email = (sso.get("email") or "").strip().lower()
    full_name = sso.get("name") or email.split("@")[0]
    return _get_or_create_external_user(
        db,
        email=email,
        full_name=full_name,
        avatar_url=sso.get("picture"),
        # Missing email_verified means unverified, never assumed true.
        is_verified=_claim_verified(sso.get("email_verified")),
        provider_field="oidc_sub",
        provider_value=sso.get("sub"),
        provider_label="SSO",
        extra_fields={"oidc_issuer": sso.get("issuer")},
        signup_ip=signup_ip,
        signup_method="sso",
    )


def _get_or_create_external_user(
    db: AnyDB,
    *,
    email: str,
    full_name: str,
    avatar_url: str | None,
    is_verified: bool,
    provider_field: str,
    provider_value: Any,
    provider_label: str,
    extra_fields: dict | None = None,
    signup_ip: str | None = None,
    signup_method: str = "",
) -> dict:
    """Shared Firebase/SSO login: find by email or create, refresh profile.

    The email must be verified by the provider before anything is
    created, linked, or promoted: an unverified claim proves nothing
    about who owns the address, so it cannot pre-claim an account, an
    invite, or the admin seat. The provider subject binds immutably:
    once stored, a different subject for the same email (or the same
    subject arriving with a different email) is refused, never
    overwritten. First-admin promotion (``FIRST_SUPERUSER_EMAIL`` or
    the setup-nominated admin) lands only on this verified path.
    """
    from app.core import deployment

    email = (email or "").strip().lower()
    subject = str(provider_value or "").strip()
    if not subject:
        raise AuthError(
            f"Your {provider_label} sign-in did not include a stable "
            "account id, so no account can be created.",
            status_code=403,
        )
    if not is_verified:
        raise EmailNotVerifiedError()

    admin_email = deployment.get_admin_email(db)
    is_superuser = bool(
        settings.FIRST_SUPERUSER_EMAIL
        and email == settings.FIRST_SUPERUSER_EMAIL.lower()
    ) or bool(admin_email and email == admin_email.lower())

    # The subject is the identity. If it is already bound to an account
    # under a different email, this is an email change or a mix-up at
    # the provider: refuse instead of minting a second account or
    # moving the binding. OIDC subjects are only unique per issuer.
    issuer = (extra_fields or {}).get("oidc_issuer")
    for row in db.query(USERS, provider_field, subject):
        if row.get("deleted_at"):
            continue
        if provider_field == "oidc_sub" and issuer and row.get("oidc_issuer"):
            if str(row.get("oidc_issuer")) != str(issuer):
                continue
        if (row.get("email") or "").strip().lower() != email:
            raise ProviderSubjectMismatchError(
                f"This {provider_label} account is already linked to a "
                "different email address. Sign in with that email, or ask "
                "the operator to relink the account."
            )

    user = get_user_by_email(db, email)
    if user is not None:
        bound = str(user.get(provider_field) or "").strip()
        if bound and bound != subject:
            raise ProviderSubjectMismatchError(
                f"This email is already linked to a different "
                f"{provider_label} account. Sign in with the original "
                "account, or ask the operator to relink it."
            )
        if (
            provider_field == "oidc_sub"
            and bound
            and issuer
            and user.get("oidc_issuer")
            and str(user.get("oidc_issuer")) != str(issuer)
        ):
            raise ProviderSubjectMismatchError(
                "This email is already linked to a different SSO "
                "provider. Sign in with the original provider, or ask "
                "the operator to relink it."
            )
        if not bound and not user.get("is_verified"):
            # Linking a verified identity onto an unverified account
            # that already holds credentials (a local password or
            # another provider) would hand the verified owner an
            # account someone else may still hold keys to, and hand
            # that someone a verified account. Refuse; the operator
            # deletes the pre-claimed row and the owner signs in fresh.
            raw = db.get(USERS, user["id"]) or {}
            other_credential = bool(
                raw.get("password_hash")
                or raw.get("firebase_uid")
                or raw.get("oidc_sub")
            )
            if other_credential:
                raise ProviderSubjectMismatchError(
                    "An unverified account already exists for this email "
                    "and cannot be linked automatically. Ask the operator "
                    "to remove it, then sign in again."
                )
        # Refresh profile details and login bookkeeping. Google sign-in
        # supplies name/picture in the token claims - always adopt them when
        # the stored value is missing/placeholder ("None"), and keep a
        # user-set custom avatar/full name otherwise.
        updates: dict[str, Any] = {"last_login_at": now_iso()}
        # Backfill a missing join date once so it sticks: normalize_user
        # fills it in memory on every login, but the stored doc never got
        # one, so the profile kept showing "Joined -" for older accounts.
        if not user.get("created_at"):
            updates["created_at"] = now_iso()
        if avatar_url and not user.get("avatar_url"):
            updates["avatar_url"] = avatar_url
        if full_name and not user.get("full_name"):
            updates["full_name"] = full_name
        # The claim is verified (checked above), so the account is too.
        updates["is_verified"] = True
        # Admin promotion is idempotent on the verified path - re-apply
        # on every login so legacy accounts get promoted once verified.
        updates["is_superuser"] = is_superuser or bool(user.get("is_superuser"))
        updates[provider_field] = subject
        if extra_fields:
            updates.update(extra_fields)
        user.update(updates)
        _preserve_password_hash(db, user)
        db.set(USERS, user["id"], user)
        return normalize_user(user)

    # New account: registration must be open on this deployment. The
    # default is closed; the operator opens it from first-run setup or
    # the Admin UI. Checked only on creation, so closing registration
    # never locks out an existing user. The verified admin email and a
    # pending invite for this verified email are always allowed in.
    bypass = email == (admin_email or "").lower() or has_pending_invite(db, email)
    if deployment.is_hosted_mode(db) and not bypass:
        # Hosted demo: the signup switch, daily cap, disposable and
        # velocity rules decide, not the generic registration flag.
        from app.services import hosted_service

        try:
            hosted_service.check_signup_allowed(db, email, signup_ip)
        except hosted_service.HostedError as exc:
            raise RegistrationClosedError(exc.message) from exc
    elif not deployment.is_registration_open(db) and not bypass:
        raise RegistrationClosedError(
            "Registration is closed on this deployment. Ask the operator for an invite."
        )

    username = _unique_username(db, email.split("@")[0] or "user")
    user = AttrDict(
        {
            "id": _new_user_id(db),
            "email": email,
            "username": username,
            "full_name": _clean_str(full_name),
            "avatar_url": _clean_str(avatar_url),
            "is_active": True,
            "is_superuser": is_superuser,
            "is_verified": True,
            "last_login_at": now_iso(),
            "failed_login_attempts": 0,
            provider_field: subject,
            **(extra_fields or {}),
        }
    )
    db.add(USERS, user)
    if deployment.is_hosted_mode(db) and not bypass:
        from app.services import hosted_service

        hosted_service.record_signup(db, user, signup_ip, signup_method or "external")
    return normalize_user(user)


def _local_password_min_length(db: AnyDB) -> int:
    """Minimum local password length: stored setting wins, else 8."""
    try:
        from app.core import deployment

        value = deployment.effective_values(db).get("password_min_length")
        if value:
            return max(4, int(value))
    except Exception:
        pass
    return LOCAL_PASSWORD_MIN_LENGTH


def validate_local_password(db: AnyDB, password: str) -> None:
    """Reject a local password that is too short (stored setting wins)."""
    if len(password or "") < _local_password_min_length(db):
        raise AuthError(
            f"Password must be at least {_local_password_min_length(db)} characters."
        )


def create_local_user(
    db: AnyDB,
    email: str,
    password: str,
    full_name: str | None = None,
    *,
    operator_claimed: bool = False,
    signup_ip: str | None = None,
) -> dict:
    """Create a user with a local (bcrypt) password - Firebase-less auth.

    The first account on an empty install becomes superuser (the
    first-user-is-admin pattern Open WebUI and Dify use), which is what
    bootstraps a Firebase-less server: there is no admin to invite yet.
    After that, registration follows the same closed-by-default rule as
    Firebase signups, with a pending invite as the way in.

    A local signup proves nothing about email ownership (there is no
    mail verification on this path), so it starts unverified and an
    email match alone never grants admin: signing up with the
    nominated admin address must not claim the admin seat. Only the
    first account and ``operator_claimed`` (the setup-token admin
    claim in /admin/setup) are verified and superuser. An unverified
    local account verifies later by accepting its invite link token
    or linking a verified Firebase/SSO identity.
    """
    from app.core import deployment

    email = (email or "").strip().lower()
    if "@" not in email:
        raise AuthError("Enter a valid email address.")
    if get_user_by_email(db, email) is not None:
        raise UserAlreadyExistsError("An account with this email already exists.")
    validate_local_password(db, password)

    is_first_user = db.count(USERS) == 0
    # First-account bootstrap is only for a fresh install that still
    # needs its operator. It must never fire on a public demo or after
    # setup already completed (headless AGENTOS_ADMIN_EMAIL bootstrap):
    # on an ephemeral database every restart empties the user table, so
    # an unconditional first-user rule would hand superuser to the
    # first visitor after each restart despite closed registration.
    bootstrap_allowed = bool(
        is_first_user
        and not operator_claimed
        and not deployment.is_hosted_mode(db)
        and not deployment.is_setup_completed(db)
    )
    if not bootstrap_allowed and not operator_claimed:
        if deployment.is_hosted_mode(db) and not has_pending_invite(db, email):
            from app.services import hosted_service

            try:
                hosted_service.check_signup_allowed(db, email, signup_ip)
            except hosted_service.HostedError as exc:
                raise RegistrationClosedError(exc.message) from exc
        elif (
            not deployment.is_registration_open(db)
            and not has_pending_invite(db, email)
        ):
            raise RegistrationClosedError(
                "Registration is closed on this deployment. Ask the operator for an invite."
            )

    # Admin only where ownership is proved: first-account bootstrap or
    # the operator's setup-token claim. Never by email match alone.
    is_superuser = bool(bootstrap_allowed or operator_claimed)
    is_verified = bool(bootstrap_allowed or operator_claimed)
    username = _unique_username(db, email.split("@")[0] or "user")
    user = AttrDict(
        {
            "id": _new_user_id(db),
            "email": email,
            "username": username,
            "full_name": _clean_str(full_name) or email.split("@")[0],
            "avatar_url": None,
            "is_active": True,
            "is_superuser": is_superuser,
            "is_verified": is_verified,
            "last_login_at": now_iso(),
            "failed_login_attempts": 0,
            "firebase_uid": None,
            "password_hash": hash_password(password),
        }
    )
    db.add(USERS, user)
    if (
        deployment.is_hosted_mode(db)
        and not bootstrap_allowed
        and not operator_claimed
    ):
        from app.services import hosted_service

        hosted_service.record_signup(db, user, signup_ip, "email")
    if bootstrap_allowed:
        # Bootstrap complete: a Firebase-less install now has its admin,
        # so first-run setup is done even if the wizard never ran.
        try:
            deployment.mark_setup_completed(db)
        except Exception:
            pass
    return normalize_user(user)


def authenticate_local_user(db: AnyDB, email: str, password: str) -> dict:
    """Check an email/password against the stored bcrypt hash."""
    email = (email or "").strip().lower()
    user = get_user_by_email(db, email)
    if user is None:
        raise InvalidCredentialsError()
    stored = db.get(USERS, user["id"])
    password_hash = (stored or {}).get("password_hash") if stored else None
    if not password_hash or not verify_password(password or "", password_hash):
        raise InvalidCredentialsError()
    if not user.get("is_active"):
        raise AuthError("This account has been deactivated.", status_code=403)
    # Write back the raw stored doc (which still holds the hash), not the
    # normalized user: normalize_user strips password_hash, and saving
    # that dict would wipe the password.
    stored["last_login_at"] = now_iso()
    db.set(USERS, user["id"], dict(stored))
    return normalize_user(user)


def _preserve_password_hash(db: AnyDB, user: dict) -> None:
    """Re-attach stored secrets before a normalized user is saved.

    normalize_user strips password_hash, the TOTP secret and the
    backup-code hashes so they never leave the server; any code path
    that reads a user and writes it back must restore them first, or
    the account loses its password / second factor.
    """
    raw = db.get(USERS, user["id"])
    if raw:
        if raw.get("password_hash"):
            user["password_hash"] = raw["password_hash"]
        if raw.get("totp_secret"):
            user["totp_secret"] = raw["totp_secret"]
        if raw.get("totp_pending_secret"):
            user["totp_pending_secret"] = raw["totp_pending_secret"]
        if raw.get("totp_backup_codes") is not None:
            user["totp_backup_codes"] = raw["totp_backup_codes"]
        # Replay/lockout state must survive a normalized-user write
        # back too, or the next login would reset both.
        for field in ("totp_last_counter", "totp_failed_attempts", "totp_locked_until"):
            if raw.get(field) is not None:
                user[field] = raw[field]


def _new_user_id(db: AnyDB) -> str:
    """Generate an unused UUID string for a user document."""
    import uuid

    while True:
        candidate = str(uuid.uuid4())
        if db.get(USERS, candidate) is None:
            return candidate


class EmailChangeNotAllowedError(AuthError):
    """Profile updates cannot change the account email."""

    def __init__(self):
        super().__init__(
            "Email cannot be changed from profile settings. "
            "Sign in with the new email through your identity provider, "
            "or ask an admin.",
            status_code=400,
        )


def update_user(db: AnyDB, user_id: str, updates: dict) -> dict | None:
    """Apply partial profile updates to a user document.

    Only display fields are writable here. Email is identity, not
    profile: an unverified email change would let an account claim
    invites and admin seats addressed to someone else, so a
    different email is refused and the same email is a no-op.
    Privilege flags are never writable through this path.
    """
    user = get_user_by_id(db, user_id)
    if user is None:
        return None
    updates = dict(updates or {})
    if "email" in updates:
        new_email = str(updates.pop("email") or "").strip().lower()
        if new_email and new_email != str(user.get("email") or "").strip().lower():
            raise EmailChangeNotAllowedError()
    updates = {
        k: v for k, v in updates.items()
        if k in ("full_name", "avatar_url", "username")
    }
    # Never let an empty string or the literal "None" overwrite a real value.
    for field in ("full_name", "avatar_url", "username"):
        if field in updates:
            updates[field] = _clean_str(updates[field])
    user.update(updates)
    _preserve_password_hash(db, user)
    db.set(USERS, user["id"], user)
    return normalize_user(user)


def list_users(db: AnyDB, page: int = 1, page_size: int = 50) -> tuple[list[dict], int]:
    """List non-deleted users (superuser only), newest first."""
    rows = [r for r in db.query(USERS) if not r.get("deleted_at")]
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    total = len(rows)
    start = (page - 1) * page_size
    return rows[start : start + page_size], total


def soft_delete_user(db: AnyDB, user_id: str) -> dict | None:
    """Soft-delete a user (deleted_at + is_active=False)."""
    user = get_user_by_id(db, user_id)
    if user is None:
        return None
    user["deleted_at"] = now_iso()
    user["is_active"] = False
    _preserve_password_hash(db, user)
    db.set(USERS, user["id"], user)
    return user
