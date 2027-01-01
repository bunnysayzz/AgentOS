"""Admin + first-run setup API - deployment configuration.

The operator picks the deployment posture in env vars, the YAML config
file, or here (Admin UI / first-run setup). This router exposes:

- ``GET /admin/setup/status`` (public): whether first-run setup is
  required/available, plus the public flags the login/register pages
  need (registration open, guest/demo on, gallery public).
- ``POST /admin/setup`` (public while setup is incomplete, setup-token
  gated): choose the mode, nominate the admin email, pick the toggles.
  Firebase owns the account, so without an ID token the setup only
  nominates: the admin is promoted to superuser on first sign-in of
  that email. With a Firebase ID token for that email, admin is claimed
  immediately.
- ``GET /admin/settings`` (superuser): every setting with its value and
  source (env / file / saved / default) and whether it is locked, plus
  the mode, setup state and recent audit entries.
- ``PATCH /admin/settings`` (superuser): save admin-chosen settings.
  Keys locked by env or config file are refused with a 400 naming them.
- ``GET /admin/settings/export`` (superuser): the effective config with
  secrets redacted, for debugging "my env change did nothing".
"""

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.api.deps import require_superuser
from app.core import deployment, setup_token
from app.core.collections import ADMIN_AUDIT
from app.core.config import settings
from app.core.database import get_db
from app.core.firebase import verify_firebase_token
from app.core.rows import UserRow
from app.core.rate_limit import check_scoped_limit
from app.services import auth_service, email_service, object_storage, update_check

router = APIRouter(prefix="/admin", tags=["Admin"])



def _any_superuser(db) -> bool:
    """True when at least one superuser doc exists (setup is done)."""
    try:
        rows = db.query(auth_service.USERS)
    except Exception:
        return False
    return any(bool(r.get("is_superuser")) for r in rows)


def _audit(db, action: str, actor: str, detail: dict) -> None:
    """Best-effort audit entry for an admin action (never breaks the call)."""
    try:
        from app.core.db import stamp

        db.add(
            ADMIN_AUDIT,
            stamp(
                {
                    "action": action,
                    "actor": actor,
                    "detail": detail,
                }
            ),
        )
    except Exception:
        pass


class SetupSettings(BaseModel):
    guest_enabled: bool | None = None
    demo_enabled: bool | None = None
    registration_open: bool | None = None
    gallery_public: bool | None = None
    default_provider: str | None = None
    default_model: str | None = None
    demo_budget_monthly_usd: float | None = None
    demo_budget_daily_usd: float | None = None
    guest_chat_per_minute: int | None = None
    guest_chat_per_hour: int | None = None
    password_min_length: int | None = None
    session_timeout_hours: int | None = None
    max_sessions_per_user: int | None = None
    allow_user_provider_keys: bool | None = None
    artifact_max_size_mb: int | None = None
    telemetry_retention_days: int | None = None
    audit_retention_days: int | None = None
    instance_name: str | None = None
    instance_tagline: str | None = None
    demo_reset_enabled: bool | None = None
    sso_enabled: bool | None = None
    sso_issuer_url: str | None = None
    sso_client_id: str | None = None
    sso_scopes: str | None = None
    sso_display_name: str | None = None
    require_2fa: bool | None = None


class SetupRequest(BaseModel):
    admin_email: str = Field(..., min_length=3, max_length=254)
    admin_name: str | None = None
    # Mode chosen in the wizard: local | server | demo. Pre-selected from
    # AGENTOS_MODE env when set; stored in the DB as instance.mode.
    mode: str | None = None
    settings: SetupSettings = SetupSettings()
    # Setup token (Grist boot-key / Dify INIT_PASSWORD pattern). Required
    # unless headless bootstrap already completed setup.
    setup_token: str | None = None
    # Optional Firebase ID token for the admin email: when present and
    # valid, the admin is promoted immediately instead of on first sign-in.
    id_token: str | None = None
    # Optional local admin password (Firebase-less installs): when present
    # and local auth is enabled, the admin account is created with this
    # password and claimed immediately instead of via a Firebase sign-in.
    admin_password: str | None = None


