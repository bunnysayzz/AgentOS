"""Dynamic email: admin configured SMTP plus local auth mail flows.

One mailer for the whole app. The admin picks a provider preset in
Settings, Email (Resend, Brevo, Mailgun, Amazon SES, Gmail, or custom
SMTP) and pastes the provider credential. The password is stored
Fernet encrypted in the deployment settings doc, write only: no API
returns it, a blank field on save keeps the saved one, and a separate
clear action removes it.

Precedence, never merged field by field:

1. A complete SMTP env set wins and the Settings form is read only.
   Complete means SMTP_HOST is set, there is a from identity
   (SMTP_FROM, or SMTP_USERNAME to send as), and the username and
   password are either both set or both empty (a local relay).
2. A partial env set is ignored, with a warning in the Settings page
   and the logs. Half a config from env plus half from the database
   is undebuggable, so it never happens here.
3. The saved Settings values.
4. Email is off. Callers say so honestly instead of faking a send.

Guest and demo hard gate: in demo mode, or for the synthetic guest
user, mail is suppressed before any provider is resolved and before
an SMTP client is constructed. A misconfigured real provider on a
demo deploy still cannot send.

Local auth flows only. Firebase and OIDC accounts trust the provider
email_verified claim and never get mail from here. Verify tokens live
24 hours, reset tokens 45 minutes. Tokens are random, stored only as
a SHA-256 hash, bound to one user and purpose, single use, and a new
token invalidates the old one for the same purpose. Redemption is
POST only at the API layer, so mail scanners that prefetch links
cannot burn a token.
"""

import asyncio
import hashlib
import ipaddress
import logging
import re
import secrets
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any
from urllib.parse import quote, urlparse

from app.core import deployment
from app.core.collections import EMAIL_TOKENS, USERS
from app.core.config import settings
from app.core.db import normalize_iso, now_iso, stamp

logger = logging.getLogger(__name__)

# ─── Provider presets ────────────────────────────────────────────────
# A preset only pre-fills host, port, TLS mode and the username hint.
# Every provider is reached over plain SMTP, one code path.

PRESETS: list[dict[str, Any]] = [
    {
        "key": "resend",
        "label": "Resend",
        "host": "smtp.resend.com",
        "port": 587,
        "tls_mode": "starttls",
        "username": "resend",
        "username_hint": "Username is literally resend. Password is your Resend API key.",
        "help": "Verify your sending domain in Resend first, then paste an API key as the password.",
    },
    {
        "key": "brevo",
        "label": "Brevo",
        "host": "smtp-relay.brevo.com",
        "port": 587,
        "tls_mode": "starttls",
        "username": "",
        "username_hint": "Username is your Brevo SMTP login. Password is the SMTP key, not your account password.",
        "help": "Create an SMTP key in Brevo under SMTP and API, and verify your sender or domain.",
    },
    {
        "key": "mailgun",
        "label": "Mailgun",
        "host": "smtp.mailgun.org",
        "port": 587,
        "tls_mode": "starttls",
        "username": "",
        "username_hint": "Username looks like postmaster@your-domain. Password is that domain SMTP password.",
        "help": "Use smtp.eu.mailgun.org instead if your Mailgun domain is in the EU region.",
    },
    {
        "key": "ses",
        "label": "Amazon SES",
        "host": "email-smtp.us-east-1.amazonaws.com",
        "port": 587,
        "tls_mode": "starttls",
        "username": "",
        "username_hint": "Username and password are SES SMTP credentials, not your AWS access keys.",
        "help": "Change the host region to your SES region. New SES accounts start in a sandbox that only sends to verified addresses.",
    },
    {
        "key": "gmail",
        "label": "Gmail",
        "host": "smtp.gmail.com",
        "port": 587,
        "tls_mode": "starttls",
        "username": "",
        "username_hint": "Username is your full Gmail address. Password is a 16 character app password.",
        "help": "Turn on 2-Step Verification on the Google account, create an app password, and paste that here. Mail is sent from your Gmail address.",
    },
    {
        "key": "custom",
        "label": "Custom SMTP",
        "host": "",
        "port": 587,
        "tls_mode": "starttls",
        "username": "",
        "username_hint": "Username and password from your mail provider, if it needs a login.",
        "help": "Any SMTP server works. Port 587 with STARTTLS is the common setup, port 465 is implicit TLS.",
    },
]
PRESET_KEYS = tuple(p["key"] for p in PRESETS)
TLS_MODES = ("starttls", "implicit", "none")

