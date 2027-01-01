"""Deployment configuration: one posture per install, chosen by the operator.

AgentOS is self-hosted, so the deployment posture is not hard-coded. The
operator picks it in three places, in precedence order (first wins):

1. **Env vars** - ``AGENTOS_MODE``, ``AGENTOS_AUTH_MODE``, ``STORAGE_BACKEND``,
   ``AGENTOS_GUEST_ENABLED``, ``AGENTOS_DEMO_ENABLED``,
   ``AGENTOS_REGISTRATION_OPEN``, ``AGENTOS_GALLERY_PUBLIC``,
   ``AGENTOS_DEFAULT_PROVIDER`` / ``AGENTOS_DEFAULT_MODEL``,
   ``AGENTOS_DEMO_BUDGET_MONTHLY_USD`` / ``AGENTOS_DEMO_BUDGET_DAILY_USD``,
   ``AGENTOS_GUEST_CHAT_PER_MINUTE`` / ``AGENTOS_GUEST_CHAT_PER_HOUR``.
   An env var that is set locks that key: the Admin UI shows it as locked.
2. **Config file** - ``agentos.config.yaml`` at the repo root (or the path
   in ``AGENTOS_CONFIG_FILE``), same keys in snake_case. Operator-managed;
   the Admin UI never writes it.
3. **Admin settings** - one ``deployment_settings/deployment`` doc in the
   active store, changed from the Admin UI (/admin/deployment) or the
   first-run setup (/setup). This is what the UI edits.
4. **Mode defaults** - sane per-mode defaults (see ``MODE_DEFAULTS``).

Modes (copied from the self-hosted pattern Dify, Open WebUI, LibreChat,
n8n, Langflow and Agno converge on):

- ``shared`` (default): Firebase multi-user. First account is a normal
  user; ``FIRST_SUPERUSER_EMAIL`` names the admin. Guest demo on,
  gallery public, registration closed by default (the admin opens it
  from Admin Settings when the instance is meant to be public).
- ``local``: single synthetic user, SQLite, no login, loopback only.
  There is no guest state and no setup.
- ``demo``: public demo. Guest role on, demo workspace seeded, capped
  demo chat on, gallery public. Registration is closed by default:
  anyone who could register could run agents on the instance-wide
  provider key, so the operator opens it deliberately, if at all.
- ``server``: self-hosted multi-user. First-admin setup at /setup:
  the operator nominates the admin email and picks the toggles; the
  admin claims it on first sign-in. Registration closes after setup
  unless the operator opens it; guest/demo off unless enabled.

Auth modes: ``local`` (no login), ``first-admin`` (setup nominates the
admin), ``shared`` (Firebase). SSO is an extra login path on top of the
mode (generic OIDC, see app/services/sso.py), configured with
AGENTOS_SSO_* env vars or the Admin UI - not an auth mode.

One config module (B14): this file is the only place that resolves a
deployment setting to its effective value. Raw env vars are only
*declared* in ``app/core/config.py`` (the pydantic ``Settings`` fields,
which is how env parsing stays typed); nothing else reads an env var
or a default for a setting in ``SETTING_KEYS`` - callers read the
resolved value here (``effective_values`` / ``get_effective_settings``)
or the one default-model resolver below. Precedence, highest first:

1. env var (``AGENTOS_*`` on ``Settings``; an empty string counts as unset)
2. config file (``agentos.config.yaml``, see ``load_config_file``)
3. saved admin setting (the ``deployment_settings/deployment`` doc)
4. mode default (``MODE_DEFAULTS`` for the effective mode)

Local mode forces guest/demo/registration off regardless of the other
layers. When ``AGENTOS_ENABLE_PERSISTENT_CONFIG=false`` the saved layer
is skipped entirely. The same order is what ``resolve_default_model``
uses for the default model: env ``AGENTOS_DEFAULT_MODEL`` beats the
file beats the saved value beats the mode default.
"""

import logging
import os
from pathlib import Path
from typing import Any

from app.core.collections import DEPLOYMENT_SETTINGS, USERS
from app.core.config import settings

logger = logging.getLogger(__name__)

DEPLOYMENT_DOC_ID = "deployment"