class StoragePatch(BaseModel):
    """Admin-chosen object storage. Non-secret fields are stored in the
    deployment doc; ``secret`` (the S3 secret key) is stored encrypted
    and never returned. Omit a field to leave it unchanged; send an empty
    string to clear a saved value back to its default."""

    provider: str | None = None
    endpoint_url: str | None = None
    bucket: str | None = None
    region: str | None = None
    access_key_id: str | None = None
    addressing_style: str | None = None
    key_prefix: str | None = None
    secret: str | None = None


class EmailPatch(BaseModel):
    """Admin chosen email settings. The password is write only: send a
    new one to replace it, leave it out or blank to keep the saved one,
    or set clear_password to remove it. It is never returned."""

    provider: str | None = None
    host: str | None = None
    port: int | None = None
    username: str | None = None
    password: str | None = None
    clear_password: bool | None = None
    from_name: str | None = None
    from_address: str | None = None
    tls_mode: str | None = None
    public_url: str | None = None
    enabled: bool | None = None


class EmailTestRequest(BaseModel):
    """Test email. Form values are optional: when present the test uses
    the unsaved form, so the admin can fix errors before saving. A blank
    password keeps the saved one."""

    to: str | None = None
    provider: str | None = None
    host: str | None = None
    port: int | None = None
    username: str | None = None
    password: str | None = None
    clear_password: bool | None = None
    from_name: str | None = None
    from_address: str | None = None
    tls_mode: str | None = None
    public_url: str | None = None


class EmailCopyLinkRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    purpose: str = Field(..., pattern="^(verify|reset)$")


class DeploymentPatch(BaseModel):
    guest_enabled: bool | None = None
    demo_enabled: bool | None = None
    registration_open: bool | None = None
    gallery_public: bool | None = None
    default_provider: str | None = None
    default_model: str | None = None
    demo_budget_monthly_usd: float | None = None
    demo_budget_daily_usd: float | None = None
    guest_chat_per_minute: int | None = None
    guest_chat_per_hour: int | None = None
    password_min_length: int | None = None
    session_timeout_hours: int | None = None
    max_sessions_per_user: int | None = None
    allow_user_provider_keys: bool | None = None
    artifact_max_size_mb: int | None = None
    telemetry_retention_days: int | None = None
    audit_retention_days: int | None = None
    instance_name: str | None = None
    instance_tagline: str | None = None
    demo_reset_enabled: bool | None = None
    sso_enabled: bool | None = None
    sso_issuer_url: str | None = None
    sso_client_id: str | None = None
    sso_scopes: str | None = None
    sso_display_name: str | None = None
    require_2fa: bool | None = None


def _public_flags(db) -> dict:
    values = deployment.effective_values(db)
    # Hosted free tier flags, demo/hosted mode only. Outside it
    # hosted_mode is false and registration follows the normal
    # setting, unchanged. Inside it the signup switch is what opens
    # registration, so the login page shows Create account exactly
    # when signup would succeed.
    hosted_mode = deployment.is_hosted_mode(db)
    hosted_signup_open = False
    hosted_waitlist_open = False
    if hosted_mode:
        from app.services import hosted_caps

        caps = hosted_caps.get_caps(db)
        hosted_signup_open = hosted_caps.signup_active(caps, db)
        hosted_waitlist_open = bool(caps["switches"].get("waitlist_enabled"))
    return {
        "hosted_mode": hosted_mode,
        "hosted_signup_open": hosted_signup_open,
        "hosted_waitlist_open": hosted_waitlist_open,
        "turnstile_site_key": (
            (settings.AGENTOS_TURNSTILE_SITE_KEY or "").strip()
            if hosted_mode
            else ""
        ),
        "mode": deployment.effective_mode(db),
        "auth_mode": settings.effective_auth_mode,
        "storage_backend": settings.effective_storage_backend,
        "local_auth_available": settings.local_auth_enabled,
        "firebase_configured": settings.firebase_configured,
        "registration_open": hosted_signup_open if hosted_mode else values["registration_open"],
        "guest_enabled": values["guest_enabled"],
        "demo_enabled": values["demo_enabled"],
        "gallery_public": values["gallery_public"],
        "default_provider": values["default_provider"],
        "default_model": values["default_model"],
        "password_min_length": values["password_min_length"],
        "session_timeout_hours": values["session_timeout_hours"],
        "max_sessions_per_user": values["max_sessions_per_user"],
        "instance_name": values["instance_name"],
        "instance_tagline": values["instance_tagline"],
        "sso_enabled": values["sso_enabled"],
        "sso_configured": _sso_configured(db, values),
        "require_2fa": values["require_2fa"],
        # Can this instance send mail right now (Settings, Email or a
        # complete SMTP env set, and not the guest demo)? The login,
        # register, forgot password and verify pages key their honest
        # states off this one flag.
        "email_enabled": email_service.email_enabled(db),
    }