# Stored keys in the deployment settings doc.
PROVIDER_KEY = "email_provider"
HOST_KEY = "email_host"
PORT_KEY = "email_port"
USERNAME_KEY = "email_username"
FROM_NAME_KEY = "email_from_name"
FROM_ADDRESS_KEY = "email_from_address"
TLS_KEY = "email_tls_mode"
PUBLIC_URL_KEY = "email_public_url"
ENABLED_KEY = "email_enabled"
PASSWORD_DOC_KEY = "email_password_encrypted"
LAST_TEST_AT_KEY = "email_last_test_at"
LAST_TEST_OK_KEY = "email_last_test_ok"
LAST_TEST_ERROR_KEY = "email_last_test_error"

_FIELD_KEYS = {
    "provider": PROVIDER_KEY,
    "host": HOST_KEY,
    "port": PORT_KEY,
    "username": USERNAME_KEY,
    "from_name": FROM_NAME_KEY,
    "from_address": FROM_ADDRESS_KEY,
    "tls_mode": TLS_KEY,
    "public_url": PUBLIC_URL_KEY,
    "enabled": ENABLED_KEY,
}

VERIFY_TTL_HOURS = 24
RESET_TTL_MINUTES = 45
# Per account send caps for verify and reset mail.
MAX_SENDS_PER_HOUR = 3
RESEND_COOLDOWN_SECONDS = 60

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_METADATA_HOSTS = {"metadata.google.internal", "metadata"}


class EmailError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


# ─── Stored doc helpers ──────────────────────────────────────────────


def _stored_doc(db) -> dict[str, Any]:
    if db is None:
        return {}
    try:
        doc = db.get(deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID)
    except Exception as e:  # noqa: BLE001 - a read failure means email off
        logger.warning("Email settings read skipped: %s", e)
        return {}
    return dict(doc) if doc else {}


def _write_doc(db, updates: dict[str, Any]) -> None:
    doc = _stored_doc(db)
    doc.update(updates)
    doc["updated_at"] = now_iso()
    db.set(deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID, doc)


def demo_suppressed(db=None, user: dict | None = None) -> bool:
    """True when mail must never send: the guest user only.

    Signed-in users on the demo/hosted deployment get real mail
    (verification, password reset, the send-email tool under its
    caps) once the operator configures a sender. Guests and runs
    inside the public demo workspace stay suppressed: the caller
    marks those with is_guest, and no SMTP client is constructed.
    """
    return bool(user and user.get("is_guest"))


# ─── Resolution ──────────────────────────────────────────────────────


def _env_values() -> dict[str, Any]:
    return {
        "provider": (getattr(settings, "SMTP_PROVIDER", "") or "").strip().lower() or "custom",
        "host": (settings.SMTP_HOST or "").strip(),
        "port": int(settings.SMTP_PORT or 587),
        "username": (settings.SMTP_USERNAME or "").strip(),
        "password": settings.SMTP_PASSWORD or "",
        "from_name": (getattr(settings, "SMTP_FROM_NAME", "") or "").strip(),
        "from_address": (settings.SMTP_FROM or "").strip(),
        "tls_mode": _env_tls_mode(),
        "public_url": settings.public_url,
    }


def _env_tls_mode() -> str:
    mode = (getattr(settings, "SMTP_TLS_MODE", "") or "").strip().lower()
    if mode in TLS_MODES:
        return mode
    # Legacy switch: SMTP_USE_TLS true meant STARTTLS on 587, false
    # meant implicit TLS (SMTP_SSL) in the old builtin sender.
    return "starttls" if settings.SMTP_USE_TLS else "implicit"