# The wizard-chosen mode, stored in the DB (instance.mode). Env
# AGENTOS_MODE pre-sets the wizard choice and wins when set; otherwise
# the stored mode governs the posture (auth/guest/demo/registration
# defaults). Storage backend stays env-only: switching it never migrates
# data, so it is not a UI toggle.
MODE_KEY = "mode"
VALID_MODES = ("shared", "local", "demo", "server", "hosted")

# Setting keys the operator can change (env / file / admin UI).
SETTING_KEYS = (
    "guest_enabled",
    "demo_enabled",
    "registration_open",
    "gallery_public",
    "default_provider",
    "default_model",
    "demo_budget_monthly_usd",
    "demo_budget_daily_usd",
    "guest_chat_per_minute",
    "guest_chat_per_hour",
    "password_min_length",
    "session_timeout_hours",
    "max_sessions_per_user",
    "allow_user_provider_keys",
    "artifact_max_size_mb",
    "telemetry_retention_days",
    "audit_retention_days",
    "instance_name",
    "instance_tagline",
    "demo_reset_enabled",
    "sso_enabled",
    "sso_issuer_url",
    "sso_client_id",
    "sso_scopes",
    "sso_display_name",
    "require_2fa",
    "otel_enabled",
)

# Env var (on Settings) for each key. None means "no env var for this key".
ENV_FOR_KEY = {
    "guest_enabled": "AGENTOS_GUEST_ENABLED",
    "demo_enabled": "AGENTOS_DEMO_ENABLED",
    "registration_open": "AGENTOS_REGISTRATION_OPEN",
    "gallery_public": "AGENTOS_GALLERY_PUBLIC",
    "default_provider": "AGENTOS_DEFAULT_PROVIDER",
    "default_model": "AGENTOS_DEFAULT_MODEL",
    "demo_budget_monthly_usd": "AGENTOS_DEMO_BUDGET_MONTHLY_USD",
    "demo_budget_daily_usd": "AGENTOS_DEMO_BUDGET_DAILY_USD",
    "guest_chat_per_minute": "AGENTOS_GUEST_CHAT_PER_MINUTE",
    "guest_chat_per_hour": "AGENTOS_GUEST_CHAT_PER_HOUR",
    # New keys have no env var: saved/file/default only.
    "password_min_length": None,
    "session_timeout_hours": None,
    "max_sessions_per_user": None,
    "allow_user_provider_keys": None,
    "artifact_max_size_mb": None,
    "telemetry_retention_days": None,
    "audit_retention_days": None,
    "instance_name": None,
    "instance_tagline": None,
    "demo_reset_enabled": None,
    "sso_enabled": "AGENTOS_SSO_ENABLED",
    "sso_issuer_url": "AGENTOS_SSO_ISSUER_URL",
    "sso_client_id": "AGENTOS_SSO_CLIENT_ID",
    # The OIDC client secret has no settings key at all: it is env-only
    # (AGENTOS_SSO_CLIENT_SECRET), never stored in the DB, never returned.
    "sso_scopes": "AGENTOS_SSO_SCOPES",
    "sso_display_name": "AGENTOS_SSO_DISPLAY_NAME",
    "require_2fa": "AGENTOS_REQUIRE_2FA",
    "otel_enabled": "OTEL_ENABLED",
}

# The one built-in default model. Every other module that needs the
# default model imports this constant (schema/ORM/template defaults)
# or calls resolve_default_model below (runtime fallbacks); the literal
# lives nowhere else.
DEFAULT_MODEL = "gpt-4o"


def resolve_default_model(db=None) -> str:
    """The instance default model, resolved through the one precedence.

    Env ``AGENTOS_DEFAULT_MODEL`` beats the config file beats the saved
    admin setting beats the mode default (``MODE_DEFAULTS``). ``db`` is
    the store handle when the caller has one; without it only the env /
    file / mode-default layers apply. The provider default is a
    different question (which model a given provider serves) and is not
    resolved here.
    """
    try:
        value = effective_values(db).get("default_model")
    except Exception:
        value = None
    if value:
        return str(value)
    return DEFAULT_MODEL


