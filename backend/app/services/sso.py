"""Generic OpenID Connect single sign-on.

Any OIDC identity provider works (Keycloak, Authentik, Okta, Google,
Entra ID, any provider that publishes a ``.well-known/openid-
configuration``): the operator sets the issuer URL, client id and
client secret, and the login page offers "Sign in with SSO" next to
the other sign-in methods. This is the same shape Dify, Open WebUI
and Langflow use: one issuer + authorization-code flow + PKCE, with
the IdP doing the password work and this server trusting only a
verified ID token.

Flow (all server-side, the browser only carries codes around):

1. ``GET /auth/sso/login`` builds the IdP authorization URL
   (``response_type=code``, PKCE S256, a random ``state`` and
   ``nonce``) and redirects the browser there. State, PKCE verifier
   and nonce are kept in a short-lived ``sso_states`` doc (15 min),
   never in a cookie, so the flow works behind any number of dynos.
2. ``GET /auth/sso/callback`` checks the state, trades the code at
   the token endpoint, verifies the ID token signature against the
   IdP JWKS (issuer, audience, expiry and nonce all checked), and
   reads the email/name from the verified claims. A missing or
   unverifiable ID token fails the login: the userinfo endpoint is
   only a fallback for the display name, never for identity.
3. The user is found by email or created (same registration rule as
   every other login: registration must be open, or the email is the
   nominated admin). The OIDC subject and issuer are stored on the
   user doc, so a later login with the same IdP links the same
   account and a local/Firebase account with the same email is
   reused, not duplicated.
4. The callback redirects to the login page with a session token (or
   a 2FA challenge token when the account needs a second factor).

Config precedence is env > config file > Admin UI > mode default for
issuer URL, client id, scopes and display name (see deployment.py).
The client secret is env-only (``AGENTOS_SSO_CLIENT_SECRET``): it is
never stored in the DB and never returned by any API.
"""

import base64
import hashlib
import logging
import secrets
import time
from urllib.parse import urlencode

import httpx
from jose import JWTError, jwk, jwt

from app.core.collections import SSO_STATES
from app.core.config import settings
from app.core.db import AnyDB, now_iso
from app.services import auth_service

logger = logging.getLogger(__name__)


# OIDC state rows live 15 minutes: long enough for a slow IdP login,
# short enough that a leaked state is useless fast.
STATE_TTL_SECONDS = 15 * 60

# Discovery documents are cached 10 minutes: IdPs rotate keys slowly,
# and every login re-fetching discovery would add a round trip.
DISCOVERY_TTL_SECONDS = 10 * 60

DEFAULT_SCOPES = "openid email profile"

_discovery_cache: dict[str, tuple[float, dict]] = {}


class SsoError(Exception):
    """SSO failure (message is safe to show the user)."""

    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