def env_state() -> str:
    """complete, partial, or none for the SMTP env vars."""
    env = _env_values()
    present = [bool(env[k]) for k in ("host", "from_address", "username", "password")]
    if not any(present):
        return "none"
    complete = bool(
        env["host"]
        and (env["from_address"] or env["username"])
        and bool(env["username"]) == bool(env["password"])
    )
    return "complete" if complete else "partial"


def _saved_values(db) -> tuple[dict[str, Any], str | None]:
    """Saved form values plus a decrypt error message, if any."""
    doc = _stored_doc(db) if settings.AGENTOS_ENABLE_PERSISTENT_CONFIG else {}
    password = ""
    decrypt_error = None
    encrypted = str(doc.get(PASSWORD_DOC_KEY) or "").strip()
    if encrypted:
        try:
            from app.services import secret_service

            password = secret_service.decrypt_value(encrypted)
        except Exception:  # noqa: BLE001 - never fall back to plaintext
            decrypt_error = (
                "The saved email password cannot be decrypted. The encryption "
                "key may have changed. Enter the password again."
            )
    try:
        port = int(doc.get(PORT_KEY) or 587)
    except (TypeError, ValueError):
        port = 587
    values = {
        "provider": str(doc.get(PROVIDER_KEY) or "custom").strip().lower(),
        "host": str(doc.get(HOST_KEY) or "").strip(),
        "port": port,
        "username": str(doc.get(USERNAME_KEY) or "").strip(),
        "password": password,
        "password_set": bool(encrypted),
        "from_name": str(doc.get(FROM_NAME_KEY) or "").strip(),
        "from_address": str(doc.get(FROM_ADDRESS_KEY) or "").strip(),
        "tls_mode": str(doc.get(TLS_KEY) or "starttls").strip().lower(),
        "public_url": str(doc.get(PUBLIC_URL_KEY) or "").strip().rstrip("/"),
        "enabled": doc.get(ENABLED_KEY, True) is not False,
        "has_saved": any(doc.get(k) for k in (HOST_KEY, FROM_ADDRESS_KEY, USERNAME_KEY)),
    }
    if values["provider"] not in PRESET_KEYS:
        values["provider"] = "custom"
    if values["tls_mode"] not in TLS_MODES:
        values["tls_mode"] = "starttls"
    return values, decrypt_error


def _missing_fields(values: dict[str, Any]) -> list[str]:
    missing = []
    if not values.get("host"):
        missing.append("host")
    if not values.get("from_address"):
        missing.append("from address")
    if bool(values.get("username")) != bool(values.get("password")):
        missing.append("username and password together")
    return missing


def resolve_email_config(db=None) -> dict[str, Any]:
    """Effective email config. The password is in here, server side only.

    Callers that answer a client must use public_email_settings.
    """
    state = env_state()
    doc = _stored_doc(db)
    warnings: list[str] = []
    if state == "complete":
        values = _env_values()
        if not values["from_address"]:
            values["from_address"] = values["username"]
        values.update({"enabled": True, "password_set": bool(values["password"])})
        source = "env"
        decrypt_error = None
    else:
        if state == "partial":
            warnings.append(
                "Some SMTP env vars are set but the set is incomplete, so the "
                "env values are ignored. Set SMTP_HOST and SMTP_FROM (plus "
                "SMTP_USERNAME and SMTP_PASSWORD together), or unset them all "
                "to use the settings below."
            )
            logger.warning("Partial SMTP env config ignored; see Settings, Email.")
        values, decrypt_error = _saved_values(db)
        source = "saved" if values.pop("has_saved", False) else "none"
        # The public URL for mail links: env wins, else the saved one.
        if settings.public_url:
            values["public_url"] = settings.public_url
    if decrypt_error:
        warnings.append(decrypt_error)
    missing = _missing_fields(values)
    configured = bool(values.get("enabled")) and not missing and not decrypt_error
    if values.get("tls_mode") == "none" and values.get("host"):
        warnings.append(
            "TLS is off. The password and mail content travel in plain text. "
            "Only use this for a local relay you control."
        )
    public_url = str(values.get("public_url") or "")
    if configured and not public_url:
        warnings.append(
            "No public URL is set, so verification and reset links cannot be "
            "emailed yet. Set the public URL below or AGENTOS_PUBLIC_URL."
        )
    elif configured and ("localhost" in public_url or "127.0.0.1" in public_url):
        warnings.append(
            "The public URL points at localhost, so emailed links only work "
            "on this machine."
        )
    return {
        **values,
        "source": source,
        "env_state": state,
        "read_only": state == "complete",
        "configured": configured,
        "missing": missing,
        "warnings": warnings,
        "decrypt_error": decrypt_error,
        "demo_suppressed": demo_suppressed(db),
        "last_test_at": doc.get(LAST_TEST_AT_KEY),
        "last_test_ok": doc.get(LAST_TEST_OK_KEY),
        "last_test_error": doc.get(LAST_TEST_ERROR_KEY),
    }