def resolve_default_provider(db=None) -> str | None:
    """The instance default provider, resolved through the one precedence.

    Same layers as :func:`resolve_default_model`: env
    ``AGENTOS_DEFAULT_PROVIDER`` beats the config file beats the saved
    admin setting beats the mode default (``MODE_DEFAULTS``). Returns
    the provider slug (for example ``"openai"``), or None when no layer
    names one. This is the one resolver for the setting; the provider
    chain calls it from exactly one place
    (``mcp_service._resolve_provider_chain``), so the setting is read
    in one place and nowhere else.
    """
    try:
        value = effective_values(db).get("default_provider")
    except Exception:
        return None
    if not value:
        return None
    slug = str(value).strip().lower()
    return slug or None


# Sane per-mode defaults. The public demo (shared/demo) keeps guest
# and demo on because the Heroku demo is the funnel, but registration
# is closed in every mode by default: an open signup lets anyone run
# agents on the instance-wide provider key. An operator who wants
# public signup opens it from Admin Settings (or the setup wizard),
# which stores the choice, so existing instances that already opened
# it are untouched by this default.
MODE_DEFAULTS: dict[str, dict[str, Any]] = {
    "shared": {
        "guest_enabled": True,
        "demo_enabled": True,
        "registration_open": False,
        "gallery_public": True,
        "default_provider": "openai",
        "default_model": DEFAULT_MODEL,
        "demo_budget_monthly_usd": 25.0,
        "demo_budget_daily_usd": 5.0,
        "guest_chat_per_minute": 5,
        "guest_chat_per_hour": 20,
        "password_min_length": 8,
        "session_timeout_hours": 24,
        "max_sessions_per_user": 5,
        "allow_user_provider_keys": False,
        "artifact_max_size_mb": 10,
        "telemetry_retention_days": 90,
        "audit_retention_days": 90,
        "instance_name": "AgentOS",
        "instance_tagline": "",
        "demo_reset_enabled": True,
        "sso_enabled": False,
        "sso_issuer_url": "",
        "sso_client_id": "",
        "sso_scopes": "openid email profile",
        "sso_display_name": "SSO",
        "require_2fa": False,
        "otel_enabled": False,
    },
    "local": {
        "guest_enabled": False,
        "demo_enabled": False,
        "registration_open": False,
        "gallery_public": True,
        "default_provider": "openai",
        "default_model": DEFAULT_MODEL,
        "demo_budget_monthly_usd": 25.0,
        "demo_budget_daily_usd": 5.0,
        "guest_chat_per_minute": 5,
        "guest_chat_per_hour": 20,
        "password_min_length": 8,
        "session_timeout_hours": 24,
        "max_sessions_per_user": 5,
        "allow_user_provider_keys": False,
        "artifact_max_size_mb": 10,
        "telemetry_retention_days": 90,
        "audit_retention_days": 90,
        "instance_name": "AgentOS",
        "instance_tagline": "",
        "demo_reset_enabled": True,
        "sso_enabled": False,
        "sso_issuer_url": "",
        "sso_client_id": "",
        "sso_scopes": "openid email profile",
        "sso_display_name": "SSO",
        "require_2fa": False,
        "otel_enabled": False,
    },
    "demo": {
        "guest_enabled": True,
        "demo_enabled": True,
        "registration_open": False,
        "gallery_public": True,
        "default_provider": "agentrouter",
        "default_model": "deepseek/deepseek-v4-flash",
        "demo_budget_monthly_usd": 25.0,
        "demo_budget_daily_usd": 5.0,
        "guest_chat_per_minute": 5,
        "guest_chat_per_hour": 20,
        "password_min_length": 8,
        "session_timeout_hours": 24,
        "max_sessions_per_user": 5,
        "allow_user_provider_keys": False,
        "artifact_max_size_mb": 10,
        "telemetry_retention_days": 90,
        "audit_retention_days": 90,
        "instance_name": "AgentOS",
        "instance_tagline": "",
        "demo_reset_enabled": True,
        "sso_enabled": False,
        "sso_issuer_url": "",
        "sso_client_id": "",
        "sso_scopes": "openid email profile",
        "sso_display_name": "SSO",
        "require_2fa": False,
        "otel_enabled": False,
    },
    "hosted": {
        "guest_enabled": True,
        "demo_enabled": True,
        "registration_open": False,
        "gallery_public": True,
        "default_provider": "agentrouter",
        "default_model": "deepseek/deepseek-v4-flash",
        "demo_budget_monthly_usd": 25.0,
        "demo_budget_daily_usd": 5.0,
        "guest_chat_per_minute": 5,
        "guest_chat_per_hour": 20,
        "password_min_length": 8,
        "session_timeout_hours": 24,
        "max_sessions_per_user": 5,
        "allow_user_provider_keys": False,
        "artifact_max_size_mb": 10,
        "telemetry_retention_days": 90,
        "audit_retention_days": 90,
        "instance_name": "AgentOS",
        "instance_tagline": "",
        "demo_reset_enabled": True,
        "sso_enabled": False,
        "sso_issuer_url": "",
        "sso_client_id": "",
        "sso_scopes": "openid email profile",
        "sso_display_name": "SSO",
        "require_2fa": False,
        "otel_enabled": False,
    },
    "server": {
        "guest_enabled": False,
        "demo_enabled": False,
        "registration_open": False,
        "gallery_public": True,
        "default_provider": "openai",
        "default_model": DEFAULT_MODEL,
        "demo_budget_monthly_usd": 25.0,
        "demo_budget_daily_usd": 5.0,
        "guest_chat_per_minute": 5,
        "guest_chat_per_hour": 20,
        "password_min_length": 8,
        "session_timeout_hours": 24,
        "max_sessions_per_user": 5,
        "allow_user_provider_keys": False,
        "artifact_max_size_mb": 10,
        "telemetry_retention_days": 90,
        "audit_retention_days": 90,
        "instance_name": "AgentOS",
        "instance_tagline": "",
        "demo_reset_enabled": True,
        "sso_enabled": False,
        "sso_issuer_url": "",
        "sso_client_id": "",
        "sso_scopes": "openid email profile",
        "sso_display_name": "SSO",
        "require_2fa": False,
        "otel_enabled": False,
    },
}