def _sso_configured(db, values: dict) -> bool:
    """True when SSO could actually log someone in right now.

    Same rule as the auth layer: enabled, with an issuer, a client id
    and a client secret (env-only). The login page uses this flag.
    """
    from app.services import sso as sso_service

    try:
        return bool(sso_service.get_sso_config(db)["configured"])
    except Exception:
        return False


@router.get("/setup/status")
async def setup_status(db=Depends(get_db)):
    """Public: is first-run setup required, and what is the posture?"""
    if settings.is_local_mode:
        return {
            **_public_flags(db),
            "setup_required": False,
            "setup_available": False,
            "setup_completed": True,
        }
    completed = deployment.is_setup_completed(db)
    required = settings.effective_auth_mode == "first-admin" and not completed
    return {
        **_public_flags(db),
        "setup_required": required,
        "setup_available": not completed,
        "setup_completed": completed,
        "setup_token_required": not completed,
    }


@router.post("/setup", status_code=201)
async def run_setup(
    body: SetupRequest,
    request: Request,
    x_setup_token: str | None = Header(None, alias="X-Setup-Token"),
    db=Depends(get_db),
):
    """First-run setup: choose the mode, nominate the admin, pick toggles.

    Only while setup is incomplete, and only with the setup token (from
    the startup logs, or AGENTOS_SETUP_TOKEN / AGENTOS_INIT_PASSWORD).
    After setup this answers 403 - setup is a once-per-install step;
    later changes go through the Admin UI. In local mode there is no
    setup (no login at all).
    """
    if settings.is_local_mode:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Local mode has no accounts and no setup.",
        )
    if deployment.is_setup_completed(db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Setup is already complete. Use the Admin UI to change deployment settings.",
        )
    token = body.setup_token or x_setup_token
    if not setup_token.check_setup_token(token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Setup is locked: pass the setup token from the server startup "
                "logs (or set AGENTOS_SETUP_TOKEN / AGENTOS_INIT_PASSWORD)."
            ),
        )
    admin_email = body.admin_email.strip().lower()
    if "@" not in admin_email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="admin_email must be an email address.",
        )
    mode = (body.mode or "").strip().lower()
    if mode and mode not in deployment.VALID_MODES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown mode {mode!r}: use 'local', 'server' or 'demo'.",
        )

    # Verify the ID token BEFORE saving anything: a bad token must fail
    # setup instead of marking it complete with no admin claimed.
    claims = None
    if body.id_token:
        try:
            claims = verify_firebase_token(body.id_token)
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="id_token is invalid or expired.",
            )
        if (claims.get("email") or "").lower() != admin_email:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="id_token is for a different email than admin_email.",
            )
        # Admin claim needs a verified email, checked before anything
        # is saved: an unverified token for the admin address proves
        # nothing about who owns it.
        if not auth_service.claim_verified(claims.get("email_verified")):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "Verify the admin email address first, then run setup "
                    "again. Admin access needs a verified email."
                ),
            )
        existing = auth_service.get_user_by_email(db, admin_email)
        bound_uid = str((existing or {}).get("firebase_uid") or "")
        if bound_uid and bound_uid != str(claims.get("uid") or ""):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "This email is already linked to a different Firebase "
                    "account. Sign in with the original account."
                ),
            )
        for row in db.query(auth_service.USERS, "firebase_uid", claims.get("uid")):
            if (row.get("email") or "").strip().lower() != admin_email:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=(
                        "This Firebase account is already linked to a "
                        "different email address. Sign in with that email."
                    ),
                )

    # Same rule for a local admin password: validate it BEFORE saving
    # anything, so a bad password cannot complete setup with no admin.
    if body.admin_password:
        if not settings.local_auth_enabled:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Local admin password needs local auth: it is only "
                    "available when no Firebase project is configured or "
                    "the install runs first-admin (server) mode."
                ),
            )
        try:
            auth_service.validate_local_password(db, body.admin_password)
        except auth_service.AuthError as e:
            raise HTTPException(status_code=e.status_code, detail=e.message)

    # Save the chosen toggles (keys locked by env/file are skipped, not
    # fatal: the operator chose those in env/file already).
    chosen = {k: v for k, v in body.settings.model_dump().items() if v is not None}
    locked = [
        k
        for k in chosen
        if deployment._env_value(k) is not None or k in deployment.load_config_file()
    ]
    for key in locked:
        chosen.pop(key, None)
    stored = deployment.raw_stored_doc(db)
    stored.update({k: deployment._coerce(k, v) for k, v in chosen.items()})
    stored["admin_email"] = admin_email
    if body.admin_name:
        stored["admin_name"] = body.admin_name.strip()
    if mode:
        stored["mode"] = mode
    db.set(deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID, stored)
    deployment.mark_setup_completed(db)
    _audit(
        db,
        "setup.completed",
        admin_email,
        {"mode": mode or deployment.effective_mode(db)},
    )

    claimed = False
    if claims is not None:
        user = auth_service.get_or_create_user_from_firebase(db, claims)
        if not user.get("is_superuser"):
            user["is_superuser"] = True
            auth_service._preserve_password_hash(db, user)
            db.set(auth_service.USERS, user["id"], dict(user))
        claimed = True
    if body.admin_password:
        try:
            # Setup-token gated, so this claim is operator-proved:
            # verified and superuser, unlike a plain local signup.
            auth_service.create_local_user(
                db,
                admin_email,
                body.admin_password,
                full_name=body.admin_name,
                operator_claimed=True,
            )
        except auth_service.UserAlreadyExistsError:
            # The admin account already exists (headless bootstrap, or a
            # Firebase signup with the same email): the password must match,
            # then the account is promoted and claimed.
            try:
                user = auth_service.authenticate_local_user(
                    db, admin_email, body.admin_password
                )
            except auth_service.InvalidCredentialsError:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="admin_password does not match the existing admin account.",
                )
            # Setup token plus the account password is the claim proof.
            if not user.get("is_superuser") or not user.get("is_verified"):
                user["is_superuser"] = True
                user["is_verified"] = True
                auth_service._preserve_password_hash(db, user)
                db.set(auth_service.USERS, user["id"], dict(user))
        claimed = True

    return {
        "admin_email": admin_email,
        "mode": mode or deployment.effective_mode(db),
        "claimed": claimed,
        "message": (
            "Setup complete. Admin claimed."
            if claimed
            else "Setup complete. Sign in with the admin email to claim admin."
        ),
        "locked_keys_skipped": sorted(locked),
    }


