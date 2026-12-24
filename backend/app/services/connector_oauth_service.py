"""One-click connector OAuth (#415): host app once, member clicks Connect.

The host (superuser) registers one OAuth app per provider, either in
env (``AGENTOS_CONNECTOR_<PROVIDER>_CLIENT_ID/SECRET``, env wins) or
in Settings, where the pair is stored as one Fernet-encrypted blob
via ``secret_service``. The client secret never leaves the server:
no function here returns it except :func:`app_credentials`, whose
callers are the token exchange / refresh / revoke paths and the
Google handler credential injection in ``connector_service``. Public
status carries only configured/source, a masked client-id hint, the
env names an admin would set, and the redirect URI to register.

Flow: a workspace Member+ starts the flow, gets the provider
authorize URL (state + PKCE where the provider supports it), grants
permission with their own account, and the provider redirects to the
single callback. State is random, hashed at rest, single-use, bound
to workspace + member + connector, and expires in 10 minutes. The
callback trades the code server-side and stores the member's token
encrypted on their connection (see ``connector_service``); for
Google only the refresh token is stored, the host app credentials
are injected at call time and never copied onto the connection.

Providers are data, not code paths: adding one is a new entry in
``PROVIDERS`` plus its env pair in config.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets as _secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode

from app.core.collections import CONNECTOR_OAUTH_APPS, CONNECTOR_OAUTH_STATES
from app.core.config import settings
from app.core.db import AnyDB, now_iso, stamp
from app.services import secret_service
from app.services.connectors import sdk as connector_sdk
from app.services.connectors.sdk import ConnectorError

logger = logging.getLogger(__name__)

STATE_TTL_SECONDS = 600
CALLBACK_PATH = "/connectors/oauth/callback"


@dataclass(frozen=True)
class OAuthProvider:
    connector_id: str
    authorize_url: str
    token_url: str
    scopes: tuple[str, ...]
    # Credential key the access token lands under on the connection,
    # matching what the connector handlers already read.
    token_cred_key: str
    pkce: bool = True
    extra_authorize_params: tuple[tuple[str, str], ...] = ()
    # Slack wants bot scopes in `scope` too (same param); Google and
    # GitHub take space/comma joined scopes. scope_separator covers it.
    scope_separator: str = " "
    identity_url: str = ""


PROVIDERS: dict[str, OAuthProvider] = {
    "google": OAuthProvider(
        connector_id="google",
        authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
        token_url="https://oauth2.googleapis.com/token",
        scopes=(
            "openid",
            "email",
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.send",
            "https://www.googleapis.com/auth/calendar",
            "https://www.googleapis.com/auth/drive.readonly",
            "https://www.googleapis.com/auth/spreadsheets.readonly",
        ),
        # Google handlers refresh per call; the stored credential is
        # the refresh token, host client id/secret injected at runtime.
        token_cred_key="refresh_token",
        extra_authorize_params=(
            ("access_type", "offline"),
            ("prompt", "consent"),
        ),
        identity_url="https://openidconnect.googleapis.com/v1/userinfo",
    ),
    "github": OAuthProvider(
        connector_id="github",
        authorize_url="https://github.com/login/oauth/authorize",
        token_url="https://github.com/login/oauth/access_token",
        scopes=("repo", "read:user"),
        token_cred_key="token",
        identity_url="https://api.github.com/user",
    ),
    "slack": OAuthProvider(
        connector_id="slack",
        authorize_url="https://slack.com/oauth/v2/authorize",
        token_url="https://slack.com/api/oauth.v2.access",
        scopes=("channels:read", "chat:write"),
        token_cred_key="bot_token",
        pkce=False,
        scope_separator=",",
    ),
}


def provider_for(connector_id: str) -> OAuthProvider | None:
    return PROVIDERS.get(str(connector_id or ""))


def env_names(connector_id: str) -> tuple[str, str]:
    upper = str(connector_id).upper()
    return (
        f"AGENTOS_CONNECTOR_{upper}_CLIENT_ID",
        f"AGENTOS_CONNECTOR_{upper}_CLIENT_SECRET",
    )


def redirect_uri(public_base: str) -> str:
    """The one callback URL the host registers with every provider."""
    base = (public_base or "").rstrip("/")
    return f"{base}{settings.API_V1_PREFIX}{CALLBACK_PATH}"


# ─── Host app config (env wins, else Settings-stored encrypted) ────


def _env_credentials(connector_id: str) -> tuple[str, str]:
    id_name, secret_name = env_names(connector_id)
    return (
        str(getattr(settings, id_name, "") or "").strip(),
        str(getattr(settings, secret_name, "") or "").strip(),
    )


def _stored_credentials(db: AnyDB, connector_id: str) -> tuple[str, str]:
    row = db.get(CONNECTOR_OAUTH_APPS, str(connector_id))
    blob = (row or {}).get("encrypted_app")
    if not blob:
        return "", ""
    try:
        parsed = json.loads(secret_service.decrypt_value(blob))
    except Exception:
        logger.warning(
            "connector oauth app undecryptable provider=%s", connector_id
        )
        return "", ""
    if not isinstance(parsed, dict):
        return "", ""
    return (
        str(parsed.get("client_id") or "").strip(),
        str(parsed.get("client_secret") or "").strip(),
    )


def app_credentials(db: AnyDB, connector_id: str) -> tuple[str, str, str]:
    """(client_id, client_secret, source) - server-side callers only.

    source is "env", "settings" or "" (not configured). Never put the
    secret (or the full client id) in a response, log or export.
    """
    client_id, client_secret = _env_credentials(connector_id)
    if client_id and client_secret:
        return client_id, client_secret, "env"
    client_id, client_secret = _stored_credentials(db, connector_id)
    if client_id and client_secret:
        return client_id, client_secret, "settings"
    return "", "", ""


def public_status(db: AnyDB, connector_id: str, public_base: str = "") -> dict:
    """What a card / Settings may show. No secret, masked client id."""
    provider = provider_for(connector_id)
    if provider is None:
        return {"supported": False, "configured": False}
    client_id, _secret, source = app_credentials(db, connector_id)
    id_name, secret_name = env_names(connector_id)
    return {
        "supported": True,
        "configured": bool(source),
        "source": source or None,
        "client_id_hint": f"…{client_id[-4:]}" if len(client_id) >= 4 else None,
        "env": [id_name, secret_name],
        "redirect_uri": redirect_uri(public_base) if public_base else None,
        "scopes": list(provider.scopes),
    }


def set_app(db: AnyDB, connector_id: str, client_id: str, client_secret: str,
            user_id: str | None = None) -> dict:
    """Store the host app from Settings, encrypted. Superuser route only."""
    if provider_for(connector_id) is None:
        raise ConnectorError("Connector has no OAuth app", status_code=404)
    client_id = str(client_id or "").strip()
    client_secret = str(client_secret or "").strip()
    if not client_id or not client_secret:
        raise ConnectorError(
            "Client ID and client secret are both required", status_code=400
        )
    if _env_credentials(connector_id)[0] and _env_credentials(connector_id)[1]:
        raise ConnectorError(
            "This provider is configured in env; env wins over Settings. "
            "Change the env vars instead.",
            status_code=409,
        )
    row = stamp({
        "id": str(connector_id),
        "connector_id": str(connector_id),
        "encrypted_app": secret_service.encrypt_value(json.dumps({
            "client_id": client_id,
            "client_secret": client_secret,
        })),
        "updated_by": str(user_id) if user_id else None,
    })
    db.set(CONNECTOR_OAUTH_APPS, str(connector_id), row)
    logger.info("connector oauth app set provider=%s", connector_id)
    return public_status(db, connector_id)


def delete_app(db: AnyDB, connector_id: str) -> dict:
    if provider_for(connector_id) is None:
        raise ConnectorError("Connector has no OAuth app", status_code=404)
    if _env_credentials(connector_id)[0] and _env_credentials(connector_id)[1]:
        raise ConnectorError(
            "This provider is configured in env; remove the env vars instead.",
            status_code=409,
        )
    db.delete(CONNECTOR_OAUTH_APPS, str(connector_id))
    logger.info("connector oauth app removed provider=%s", connector_id)
    return public_status(db, connector_id)


# ─── Flow start / callback ─────────────────────────────────────────


def _state_id(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


def start_flow(db: AnyDB, workspace_id: str, connector_id: str,
               user_id: str, public_base: str) -> dict:
    """Member one-click start: returns the provider authorize URL."""
    provider = provider_for(connector_id)
    if provider is None:
        raise ConnectorError(
            "This connector has no one-click OAuth; connect it with your own key.",
            status_code=400,
        )
    client_id, _secret, source = app_credentials(db, connector_id)
    if not source:
        id_name, secret_name = env_names(connector_id)
        raise ConnectorError(
            f"One-click {connector_id} is not set up on this host yet. "
            f"An admin sets {id_name} and {secret_name} (or the app in "
            "Settings), then members connect in one click. "
            "Your own key still works as a fallback.",
            status_code=409,
        )
    state = _secrets.token_urlsafe(32)
    verifier = _secrets.token_urlsafe(48) if provider.pkce else ""
    uri = redirect_uri(public_base)
    _sweep_expired(db)
    db.set(CONNECTOR_OAUTH_STATES, _state_id(state), stamp({
        "id": _state_id(state),
        "connector_id": connector_id,
        "workspace_id": str(workspace_id),
        "user_id": str(user_id),
        "redirect_uri": uri,
        "code_verifier": verifier or None,
        "expires_at_epoch": time.time() + STATE_TTL_SECONDS,
    }))
    params: dict[str, str] = {
        "client_id": client_id,
        "redirect_uri": uri,
        "response_type": "code",
        "scope": provider.scope_separator.join(provider.scopes),
        "state": state,
    }
    params.update(dict(provider.extra_authorize_params))
    if verifier:
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()
        ).rstrip(b"=").decode()
        params["code_challenge"] = challenge
        params["code_challenge_method"] = "S256"
    return {
        "authorize_url": f"{provider.authorize_url}?{urlencode(params)}",
        "connector_id": connector_id,
    }


def _sweep_expired(db: AnyDB) -> None:
    try:
        now = time.time()
        for row in db.query(CONNECTOR_OAUTH_STATES):
            if float(row.get("expires_at_epoch") or 0) < now:
                db.delete(CONNECTOR_OAUTH_STATES, str(row["id"]))
    except Exception:
        pass  # best effort; expiry is also checked on callback


def pop_state(db: AnyDB, state: str) -> dict:
    """Consume the state row (single-use) or raise. Hash lookup only."""
    if not state:
        raise ConnectorError("Missing OAuth state", status_code=400)
    row = db.get(CONNECTOR_OAUTH_STATES, _state_id(state))
    if row is None:
        raise ConnectorError(
            "This connect link is invalid or already used. Start again "
            "from the Connectors page.",
            status_code=400,
        )
    db.delete(CONNECTOR_OAUTH_STATES, _state_id(state))
    if float(row.get("expires_at_epoch") or 0) < time.time():
        raise ConnectorError(
            "This connect link expired. Start again from the Connectors page.",
            status_code=400,
        )
    return row


async def _post_token(provider: OAuthProvider, data: dict,
                      secrets_to_redact: list[str]) -> dict:
    """POST a token endpoint; JSON or form reply, secrets redacted."""
    try:
        async with connector_sdk._async_client_factory(timeout=30.0) as client:
            response = await client.request(
                "POST", provider.token_url,
                headers={"Accept": "application/json"},
                data=data,
            )
    except Exception as exc:
        raise ConnectorError(
            f"{provider.connector_id} token request failed: "
            f"{exc.__class__.__name__}",
            status_code=502, retryable=True,
        ) from None
    text = response.text or ""
    try:
        parsed = json.loads(text) if text.strip() else {}
    except Exception:
        parsed = dict(parse_qsl(text))
    if not isinstance(parsed, dict):
        parsed = {}
    error = parsed.get("error")
    if response.status_code >= 400 or error:
        detail = connector_sdk.redact_text(
            parsed.get("error_description") or error or f"HTTP {response.status_code}",
            secrets_to_redact,
        )[:300]
        raise ConnectorError(
            f"{provider.connector_id} refused the token exchange: {detail}",
            status_code=400,
        )
    return parsed


def _expiry_iso(expires_in) -> str | None:
    try:
        seconds = int(expires_in)
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


async def _identity_label(provider: OAuthProvider, access_token: str,
                          token_payload: dict) -> str | None:
    """Best-effort account label (email / login / team). Never fatal."""
    if provider.connector_id == "slack":
        team = (token_payload.get("team") or {}).get("name")
        user = (token_payload.get("authed_user") or {}).get("id")
        return str(team or user) if (team or user) else None
    if not provider.identity_url or not access_token:
        return None
    try:
        async with connector_sdk._async_client_factory(timeout=15.0) as client:
            response = await client.request(
                "GET", provider.identity_url,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/json",
                },
            )
        data = response.json()
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    label = data.get("email") or data.get("login") or data.get("name")
    return str(label)[:200] if label else None


async def exchange_code(db: AnyDB, state_row: dict, code: str) -> dict:
    """Trade the callback code for the member's token, server-side.

    Returns credentials ready for ``connector_service.connect`` plus
    connection metadata. Raises ConnectorError with a plain message;
    the secret and code never appear in it.
    """
    connector_id = str(state_row.get("connector_id") or "")
    provider = provider_for(connector_id)
    if provider is None:
        raise ConnectorError("Unknown OAuth provider", status_code=400)
    if not code:
        raise ConnectorError("Missing authorization code", status_code=400)
    client_id, client_secret, source = app_credentials(db, connector_id)
    if not source:
        raise ConnectorError(
            "The host OAuth app was removed mid-flow. Ask an admin to "
            "set it up again.",
            status_code=409,
        )
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": str(state_row.get("redirect_uri") or ""),
        "client_id": client_id,
        "client_secret": client_secret,
    }
    if state_row.get("code_verifier"):
        data["code_verifier"] = str(state_row["code_verifier"])
    payload = await _post_token(provider, data, [client_secret, code])
    if provider.connector_id == "slack" and payload.get("ok") is False:
        raise ConnectorError(
            "Slack refused the token exchange: "
            + connector_sdk.redact_text(payload.get("error") or "unknown",
                                        [client_secret])[:200],
            status_code=400,
        )
    access_token = str(payload.get("access_token") or "")
    refresh_token = str(payload.get("refresh_token") or "")
    if connector_id == "google":
        if not refresh_token:
            raise ConnectorError(
                "Google did not return a refresh token. Disconnect any "
                "existing grant and connect again so consent is fresh.",
                status_code=400,
            )
        credentials = {"refresh_token": refresh_token}
    else:
        if not access_token:
            raise ConnectorError(
                f"{connector_id} returned no access token. Try connecting again.",
                status_code=400,
            )
        credentials = {provider.token_cred_key: access_token}
        if refresh_token:
            credentials["refresh_token"] = refresh_token
    label = await _identity_label(provider, access_token, payload)
    scopes = payload.get("scope") or provider.scope_separator.join(provider.scopes)
    return {
        "connector_id": connector_id,
        "workspace_id": str(state_row.get("workspace_id") or ""),
        "user_id": str(state_row.get("user_id") or ""),
        "credentials": credentials,
        "account_label": label,
        "scopes": str(scopes)[:500],
        "token_expires_at": _expiry_iso(payload.get("expires_in")),
    }


async def refresh_credentials(db: AnyDB, connector_id: str,
                              credentials: dict) -> dict | None:
    """Refresh an expiring access token (GitHub/Slack rotation).

    Returns updated credentials, or None when refresh is not
    possible (no refresh token / no host app). Google refreshes per
    call inside its handler and never lands here.
    """
    provider = provider_for(connector_id)
    refresh_token = str((credentials or {}).get("refresh_token") or "")
    if provider is None or not refresh_token or connector_id == "google":
        return None
    client_id, client_secret, source = app_credentials(db, connector_id)
    if not source:
        return None
    payload = await _post_token(provider, {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
        "client_secret": client_secret,
    }, [client_secret, refresh_token])
    access_token = str(payload.get("access_token") or "")
    if not access_token:
        return None
    updated = dict(credentials)
    updated[provider.token_cred_key] = access_token
    if payload.get("refresh_token"):
        updated["refresh_token"] = str(payload["refresh_token"])
    updated["_token_expires_at"] = _expiry_iso(payload.get("expires_in"))
    return updated


async def revoke(db: AnyDB, connector_id: str, credentials: dict) -> None:
    """Best-effort provider-side revoke on disconnect. Never raises."""
    provider = provider_for(connector_id)
    if provider is None:
        return
    try:
        client_id, client_secret, _source = app_credentials(db, connector_id)
        creds = credentials or {}
        if connector_id == "google":
            token = str(creds.get("refresh_token") or "")
            if not token:
                return
            async with connector_sdk._async_client_factory(timeout=15.0) as client:
                await client.request(
                    "POST", "https://oauth2.googleapis.com/revoke",
                    data={"token": token},
                )
        elif connector_id == "github":
            token = str(creds.get("token") or "")
            if not token or not client_id:
                return
            basic = base64.b64encode(
                f"{client_id}:{client_secret}".encode()
            ).decode()
            async with connector_sdk._async_client_factory(timeout=15.0) as client:
                await client.request(
                    "DELETE",
                    f"https://api.github.com/applications/{client_id}/grant",
                    headers={"Authorization": f"Basic {basic}",
                             "Accept": "application/vnd.github+json"},
                    json={"access_token": token},
                )
        elif connector_id == "slack":
            token = str(creds.get("bot_token") or "")
            if not token:
                return
            async with connector_sdk._async_client_factory(timeout=15.0) as client:
                await client.request(
                    "POST", "https://slack.com/api/auth.revoke",
                    headers={"Authorization": f"Bearer {token}"},
                )
    except Exception as exc:
        logger.info(
            "connector oauth revoke best-effort failed provider=%s error=%s",
            connector_id, exc.__class__.__name__,
        )