def _config_file_path() -> Path | None:
    """Path of the YAML config file, if one exists to read."""
    configured = (settings.AGENTOS_CONFIG_FILE or "").strip()
    if configured:
        path = Path(configured)
        if not path.is_absolute():
            path = Path(__file__).resolve().parents[3] / path
        return path if path.exists() else None
    candidate = Path(__file__).resolve().parents[3] / "agentos.config.yaml"
    return candidate if candidate.exists() else None


_config_file_cache: dict[str, Any] | None = None
_config_file_cache_path: Path | None = None


def load_config_file(force: bool = False) -> dict[str, Any]:
    """Load the YAML config file (cached; only known keys are kept).

    Missing file, bad YAML or unknown keys never break startup: they log
    a warning and the file is treated as empty.
    """
    global _config_file_cache, _config_file_cache_path
    path = _config_file_path()
    if not force and _config_file_cache is not None and _config_file_cache_path == path:
        return _config_file_cache
    data: dict[str, Any] = {}
    if path is not None:
        try:
            import yaml

            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if not isinstance(raw, dict):
                raise ValueError("top level must be a mapping")
            data = {
                k: v
                for k, v in raw.items()
                if k in SETTING_KEYS or k in ("mode", "auth_mode")
            }
        except Exception as e:
            logger.warning(f"Ignoring config file {path}: {e}")
            data = {}
    _config_file_cache = data
    _config_file_cache_path = path
    return data


def reset_config_file_cache() -> None:
    """Drop the cached config file (tests)."""
    global _config_file_cache, _config_file_cache_path
    _config_file_cache = None
    _config_file_cache_path = None


def _env_value(key: str) -> Any:
    """The env-var value for a key, or None when unset.

    Empty strings count as unset (a bare ``AGENTOS_DEFAULT_MODEL=`` in a
    .env file must not lock the key to empty).
    """
    attr = ENV_FOR_KEY.get(key)
    if not attr:
        return None
    value = getattr(settings, attr, None)
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _coerce(key: str, value: Any) -> Any:
    """Coerce a file/stored value to the key's type (bool/float/int/str)."""
    defaults = MODE_DEFAULTS["shared"]
    default = defaults[key]
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)
    if isinstance(default, float):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default
    if isinstance(default, int):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default
    return str(value)


def get_stored_settings(db) -> dict[str, Any]:
    """The admin-saved settings doc (empty when never saved)."""
    if db is None:
        return {}
    try:
        doc = db.get(DEPLOYMENT_SETTINGS, DEPLOYMENT_DOC_ID)
    except Exception as e:
        logger.warning(f"Deployment settings read skipped: {e}")
        return {}
    if not doc:
        return {}
    return {
        k: v
        for k, v in dict(doc).items()
        if k in SETTING_KEYS
        or k
        in (
            "admin_email",
            "admin_name",
            "setup_completed_at",
            "setup_completed",
            MODE_KEY,
        )
    }