def public_email_settings(db=None) -> dict[str, Any]:
    """The Settings page view. Never contains the password."""
    cfg = resolve_email_config(db)
    if cfg["demo_suppressed"]:
        status = "demo_disabled"
    elif cfg["configured"]:
        status = "connected"
    elif (cfg["source"] == "none" and not cfg["host"]) or not cfg["enabled"]:
        status = "off"
    else:
        status = "incomplete"
    return {
        "status": status,
        "configured": cfg["configured"] and not cfg["demo_suppressed"],
        "enabled": bool(cfg["enabled"]),
        "source": cfg["source"],
        "env_state": cfg["env_state"],
        "read_only": cfg["read_only"],
        "demo_suppressed": cfg["demo_suppressed"],
        "provider": cfg["provider"],
        "host": cfg["host"],
        "port": cfg["port"],
        "username": cfg["username"],
        "from_name": cfg["from_name"],
        "from_address": cfg["from_address"],
        "tls_mode": cfg["tls_mode"],
        "public_url": cfg["public_url"],
        "password_set": bool(cfg["password_set"]),
        "missing": cfg["missing"],
        "warnings": cfg["warnings"],
        "last_test_at": cfg["last_test_at"],
        "last_test_ok": cfg["last_test_ok"],
        "last_test_error": cfg["last_test_error"],
        "presets": PRESETS,
    }


def email_enabled(db=None) -> bool:
    """True when mail can actually send right now."""
    cfg = resolve_email_config(db)
    return bool(cfg["configured"]) and not cfg["demo_suppressed"]


# ─── Saving ──────────────────────────────────────────────────────────


def _validate_host(host: str) -> None:
    lowered = host.strip().lower()
    if lowered in _METADATA_HOSTS:
        raise EmailError("That host is a cloud metadata endpoint and cannot be used for SMTP.")
    try:
        ip = ipaddress.ip_address(lowered)
    except ValueError:
        return
    if ip.is_link_local or str(ip) in ("169.254.169.254", "100.100.100.200"):
        raise EmailError("That host is a cloud metadata address and cannot be used for SMTP.")


