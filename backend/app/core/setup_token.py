"""First-run setup token (Grist boot-key / Dify INIT_PASSWORD pattern).

``/setup`` is the only way to create the first admin, so it must be gated:
the first visitor without the token sees "setup locked", not an
admin-creation form (no first-visitor-wins race). The token comes from,
in order:

1. ``AGENTOS_SETUP_TOKEN`` env (or ``AGENTOS_INIT_PASSWORD`` — Dify's name).
2. A generated token, created once on first boot, persisted to
   ``backend/data/.setup-token`` (0600) so it survives restarts, and
   printed in the startup logs for the operator to copy.
3. Nothing — when setup is already complete the token is invalidated
   (the file is deleted) and ``/setup`` answers 403.

Headless installs skip the wizard entirely via ``AGENTOS_ADMIN_EMAIL``
(+ ``AGENTOS_ADMIN_NAME``): the admin email is nominated, signup closes,
and setup is marked complete. AgentOS auth is Firebase-owned, so the
password lives in Firebase, not here — there is deliberately no
``AGENTOS_ADMIN_PASSWORD``: if it is set, startup refuses with a clear
error instead of silently ignoring it.
"""

import logging
import os
import secrets
from pathlib import Path

logger = logging.getLogger(__name__)

TOKEN_FILE = Path(__file__).resolve().parents[2] / "data" / ".setup-token"


def _env_token() -> str | None:
    for name in ("AGENTOS_SETUP_TOKEN", "AGENTOS_INIT_PASSWORD"):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return None


def get_setup_token() -> str | None:
    """The current setup token, generating + persisting one if needed.

    Returns None when setup is already complete (callers check that
    first). The generated token is also returned so startup can log it.
    """
    env_token = _env_token()
    if env_token:
        return env_token
    try:
        if TOKEN_FILE.exists():
            token = TOKEN_FILE.read_text(encoding="utf-8").strip()
            if token:
                return token
        token = secrets.token_urlsafe(32)
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(token, encoding="utf-8")
        try:
            os.chmod(TOKEN_FILE, 0o600)
        except OSError:
            pass
        return token
    except OSError as e:
        logger.warning(f"Could not persist setup token: {e}")
        return secrets.token_urlsafe(32)


def token_source() -> str:
    """Where the setup token came from ('env' or 'generated')."""
    return "env" if _env_token() else "generated"


def invalidate_setup_token() -> None:
    """Delete the persisted token after setup completes (single-use)."""
    try:
        TOKEN_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def check_setup_token(provided: str | None) -> bool:
    """Constant-time check of a presented setup token (env or generated)."""
    import hmac

    expected = get_setup_token()
    if not expected or not provided:
        return False
    return hmac.compare_digest(provided.strip(), expected)