def raw_stored_doc(db) -> dict[str, Any]:
    """The full deployment doc, including keys owned by other settings
    surfaces (object storage, email). Writers must merge into this,
    never into the filtered get_stored_settings view, or saving one
    surface would wipe the keys of another."""
    if db is None:
        return {}
    try:
        doc = db.get(DEPLOYMENT_SETTINGS, DEPLOYMENT_DOC_ID)
    except Exception as e:
        logger.warning(f"Deployment settings read skipped: {e}")
        return {}
    return dict(doc) if doc else {}


def get_stored_mode(db) -> str | None:
    """The wizard-chosen mode from the DB, if any."""
    mode = (get_stored_settings(db).get(MODE_KEY) or "").strip().lower()
    return mode if mode in VALID_MODES else None


def effective_mode(db=None) -> str:
    """The mode that governs posture defaults: explicit env wins, else
    the wizard-stored mode, else the boot default (shared)."""
    if os.environ.get("AGENTOS_MODE") or os.environ.get("LOCAL_MODE"):
        try:
            return settings.mode
        except ValueError:
            return "shared"
    if db is not None:
        stored = get_stored_mode(db)
        if stored:
            return stored
    try:
        return settings.mode
    except ValueError:
        return "shared"


def is_setup_completed(db) -> bool:
    """True once first-run setup finished (wizard or headless bootstrap).

    Grandfathered installs with a superuser but no flag count as done:
    setup is a once-per-install step, and an existing admin proves the
    operator already set the instance up.
    """
    stored = get_stored_settings(db)
    if stored.get("setup_completed"):
        return True
    try:
        rows = db.query(USERS) if db is not None else []
    except Exception:
        rows = []
    return any(bool(r.get("is_superuser")) for r in rows)


def mark_setup_completed(db) -> None:
    """Persist setup_completed (and invalidate the setup token)."""
    from app.core import setup_token
    from app.core.db import now_iso

    doc = raw_stored_doc(db)
    doc["setup_completed"] = True
    doc["setup_completed_at"] = now_iso()
    db.set(DEPLOYMENT_SETTINGS, DEPLOYMENT_DOC_ID, doc)
    setup_token.invalidate_setup_token()


def get_effective_settings(db=None) -> dict[str, Any]:
    """Resolve every setting with its source.

    Returns ``{key: {"value": ..., "source": "env"|"file"|"saved"|"default"}}``.
    Precedence: env > file > saved admin setting > mode default. Local
    mode forces guest/demo/registration off regardless of the other
    layers: there is no anonymous state on a single-user server. When
    AGENTOS_ENABLE_PERSISTENT_CONFIG=false the DB layer is skipped
    entirely (env wins, UI edits are not saved - Open WebUI rule).
    """
    mode = effective_mode(db)
    try:
        local = settings.is_local_mode
    except ValueError:
        local = False
    defaults = MODE_DEFAULTS.get(mode, MODE_DEFAULTS["shared"])
    file_values = load_config_file()
    stored = (
        get_stored_settings(db) if settings.AGENTOS_ENABLE_PERSISTENT_CONFIG else {}
    )
    resolved: dict[str, Any] = {}
    for key in SETTING_KEYS:
        env_value = _env_value(key)
        if env_value is not None:
            resolved[key] = {"value": _coerce(key, env_value), "source": "env"}
        elif key in file_values:
            resolved[key] = {"value": _coerce(key, file_values[key]), "source": "file"}
        elif key in stored:
            resolved[key] = {"value": _coerce(key, stored[key]), "source": "saved"}
        else:
            resolved[key] = {"value": defaults[key], "source": "default"}
    # Product name is AgentOS. The old default instance name was
    # saved into stored settings on existing installs, so an exact
    # match is the legacy default, not an operator choice, and
    # resolves to the current default. Any other saved name stands.
    if resolved.get("instance_name", {}).get("value") == "AgentOS Studio":
        resolved["instance_name"] = {"value": "AgentOS", "source": "default"}
    if local:
        for key in ("guest_enabled", "demo_enabled", "registration_open"):
            resolved[key] = {"value": False, "source": "local-mode"}
    return resolved