@router.get("/settings")
async def get_settings(
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Superuser: every deployment setting with value, source, locked flag."""
    resolved = deployment.get_effective_settings(db)
    file_values = deployment.load_config_file()
    out = {}
    for key, info in resolved.items():
        out[key] = {
            "value": info["value"],
            "source": info["source"],
            "locked": deployment._env_value(key) is not None or key in file_values,
            "restart_required": False,
        }
    try:
        audit_rows = db.query(ADMIN_AUDIT)
        audit_rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        audit = [
            {
                "action": r.get("action"),
                "actor": r.get("actor"),
                "at": r.get("created_at"),
                "detail": r.get("detail") or {},
            }
            for r in audit_rows[:20]
        ]
    except Exception:
        audit = []
    stored_mode = deployment.get_stored_mode(db)
    return {
        "mode": deployment.effective_mode(db),
        "mode_source": "env"
        if (settings.AGENTOS_MODE or settings.LOCAL_MODE)
        else ("saved" if stored_mode else "default"),
        "mode_change_note": (
            "Changing mode after setup is a confirmed one-way migration and does not "
            "migrate data: switching storage never moves stored data. Demo mode is "
            "resettable by design."
        ),
        "auth_mode": settings.effective_auth_mode,
        "storage_backend": settings.effective_storage_backend,
        "persistent_config": settings.AGENTOS_ENABLE_PERSISTENT_CONFIG,
        "setup_completed": deployment.is_setup_completed(db),
        "admin_email": deployment.get_admin_email(db),
        "settings": out,
        "audit": audit,
    }


@router.patch("/settings")
async def patch_settings(
    body: DeploymentPatch,
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Superuser: save admin-chosen deployment settings."""
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    if not updates:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No settings provided.",
        )
    try:
        stored = deployment.save_stored_settings(db, updates)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    _audit(
        db,
        "settings.updated",
        str(current_user.get("email") or current_user.get("id")),
        {"keys": sorted(updates)},
    )
    return {"settings": stored, "message": "Deployment settings saved."}