def _validate_values(values: dict[str, Any]) -> None:
    if values.get("provider") not in PRESET_KEYS:
        raise EmailError("Pick a provider from the list.")
    if values.get("tls_mode") not in TLS_MODES:
        raise EmailError("TLS mode must be starttls, implicit, or none.")
    try:
        port = int(values.get("port") or 0)
    except (TypeError, ValueError):
        port = 0
    if not 1 <= port <= 65535:
        raise EmailError("Port must be between 1 and 65535.")
    host = str(values.get("host") or "").strip()
    if host:
        if "://" in host or "/" in host or " " in host:
            raise EmailError("Host is a hostname only, like smtp.resend.com.")
        _validate_host(host)
    from_address = str(values.get("from_address") or "").strip()
    if from_address and not _EMAIL_RE.match(from_address):
        raise EmailError("From address must be an email address.")
    public_url = str(values.get("public_url") or "").strip()
    if public_url:
        parsed = urlparse(public_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise EmailError("Public URL must start with http:// or https://.")


def save_email_settings(db, updates: dict[str, Any]) -> dict[str, Any]:
    """Persist admin chosen email settings. Returns the public view."""
    if env_state() == "complete":
        raise EmailError(
            "Email is managed by environment variables (SMTP_HOST and "
            "friends). Unset them to edit email settings here."
        )
    if not settings.AGENTOS_ENABLE_PERSISTENT_CONFIG:
        raise EmailError(
            "Persistent config is disabled (AGENTOS_ENABLE_PERSISTENT_CONFIG=false): "
            "env vars are authoritative and Admin UI edits are NOT saved."
        )
    current, _ = _saved_values(db)
    merged = dict(current)
    for field in _FIELD_KEYS:
        if field in updates and updates[field] is not None:
            merged[field] = updates[field]
    merged["provider"] = str(merged.get("provider") or "custom").strip().lower()
    merged["host"] = str(merged.get("host") or "").strip()
    merged["username"] = str(merged.get("username") or "").strip()
    merged["from_name"] = str(merged.get("from_name") or "").strip()
    merged["from_address"] = str(merged.get("from_address") or "").strip()
    merged["tls_mode"] = str(merged.get("tls_mode") or "starttls").strip().lower()
    merged["public_url"] = str(merged.get("public_url") or "").strip().rstrip("/")
    merged["enabled"] = bool(merged.get("enabled", True))
    new_password = updates.get("password")
    if updates.get("clear_password"):
        merged["password"] = ""
    elif new_password:
        merged["password"] = str(new_password)
    _validate_values(merged)
    if updates.get("enabled") is True:
        missing = _missing_fields(merged)
        if missing:
            raise EmailError(
                "Email cannot be turned on yet. Still missing: " + ", ".join(missing) + "."
            )
    doc_updates: dict[str, Any] = {
        _FIELD_KEYS[field]: merged[field] for field in _FIELD_KEYS
    }
    doc_updates[PORT_KEY] = int(merged["port"])
    if updates.get("clear_password"):
        doc_updates[PASSWORD_DOC_KEY] = ""
    elif new_password:
        from app.services import secret_service

        doc_updates[PASSWORD_DOC_KEY] = secret_service.encrypt_value(str(new_password))
    _write_doc(db, doc_updates)
    return public_email_settings(db)


# ─── Sending ─────────────────────────────────────────────────────────


def _sanitize_error(exc: Exception, password: str) -> str:
    text = str(exc) or exc.__class__.__name__
    if password:
        text = text.replace(password, "[redacted]")
    return text[:500]


def _smtp_send(cfg: dict[str, Any], to: str, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"] = formataddr((cfg.get("from_name") or "", cfg["from_address"]))
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    host, port = cfg["host"], int(cfg["port"])
    if cfg.get("tls_mode") == "implicit":
        server = smtplib.SMTP_SSL(host, port, timeout=10)
    else:
        server = smtplib.SMTP(host, port, timeout=10)
    try:
        if cfg.get("tls_mode") == "starttls":
            server.starttls()
        if cfg.get("username"):
            server.login(cfg["username"], cfg.get("password") or "")
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except Exception:  # noqa: BLE001 - close is best effort
            pass


async def send_email(
    db,
    to: str,
    subject: str,
    body: str,
    *,
    user: dict | None = None,
    config_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send one plain text email. Returns {ok, error, suppressed}.

    The demo and guest gate runs first, before provider resolution,
    so no SMTP client is ever constructed for a demo send.
    """
    if demo_suppressed(db, user):
        logger.info("Email suppressed in demo or guest mode (to=%s).", to)
        return {
            "ok": False,
            "suppressed": True,
            "error": "Email is disabled in the guest demo. Nothing was sent.",
        }
    cfg = config_override or resolve_email_config(db)
    to = (to or "").strip()
    if not _EMAIL_RE.match(to):
        return {"ok": False, "error": f"Invalid email address: {to}"}
    if not cfg.get("configured"):
        missing = ", ".join(cfg.get("missing") or []) or "provider settings"
        return {
            "ok": False,
            "error": (
                "Email is not configured on this deployment. Set it up in "
                f"Settings, Email first (missing: {missing})."
            ),
        }
    try:
        await asyncio.to_thread(_smtp_send, cfg, to, subject, body)
    except Exception as exc:  # noqa: BLE001 - reported inline to the admin
        error = _sanitize_error(exc, cfg.get("password") or "")
        logger.warning("Email send failed for %r: %s", to, error)
        return {"ok": False, "error": f"Email send failed: {error}"}
    return {"ok": True, "error": None}


def _override_from_form(db, form: dict[str, Any]) -> dict[str, Any]:
    """Unsaved form values as a config, so test can run before save.

    A blank password keeps the saved or env password. When env wins,
    the form is read only and the test uses the env config as is.
    """
    cfg = resolve_email_config(db)
    if cfg["read_only"]:
        return cfg
    merged = dict(cfg)
    for field in ("provider", "host", "port", "username", "from_name",
                  "from_address", "tls_mode", "public_url"):
        if form.get(field) is not None:
            merged[field] = form[field]
    if form.get("password"):
        merged["password"] = str(form["password"])
    if form.get("clear_password"):
        merged["password"] = ""
    merged["enabled"] = True
    merged["host"] = str(merged.get("host") or "").strip()
    merged["from_address"] = str(merged.get("from_address") or "").strip()
    merged["username"] = str(merged.get("username") or "").strip()
    merged["missing"] = _missing_fields(merged)
    merged["configured"] = not merged["missing"]
    _validate_values(merged)
    return merged


async def send_test_email(
    db,
    to: str,
    *,
    form: dict[str, Any] | None = None,
    user: dict | None = None,
) -> dict[str, Any]:
    """Send a test email, with the provider error returned inline."""
    if demo_suppressed(db, user):
        return {
            "ok": False,
            "suppressed": True,
            "detail": "Email is disabled in the guest demo. Nothing was sent.",
        }
    try:
        cfg = _override_from_form(db, form or {})
    except EmailError as e:
        return {"ok": False, "detail": e.message}
    result = await send_email(
        db,
        to,
        "AgentOS test email",
        "This is a test email from your AgentOS instance.\n\n"
        "If you got this, email is set up correctly. Verification and "
        "password reset mail will use the same provider.\n",
        user=user,
        config_override=cfg,
    )
    detail = (
        f"Test email sent to {to}."
        if result["ok"]
        else (result.get("error") or "Test email failed.")
    )
    try:
        _write_doc(db, {
            LAST_TEST_AT_KEY: now_iso(),
            LAST_TEST_OK_KEY: bool(result["ok"]),
            LAST_TEST_ERROR_KEY: None if result["ok"] else detail,
        })
    except Exception:  # noqa: BLE001 - recording the test is best effort
        pass
    return {"ok": bool(result["ok"]), "detail": detail}


# ─── One time tokens for local auth ──────────────────────────────────


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_email_token(db, user: dict, purpose: str) -> str:
    """Mint a token, invalidating older unused ones for the purpose."""
    if purpose not in ("verify", "reset"):
        raise EmailError("Unknown email token purpose.")
    ttl = (
        timedelta(hours=VERIFY_TTL_HOURS)
        if purpose == "verify"
        else timedelta(minutes=RESET_TTL_MINUTES)
    )
    for row in db.query(EMAIL_TOKENS, "user_id", str(user["id"])):
        if row.get("purpose") == purpose and not row.get("used_at"):
            row["used_at"] = now_iso()
            row["invalidated"] = True
            db.set(EMAIL_TOKENS, row["id"], row)
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + ttl
    db.add(EMAIL_TOKENS, stamp({
        "user_id": str(user["id"]),
        "email": str(user.get("email") or "").strip().lower(),
        "purpose": purpose,
        "token_hash": _token_hash(token),
        "expires_at": expires.isoformat().replace("+00:00", "Z"),
        "used_at": None,
    }))
    return token


def _find_token(db, token: str, purpose: str) -> dict | None:
    if not token:
        return None
    rows = db.query(EMAIL_TOKENS, "token_hash", _token_hash(token.strip()))
    for row in rows:
        if row.get("purpose") != purpose:
            continue
        if row.get("used_at"):
            return None
        if normalize_iso(row.get("expires_at")) <= now_iso():
            return None
        return row
    return None


def _consume_token(db, row: dict) -> None:
    row["used_at"] = now_iso()
    db.set(EMAIL_TOKENS, row["id"], row)


def _send_rate_state(db, user_id: str, purpose: str) -> tuple[bool, str]:
    """Per account cap: 3 sends an hour, 60 seconds between resends."""
    rows = [
        r for r in db.query(EMAIL_TOKENS, "user_id", str(user_id))
        if r.get("purpose") == purpose
    ]
    rows.sort(key=lambda r: normalize_iso(r.get("created_at")), reverse=True)
    now = datetime.now(timezone.utc)
    recent = []
    for row in rows:
        created = normalize_iso(row.get("created_at"))
        if not created:
            continue
        parsed = datetime.fromisoformat(created.replace("Z", "+00:00"))
        if (now - parsed).total_seconds() < 3600:
            recent.append(parsed)
    if recent and (now - recent[0]).total_seconds() < RESEND_COOLDOWN_SECONDS:
        return False, "Wait a minute before asking for another email."
    if len(recent) >= MAX_SENDS_PER_HOUR:
        return False, "Too many emails for this account. Try again in an hour."
    return True, ""


def build_link(db, purpose: str, token: str) -> str:
    """The link for a token. Absolute when a public URL is set, else a
    path the admin copy flow can finish with the browser origin. The
    base never comes from a request Host header."""
    cfg = resolve_email_config(db)
    base = str(cfg.get("public_url") or "").rstrip("/")
    path = "/verify-email" if purpose == "verify" else "/reset-password"
    return f"{base}{path}?token={quote(token)}"


def _is_local_account(db, user: dict) -> bool:
    raw = db.get(USERS, str(user["id"])) or {}
    return bool(raw.get("password_hash"))


async def _send_token_email(db, user: dict, purpose: str) -> dict[str, Any]:
    cfg = resolve_email_config(db)
    if not str(cfg.get("public_url") or "").startswith(("http://", "https://")):
        return {
            "ok": False,
            "error": (
                "No public URL is set, so the link cannot be emailed. Set it "
                "in Settings, Email, or ask an admin to copy the link."
            ),
        }
    token = create_email_token(db, user, purpose)
    link = build_link(db, purpose, token)
    if purpose == "verify":
        subject = "Verify your AgentOS email"
        body = (
            "Confirm this email address for your AgentOS account:\n\n"
            f"{link}\n\n"
            "The link works once and expires in 24 hours. "
            "If you did not create this account, ignore this email.\n"
        )
    else:
        subject = "Reset your AgentOS password"
        body = (
            "Set a new password for your AgentOS account:\n\n"
            f"{link}\n\n"
            f"The link works once and expires in {RESET_TTL_MINUTES} minutes. "
            "If you did not ask for this, ignore this email. "
            "Your password stays the same.\n"
        )
    return await send_email(db, str(user.get("email") or ""), subject, body, user=user)


async def request_verify_email(db, user: dict) -> dict[str, Any]:
    """Send a verification email to a signed in local account."""
    if demo_suppressed(db, user):
        return {"ok": False, "suppressed": True,
                "error": "Email is disabled in the guest demo. Nothing was sent."}
    if not _is_local_account(db, user):
        return {"ok": False, "error": (
            "This account signs in through an identity provider, which "
            "verifies the email. There is nothing to verify here."
        )}
    if user.get("is_verified"):
        return {"ok": True, "already_verified": True,
                "message": "This email is already verified."}
    if not email_enabled(db):
        return {"ok": False, "email_enabled": False, "error": (
            "Email is not set up on this server, so verification mail "
            "cannot be sent. Ask an admin to copy a verification link."
        )}
    allowed, reason = _send_rate_state(db, str(user["id"]), "verify")
    if not allowed:
        return {"ok": False, "rate_limited": True, "error": reason}
    result = await _send_token_email(db, user, "verify")
    if result["ok"]:
        return {"ok": True, "message": "Verification email sent."}
    return {"ok": False, "error": result.get("error") or "Could not send the email."}


async def request_password_reset(db, email: str) -> dict[str, Any]:
    """Start a reset. The caller answers uniformly when email is on.

    Only local password accounts get mail. Firebase and OIDC accounts
    reset through their provider, and unknown addresses get nothing,
    with the same outward answer either way.
    """
    from app.services import auth_service

    if not email_enabled(db):
        return {"ok": False, "email_enabled": False}
    user = auth_service.get_user_by_email(db, (email or "").strip().lower())
    if user is None or not _is_local_account(db, user):
        return {"ok": True, "email_enabled": True, "sent": False}
    allowed, _reason = _send_rate_state(db, str(user["id"]), "reset")
    if not allowed:
        return {"ok": True, "email_enabled": True, "sent": False, "rate_limited": True}
    result = await _send_token_email(db, user, "reset")
    return {"ok": True, "email_enabled": True, "sent": bool(result["ok"])}


def redeem_verify_token(db, token: str) -> dict:
    """POST redeem: mark the local account verified. Single use."""
    from app.services import auth_service

    row = _find_token(db, token, "verify")
    if row is None:
        raise EmailError(
            "That verification link is invalid, expired, or already used.",
            status_code=400,
        )
    user = auth_service.get_user_by_id(db, str(row["user_id"]))
    if user is None:
        raise EmailError("That verification link is invalid.", status_code=400)
    _consume_token(db, row)
    user["is_verified"] = True
    auth_service._preserve_password_hash(db, user)
    db.set(USERS, user["id"], user)
    return auth_service.normalize_user(user)


async def redeem_reset_token(db, token: str, new_password: str) -> dict:
    """POST redeem: set the new password, kill every session.

    No auto login after a reset. A notice email goes out when email
    is on, best effort.
    """
    from app.core.security import hash_password
    from app.services import auth_service, session_service

    row = _find_token(db, token, "reset")
    if row is None:
        raise EmailError(
            "That reset link is invalid, expired, or already used. "
            "Ask for a fresh one.",
            status_code=400,
        )
    user = auth_service.get_user_by_id(db, str(row["user_id"]))
    if user is None or not _is_local_account(db, user):
        raise EmailError("That reset link is invalid.", status_code=400)
    # Validate before consuming, so a weak password does not burn it.
    try:
        auth_service.validate_local_password(db, new_password)
    except auth_service.AuthError as e:
        raise EmailError(e.message, status_code=e.status_code)
    _consume_token(db, row)
    raw = db.get(USERS, user["id"]) or {}
    raw["password_hash"] = hash_password(new_password)
    raw["failed_login_attempts"] = 0
    db.set(USERS, user["id"], dict(raw))
    session_service.revoke_all_sessions(db, str(user["id"]))
    if email_enabled(db):
        await send_email(
            db,
            str(user.get("email") or ""),
            "Your AgentOS password was changed",
            "Your AgentOS password was just changed with a reset link.\n\n"
            "If this was not you, contact your admin right away.\n",
            user=user,
        )
    return auth_service.normalize_user(user)


def admin_copy_link(db, email: str, purpose: str) -> dict[str, Any]:
    """Mint a one time link for an admin to hand over by hand.

    This is the email off fallback. The raw link is returned once to
    the signed in admin, never to an unauthenticated requester.
    """
    from app.services import auth_service

    if purpose not in ("verify", "reset"):
        raise EmailError("Purpose must be verify or reset.")
    user = auth_service.get_user_by_email(db, (email or "").strip().lower())
    if user is None:
        raise EmailError("No account found with that email.", status_code=404)
    if not _is_local_account(db, user):
        raise EmailError(
            "That account signs in through an identity provider. "
            "Password and verification are handled there."
        )
    if purpose == "verify" and user.get("is_verified"):
        raise EmailError("That email is already verified.")
    token = create_email_token(db, user, purpose)
    ttl = f"{VERIFY_TTL_HOURS} hours" if purpose == "verify" else f"{RESET_TTL_MINUTES} minutes"
    return {
        "email": user.get("email"),
        "purpose": purpose,
        "link": build_link(db, purpose, token),
        "expires_in": ttl,
    }