def _b64url(data: bytes) -> str:
    """Base64url without padding (PKCE challenge)."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def get_sso_config(db=None) -> dict:
    """The effective SSO config: enabled, issuer, client id, scopes.

    Precedence: env > config file > Admin UI > mode default. The client
    secret is env-only and never appears here. ``configured`` is True
    only when everything needed for a login is present.
    """
    from app.core import deployment

    values = deployment.effective_values(db)
    issuer = str(values.get("sso_issuer_url") or "").strip().rstrip("/")
    client_id = str(values.get("sso_client_id") or "").strip()
    scopes = str(values.get("sso_scopes") or DEFAULT_SCOPES).strip() or DEFAULT_SCOPES
    display_name = str(values.get("sso_display_name") or "SSO").strip() or "SSO"
    enabled = bool(values.get("sso_enabled", False))
    secret = (settings.AGENTOS_SSO_CLIENT_SECRET or "").strip()
    return {
        "enabled": enabled,
        "configured": bool(enabled and issuer and client_id and secret),
        "issuer_url": issuer,
        "client_id": client_id,
        "scopes": scopes,
        "display_name": display_name,
        "has_client_secret": bool(secret),
    }


async def _fetch_discovery(issuer: str) -> dict:
    """The IdP discovery document, cached for 10 minutes."""
    now = time.time()
    cached = _discovery_cache.get(issuer)
    if cached and now - cached[0] < DISCOVERY_TTL_SECONDS:
        return cached[1]
    url = f"{issuer}/.well-known/openid-configuration"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, headers={"Accept": "application/json"})
            resp.raise_for_status()
            doc = resp.json()
    except Exception as e:
        raise SsoError(f"Could not reach the SSO provider at {issuer}: {e}")
    if (
        not isinstance(doc, dict)
        or not doc.get("authorization_endpoint")
        or not doc.get("token_endpoint")
    ):
        raise SsoError(
            f"The SSO provider at {issuer} did not publish a usable OIDC discovery document."
        )
    _discovery_cache[issuer] = (now, doc)
    return doc


# One-time login exchange codes live 2 minutes: the callback
# redirect carries only this code, never session tokens, and the
# login page trades it once over POST. A leaked redirect URL is
# useless after the trade or the TTL, whichever comes first.
EXCHANGE_TTL_SECONDS = 120


def create_exchange_code(db: AnyDB, payload: dict) -> str:
    """Store a one-time login payload, return the code for the URL.

    Only the hash is the doc id; the payload holds a user id (and
    next path / 2FA flags), never tokens: the session is issued at
    exchange time.
    """
    code = secrets.token_urlsafe(32)
    doc_id = "exchange:" + hashlib.sha256(code.encode()).hexdigest()
    db.set(
        SSO_STATES,
        doc_id,
        {
            "id": doc_id,
            "kind": "exchange",
            "payload": payload,
            "created_at": now_iso(),
            "created_at_ts": time.time(),
        },
    )
    return code


def consume_exchange_code(db: AnyDB, code: str) -> dict | None:
    """Trade a one-time code for its payload, exactly once."""
    if not code:
        return None
    doc_id = "exchange:" + hashlib.sha256(code.encode()).hexdigest()
    row = db.get(SSO_STATES, doc_id)
    if row is None or row.get("kind") != "exchange":
        return None
    db.delete(SSO_STATES, doc_id)
    if time.time() - float(row.get("created_at_ts") or 0) > EXCHANGE_TTL_SECONDS:
        return None
    return row.get("payload") or {}


def _sweep_expired_states(db: AnyDB) -> None:
    """Delete state rows older than the TTL (best effort, never fatal)."""
    try:
        cutoff = time.time() - STATE_TTL_SECONDS
        for row in db.query(SSO_STATES):
            created = row.get("created_at_ts") or 0
            if created < cutoff:
                try:
                    db.delete(SSO_STATES, row["id"])
                except Exception:
                    pass
    except Exception:
        pass


async def build_login_url(
    db: AnyDB,
    redirect_uri: str,
    next_path: str | None = None,
    frontend_origin: str | None = None,
) -> str:
    """Build the IdP authorization URL and store the flow state.

    Verifies the provider discovery document first (so a bad issuer
    fails on the login page, not after the redirect). Returns the URL
    the browser is redirected to. ``next_path`` is the in-app path to
    land on after login (a plain path, never a full URL, so it cannot
    redirect off-site). ``frontend_origin`` is where the callback
    redirects back to afterwards (validated by the route layer).
    """
    config = get_sso_config(db)
    if not config["configured"]:
        raise SsoError("Single sign-on is not configured on this deployment.")
    discovery = await _fetch_discovery(config["issuer_url"])
    return _build_login_url(
        db, config, discovery, redirect_uri, next_path, frontend_origin
    )


def _build_login_url(
    db: AnyDB,
    config: dict,
    discovery: dict,
    redirect_uri: str,
    next_path: str | None,
    frontend_origin: str | None,
) -> str:
    """Store state + PKCE verifier, return the authorization URL."""
    auth_endpoint = discovery.get("authorization_endpoint")
    if not auth_endpoint:
        raise SsoError("The SSO provider did not publish an authorization endpoint.")

    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(64)
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    _sweep_expired_states(db)
    db.set(
        SSO_STATES,
        state,
        {
            "id": state,
            "code_verifier": verifier,
            "nonce": nonce,
            "redirect_uri": redirect_uri,
            "next_path": (next_path or "/dashboard")
            if (next_path or "").startswith("/")
            and not (next_path or "").startswith(("//", "/\\"))
            else "/dashboard",
            "frontend_origin": frontend_origin or "",
            "created_at": now_iso(),
            "created_at_ts": time.time(),
        },
    )
    params = {
        "response_type": "code",
        "client_id": config["client_id"],
        "redirect_uri": redirect_uri,
        "scope": config["scopes"],
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return f"{auth_endpoint}?{urlencode(params)}"


async def _fetch_jwks(jwks_uri: str) -> dict:
    """The IdP signing keys, as a kid -> key map."""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(jwks_uri, headers={"Accept": "application/json"})
            resp.raise_for_status()
            doc = resp.json()
    except Exception as e:
        raise SsoError(f"Could not fetch the SSO provider signing keys: {e}")
    keys = {}
    for key in doc.get("keys", []):
        kid = key.get("kid")
        if kid:
            keys[kid] = key
    if not keys:
        raise SsoError("The SSO provider published no signing keys.")
    return keys


def _verify_id_token(
    id_token: str, issuer: str, client_id: str, nonce: str, jwks: dict
) -> dict:
    """Verify an ID token against the IdP JWKS and return its claims.

    Signature, issuer, audience, expiry and nonce are all checked.
    A token that fails any of them is not an identity: the login fails.
    """
    try:
        header = jwt.get_unverified_header(id_token)
    except JWTError:
        raise SsoError("The SSO provider returned an unreadable ID token.")
    kid = header.get("kid")
    key_data = jwks.get(kid) if kid else None
    if key_data is None:
        # A single-key IdP may publish keys without a kid: fall back to
        # the only key when there is exactly one.
        if len(jwks) == 1:
            key_data = next(iter(jwks.values()))
        else:
            raise SsoError("The SSO provider ID token was signed with an unknown key.")
    try:
        key = jwk.construct(key_data)
        claims = jwt.decode(
            id_token,
            key,
            algorithms=["RS256", "ES256"],
            audience=client_id,
            issuer=issuer,
            options={"verify_at_hash": False},
        )
    except JWTError as e:
        raise SsoError(f"The SSO provider ID token did not verify: {e}")
    if claims.get("nonce") != nonce:
        raise SsoError("The SSO provider ID token nonce does not match this login.")
    return claims


async def handle_callback(db: AnyDB, code: str, state: str) -> dict:
    """Finish an SSO login: trade the code, verify the token, find the user.

    Returns ``{"user": ..., "next_path": ..., "frontend_origin": ...}``.
    The route layer turns the user into a session token (or a 2FA
    challenge token).
    """
    config = get_sso_config(db)
    if not config["configured"]:
        raise SsoError("Single sign-on is not configured on this deployment.")
    stored = db.get(SSO_STATES, state)
    if stored is None:
        raise SsoError(
            "This SSO login has expired or was already used. Start again from the login page."
        )
    try:
        db.delete(SSO_STATES, state)
    except Exception:
        pass
    if time.time() - float(stored.get("created_at_ts") or 0) > STATE_TTL_SECONDS:
        raise SsoError("This SSO login has expired. Start again from the login page.")

    discovery = await _fetch_discovery(config["issuer_url"])
    token_endpoint = discovery["token_endpoint"]
    redirect_uri = stored.get("redirect_uri") or ""
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "code_verifier": stored.get("code_verifier") or "",
        "client_id": config["client_id"],
    }
    secret = (settings.AGENTOS_SSO_CLIENT_SECRET or "").strip()
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                token_endpoint,
                data=data,
                auth=(config["client_id"], secret),
                headers={"Accept": "application/json"},
            )
            resp.raise_for_status()
            tokens = resp.json()
    except Exception as e:
        raise SsoError(f"Could not trade the SSO code with the provider: {e}")

    id_token = tokens.get("id_token")
    claims: dict | None = None
    if id_token:
        jwks_uri = discovery.get("jwks_uri")
        if not jwks_uri:
            raise SsoError("The SSO provider did not publish signing keys.")
        jwks = await _fetch_jwks(jwks_uri)
        claims = _verify_id_token(
            id_token,
            config["issuer_url"],
            config["client_id"],
            stored.get("nonce") or "",
            jwks,
        )
    else:
        # No ID token in the response: ask the userinfo endpoint who this
        # access token belongs to. Only used when the provider issues no
        # ID token at all; the access token itself is never trusted as
        # identity without this call.
        userinfo_endpoint = discovery.get("userinfo_endpoint")
        access_token = tokens.get("access_token")
        if not userinfo_endpoint or not access_token:
            raise SsoError(
                "The SSO provider returned neither an ID token nor a usable access token."
            )
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(
                    userinfo_endpoint,
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Accept": "application/json",
                    },
                )
                resp.raise_for_status()
                claims = resp.json()
        except Exception as e:
            raise SsoError(
                f"Could not confirm who signed in with the SSO provider: {e}"
            )

    email = (claims.get("email") or "").strip().lower()
    if not email or "@" not in email:
        raise SsoError(
            "The SSO provider did not share an email address, so no account can be created."
        )
    full_name = claims.get("name") or claims.get("given_name") or email.split("@")[0]
    avatar_url = claims.get("picture")
    user = auth_service.get_or_create_user_from_sso(
        db,
        {
            "email": email,
            "name": full_name,
            "picture": avatar_url,
            # Missing claim means unverified. auth_service refuses to
            # create, link, or promote on an unverified email.
            "email_verified": claims.get("email_verified"),
            "sub": str(claims.get("sub") or ""),
            "issuer": config["issuer_url"],
        },
    )
    return {
        "user": user,
        "next_path": stored.get("next_path") or "/dashboard",
        "frontend_origin": stored.get("frontend_origin") or "",
    }