def effective_values(db=None) -> dict[str, Any]:
    """Plain ``{key: value}`` view of :func:`get_effective_settings`."""
    return {k: v["value"] for k, v in get_effective_settings(db).items()}


def is_guest_enabled(db=None) -> bool:
    """Whether unauthenticated guests get the read-only guest role."""
    return bool(effective_values(db).get("guest_enabled", False))


def is_demo_enabled(db=None) -> bool:
    """Whether the public demo workspace + demo chat are on."""
    return bool(effective_values(db).get("demo_enabled", False))


def is_hosted_mode(db=None) -> bool:
    """True only on the demo/hosted deployment (mode demo or hosted).

    This is the one gate for the hosted free tier: signup, credits,
    caps, waitlist and suspend exist only here. Personal (shared),
    local and server self-host are never hosted, whatever switches
    or registration settings are stored there.
    """
    return effective_mode(db) in ("demo", "hosted")


def is_registration_open(db=None) -> bool:
    """Whether a brand-new user may sign up (first sign-in creates them)."""
    return bool(effective_values(db).get("registration_open", True))


def is_gallery_public(db=None) -> bool:
    """Whether the gallery lists without a login."""
    return bool(effective_values(db).get("gallery_public", True))


def is_demo_reset_enabled(db=None) -> bool:
    """Whether the hourly demo reset loop may run.

    Both flags must be on: demo mode itself, and the operator's reset
    switch (default True). A manual superuser POST /demo/reset is
    unaffected by this flag.
    """
    values = effective_values(db)
    return bool(values.get("demo_enabled", False)) and bool(
        values.get("demo_reset_enabled", True)
    )


def user_may_write_provider_keys(db, user) -> bool:
    """Whether this user may overwrite instance provider keys.

    Superusers always may. Anyone else only when the operator turned on
    allow_user_provider_keys (default False). Workspace provider
    overrides are a separate path and are not gated here.
    """
    is_super = (
        user.get("is_superuser")
        if isinstance(user, dict)
        else bool(getattr(user, "is_superuser", False))
    )
    if is_super:
        return True
    return bool(effective_values(db).get("allow_user_provider_keys", False))


def save_stored_settings(db, updates: dict[str, Any]) -> dict[str, Any]:
    """Persist admin-chosen settings (only known keys, coerced).

    Keys locked by env or file are refused: the caller must unset the
    env/file value first. When AGENTOS_ENABLE_PERSISTENT_CONFIG=false
    nothing is saved at all (env is authoritative - Open WebUI rule).
    Returns the stored doc.
    """
    from app.core.db import now_iso

    if not settings.AGENTOS_ENABLE_PERSISTENT_CONFIG:
        raise ValueError(
            "Persistent config is disabled (AGENTOS_ENABLE_PERSISTENT_CONFIG=false): "
            "env vars are authoritative and Admin UI edits are NOT saved. "
            "Set it to true to let the Admin UI own these settings."
        )
    known = {k: _coerce(k, v) for k, v in updates.items() if k in SETTING_KEYS}
    locked = [k for k in known if _env_value(k) is not None or k in load_config_file()]
    if locked:
        raise ValueError(
            "These settings are locked by env var or config file, unset it there first: "
            + ", ".join(sorted(locked))
        )
    doc = raw_stored_doc(db)
    doc.update(known)
    doc["updated_at"] = now_iso()
    db.set(DEPLOYMENT_SETTINGS, DEPLOYMENT_DOC_ID, doc)
    return get_stored_settings(db)


def reset_stored_settings(db) -> None:
    """Wipe the stored deployment settings (lock-out recovery).

    One-shot, driven by AGENTOS_RESET_SETTINGS_ON_START at boot. The
    operator must unset the flag afterwards, or the next boot wipes again.
    """
    try:
        db.delete(DEPLOYMENT_SETTINGS, DEPLOYMENT_DOC_ID)
    except Exception as e:
        logger.warning(f"Deployment settings reset skipped: {e}")


def get_admin_email(db) -> str | None:
    """Email nominated as admin by first-run setup (if any)."""
    stored = get_stored_settings(db)
    email = (stored.get("admin_email") or "").strip()
    return email or None