@router.post("/users/{user_id}/2fa/reset")
async def reset_user_twofa(
    user_id: str,
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Superuser: clear 2FA for a user who lost their authenticator.

    The recovery path that does not lock anyone out: backup codes
    first, this reset second. The user signs in with just their
    password afterwards and can re-enroll. An admin cannot reset
    their own 2FA this way (they would lock themselves out of the
    admin account with no second admin to fix it): use backup codes.
    """
    from app.services import two_factor

    if str(user_id) == str(current_user.get("id")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Use your own backup codes to recover your account. An admin cannot reset their own two-factor authentication.",
        )
    try:
        two_factor.reset_for_user(db, user_id)
    except two_factor.TwoFactorError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    _audit(
        db,
        "2fa.reset",
        str(current_user.get("email") or current_user.get("id")),
        {"user_id": str(user_id)},
    )
    return {"message": "Two-factor authentication has been cleared for this user."}



@router.get("/update-check")
async def get_update_check(
    refresh: bool = False,
    current_user: UserRow = Depends(require_superuser),
):
    """Superuser: is a newer AgentOS release available?

    Admin-only on purpose: on a shared hosted instance a workspace
    owner is not the operator, and upgrade notices are operator
    business. The check only notifies, it never updates anything.
    Offline or opted out (AGENTOS_UPDATE_CHECK_ENABLED=false /
    AGENTOS_OFFLINE_MODE=true) still answers 200 with the current
    version and check_failed / enabled flags. See docs/UPDATING.md.
    """
    return await update_check.check_for_update(refresh=refresh)


# ─── Object storage (any S3-compatible bucket) ────────────────────────

_STORAGE_FIELD_MAP = {
    "provider": object_storage.PROVIDER_KEY,
    "endpoint_url": object_storage.ENDPOINT_KEY,
    "bucket": object_storage.BUCKET_KEY,
    "region": object_storage.REGION_KEY,
    "access_key_id": object_storage.ACCESS_KEY_ID_KEY,
    "addressing_style": object_storage.ADDRESSING_KEY,
    "key_prefix": object_storage.PREFIX_KEY,
}


@router.get("/settings/storage")
async def get_storage_settings(
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Superuser: the object storage config (local disk or any S3 bucket),
    with values, sources and locked flags. The secret key is never
    returned, only whether one is configured."""
    return object_storage.public_storage_settings(db)


@router.patch("/settings/storage")
async def patch_storage_settings(
    body: StoragePatch,
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Superuser: save object storage settings. Env- or file-locked fields
    are refused with a 400 naming them. The secret is stored encrypted."""
    updates: dict = {}
    for field, value in body.model_dump().items():
        if value is None:
            continue
        if field == "secret":
            updates["secret"] = value
        else:
            updates[_STORAGE_FIELD_MAP[field]] = value
    if not updates:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No storage settings provided.",
        )
    try:
        saved = object_storage.save_storage_settings(db, updates)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    _audit(
        db,
        "settings.storage_updated",
        str(current_user.get("email") or current_user.get("id")),
        {"keys": sorted(updates)},
    )
    return {"settings": saved, "message": "Storage settings saved."}


@router.post("/settings/storage/test")
async def test_storage_settings(
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Superuser: check the configured object backend end to end (write a
    probe object, read it back, delete it). No data is changed."""
    result = object_storage.test_storage_connection(db)
    _audit(
        db,
        "settings.storage_tested",
        str(current_user.get("email") or current_user.get("id")),
        {"ok": result["ok"], "backend": result["backend"]},
    )
    return result


# ─── Email (dynamic SMTP, Settings, Email) ───────────────────────────


@router.get("/settings/email")
async def get_email_settings(
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Superuser: email config with status, source and warnings. The
    password is never returned, only whether one is set."""
    return email_service.public_email_settings(db)


@router.patch("/settings/email")
async def patch_email_settings(
    body: EmailPatch,
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Superuser: save email settings. A complete SMTP env set wins and
    this answers 400 naming the env lock instead of saving."""
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    if not updates:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No email settings provided.",
        )
    try:
        saved = email_service.save_email_settings(db, updates)
    except email_service.EmailError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    # Audit who changed what, never the secret itself.
    _audit(
        db,
        "settings.email_updated",
        str(current_user.get("email") or current_user.get("id")),
        {
            "provider": saved["provider"],
            "host": saved["host"],
            "from_address": saved["from_address"],
            "enabled": saved["enabled"],
            "password_changed": bool(updates.get("password") or updates.get("clear_password")),
        },
    )
    return {"settings": saved, "message": "Email settings saved."}


@router.post("/settings/email/test")
async def test_email_settings(
    body: EmailTestRequest | None = None,
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Superuser: send a test email and show the provider error inline.

    Answers 200 with ok false on a provider failure, Discourse style,
    so the Settings page can show the exact SMTP error. In the guest
    demo this never sends and no SMTP client is constructed.
    """
    if not check_scoped_limit(
        f"email-test:{current_user.get('id')}", 5, window=3600.0
    ):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many test emails. Wait a while and try again.",
        )
    body = body or EmailTestRequest()
    to = (body.to or current_user.get("email") or "").strip()
    if "@" not in to:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Enter an email address for the test email.",
        )
    form = {k: v for k, v in body.model_dump().items() if k != "to" and v is not None}
    result = await email_service.send_test_email(
        db, to, form=form, user=dict(current_user)
    )
    _audit(
        db,
        "settings.email_tested",
        str(current_user.get("email") or current_user.get("id")),
        {"ok": result["ok"], "to": to},
    )
    return result


@router.post("/email/copy-link")
async def copy_email_link(
    body: EmailCopyLinkRequest,
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Superuser: mint a one time verify or reset link to hand over by
    hand. This is the fallback when email is off. The link is shown
    once, to the signed in admin only."""
    try:
        result = email_service.admin_copy_link(db, body.email, body.purpose)
    except email_service.EmailError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    _audit(
        db,
        "settings.email_link_copied",
        str(current_user.get("email") or current_user.get("id")),
        {"purpose": body.purpose, "email": result["email"]},
    )
    return result


@router.get("/settings/export")
async def export_settings(
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Superuser: the effective config, secrets redacted.

    Deployment settings never hold secrets by construction (keys live in
    env only), so this dump is safe to paste into a bug report - it shows
    values + sources, which is what debugs "my env change did nothing".
    """
    resolved = deployment.get_effective_settings(db)
    return {
        "mode": deployment.effective_mode(db),
        "auth_mode": settings.effective_auth_mode,
        "storage_backend": settings.effective_storage_backend,
        "persistent_config": settings.AGENTOS_ENABLE_PERSISTENT_CONFIG,
        "setup_completed": deployment.is_setup_completed(db),
        "settings": {
            k: {"value": v["value"], "source": v["source"]} for k, v in resolved.items()
        },
        "secrets": "redacted (deployment settings never hold secrets; keys live in env only)",
    }


# ─── Backup and restore ──────────────────────────────────────────────


class BackupRestoreRequest(BaseModel):
    backup: dict
    mode: str = Field("merge", pattern="^(merge|replace)$")
    # Restore writes over live data, so it needs a typed confirm,
    # never a bare click. Replace mode deletes current rows first.
    confirm: str = Field(..., max_length=32)
    force_key_mismatch: bool = False


@router.get("/backup/status")
async def backup_status(
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Superuser: key fingerprint, last backup, recovery guidance."""
    from app.services import backup_service

    return backup_service.backup_status(db)


@router.post("/backup")
async def create_backup(
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Superuser: download one checksummed backup file.

    Secrets stay encrypted inside it. Store the file and the
    ENCRYPTION_KEY in different places: together they are the whole
    instance, apart neither one leaks the other. See docs/BACKUP.md.
    """
    from fastapi.responses import JSONResponse

    from app.services import audit_service, backup_service

    backup = backup_service.create_backup(db, created_by=str(current_user.get("id")))
    audit_service.record_security_event(
        db, "backup.created",
        user_id=str(current_user.get("id")),
        resource_type="backup",
        details={"total_rows": backup["manifest"]["total_rows"]},
    )
    _audit(
        db, "backup.created",
        str(current_user.get("email") or current_user.get("id")),
        {"total_rows": backup["manifest"]["total_rows"]},
    )
    stamp = backup["manifest"]["created_at"][:10]
    return JSONResponse(
        content=backup,
        headers={
            "Content-Disposition": (
                f'attachment; filename="agentos-backup-{stamp}.json"'
            )
        },
    )


@router.post("/backup/verify")
async def verify_backup(
    body: dict,
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Superuser: verify a backup file without writing anything."""
    from app.services import audit_service, backup_service

    report = backup_service.verify_backup(body.get("backup") or body)
    audit_service.record_security_event(
        db, "backup.verified",
        user_id=str(current_user.get("id")),
        resource_type="backup",
        details={
            "ok": report["ok"],
            "key_matches_this_install": report["key_matches_this_install"],
            "total_rows": report["total_rows"],
        },
    )
    return report


@router.post("/backup/restore")
async def restore_backup(
    body: BackupRestoreRequest,
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Superuser: restore a verified backup (typed RESTORE confirm).

    Merge upserts by id, replace deletes current rows in the
    backed-up collections first. Sessions and one-time codes are
    never restored. A backup made under a different
    ENCRYPTION_KEY is refused unless forced.
    """
    from app.services import audit_service, backup_service

    if body.confirm != "RESTORE":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Type RESTORE to confirm the restore.",
        )
    try:
        result = backup_service.restore_backup(
            db, body.backup, mode=body.mode,
            force_key_mismatch=body.force_key_mismatch,
        )
    except backup_service.BackupError as e:
        audit_service.record_security_event(
            db, "backup.restore_refused",
            user_id=str(current_user.get("id")),
            resource_type="backup",
            details={"mode": body.mode, "reason": str(e)[:300]},
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)
        ) from None
    audit_service.record_security_event(
        db, "backup.restored",
        user_id=str(current_user.get("id")),
        resource_type="backup",
        details={
            "mode": body.mode,
            "total_rows": result["total_rows"],
            "deleted_rows": result["deleted_rows"],
            "key_matches_this_install": result["key_matches_this_install"],
        },
    )
    _audit(
        db, "backup.restored",
        str(current_user.get("email") or current_user.get("id")),
        {"mode": body.mode, "total_rows": result["total_rows"]},
    )
    return result


# ─── Batch 12: offsite backup, key rotation, audit chain ───────────


@router.get("/backup/offsite/status")
async def offsite_backup_status(
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    from app.services import offsite_backup_service

    return offsite_backup_service.offsite_status(db)


@router.post("/backup/offsite/run")
async def offsite_backup_run(
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    from app.services import audit_service, offsite_backup_service

    try:
        result = offsite_backup_service.run_offsite_backup(
            db, created_by=str(current_user.get("id"))
        )
    except offsite_backup_service.OffsiteBackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    audit_service.record_security_event(
        db, "backup.offsite_created",
        user_id=str(current_user.get("id")), resource_type="backup",
        details={"key": result.get("key"), "sha256": result.get("sha256")},
    )
    return result


@router.post("/backup/offsite/verify")
async def offsite_backup_verify(
    body: dict = {},
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    from app.services import offsite_backup_service

    try:
        return offsite_backup_service.verify_offsite_backup(
            db, key=(body or {}).get("key")
        )
    except offsite_backup_service.OffsiteBackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/key-rotation/status")
async def key_rotation_status(
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    from app.services import key_rotation_service

    return key_rotation_service.rotation_status(db)


@router.post("/key-rotation/reencrypt")
async def key_rotation_reencrypt(
    body: dict = {},
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Rotate stored secrets onto the current ENCRYPTION_KEY.
    Dry run by default; pass {"dry_run": false} to write."""
    from app.services import audit_service, key_rotation_service

    dry_run = bool((body or {}).get("dry_run", True))
    result = key_rotation_service.reencrypt_all(db, dry_run=dry_run)
    if not dry_run:
        audit_service.record_security_event(
            db, "key_rotation.reencrypted",
            user_id=str(current_user.get("id")), resource_type="key",
            details={"values_rotated": result["values_rotated"],
                     "rows_changed": result["rows_changed"]},
        )
    return result


@router.get("/audit-chain/export")
async def audit_chain_export(
    workspace_id: str | None = None,
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Hash-chained audit export with verification report."""
    from app.services import audit_service

    return audit_service.export_audit_chain(db, workspace_id=workspace_id)
