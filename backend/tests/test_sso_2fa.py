"""Tests for generic OIDC SSO and TOTP two-factor auth.

SSO is tested against a fake IdP: a real RSA key signs a real ID token
and the JWKS/discovery/token endpoints are monkeypatched, so the
signature, issuer, audience, expiry and nonce checks all run for
real. 2FA is tested end to end through the login endpoints (local
signin, Firebase exchange, SSO callback) with codes from pyotp.
"""

import time
from urllib.parse import parse_qs, urlparse

import pyotp
import pytest_asyncio
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jose import jwk, jwt

from app.core import deployment as deployment_module
from app.core.config import settings
from app.core.db import FirestoreDB
from app.services import sso as sso_service

ISSUER = "https://idp.example.com"
CLIENT_ID = "agentos-test-client"
CLIENT_SECRET = "test-client-secret"
REDIRECT_URI = "http://test/api/v1/auth/sso/callback"


def _make_keypair():
    """A throwaway RSA keypair + its public JWK (kid 'test-key')."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = jwk.construct(key.public_key(), algorithm="RS256").to_dict()
    public_jwk["kid"] = "test-key"
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return private_pem, public_jwk


def _id_token(private_pem, nonce, email="sso@example.com", **overrides):
    """A signed ID token for the fake IdP."""
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": CLIENT_ID,
        "sub": "idp-user-123",
        "email": email,
        "name": "SSO User",
        "email_verified": True,
        "iat": now,
        "exp": now + 600,
        "nonce": nonce,
    }
    claims.update(overrides)
    return jwt.encode(
        claims, private_pem, algorithm="RS256", headers={"kid": "test-key"}
    )


class _FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class _FakeHTTPClient:
    """httpx.AsyncClient stand-in serving the fake IdP token endpoint."""

    def __init__(self, id_token):
        self._id_token = id_token

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, **kwargs):
        assert "token" in url
        return _FakeResponse(
            {
                "id_token": self._id_token,
                "access_token": "fake-access",
                "token_type": "Bearer",
            }
        )

    async def get(self, url, **kwargs):
        raise AssertionError(f"unexpected GET {url}")


@pytest_asyncio.fixture
async def sso_env(monkeypatch):
    """SSO configured via env (issuer, client id, secret)."""
    monkeypatch.setattr(settings, "AGENTOS_SSO_ENABLED", True)
    monkeypatch.setattr(settings, "AGENTOS_SSO_ISSUER_URL", ISSUER)
    monkeypatch.setattr(settings, "AGENTOS_SSO_CLIENT_ID", CLIENT_ID)
    monkeypatch.setattr(settings, "AGENTOS_SSO_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.setattr(settings, "AGENTOS_SSO_SCOPES", "")
    monkeypatch.setattr(settings, "AGENTOS_SSO_DISPLAY_NAME", "")
    yield


@pytest_asyncio.fixture
async def fake_idp(monkeypatch):
    """Monkeypatched discovery + JWKS + token endpoint for the fake IdP."""
    private_pem, public_jwk = _make_keypair()
    discovery = {
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/oauth/authorize",
        "token_endpoint": f"{ISSUER}/oauth/token",
        "jwks_uri": f"{ISSUER}/.well-known/jwks.json",
        "userinfo_endpoint": f"{ISSUER}/oauth/userinfo",
    }

    async def _discovery(issuer):
        assert issuer == ISSUER
        return discovery

    async def _jwks(uri):
        assert uri == discovery["jwks_uri"]
        return {"test-key": public_jwk}

    monkeypatch.setattr(sso_service, "_fetch_discovery", _discovery)
    monkeypatch.setattr(sso_service, "_fetch_jwks", _jwks)
    sso_service._discovery_cache.clear()
    state = {"private_pem": private_pem, "public_jwk": public_jwk, "token": None}

    def _set_token(token):
        state["token"] = token
        monkeypatch.setattr(
            sso_service.httpx, "AsyncClient", lambda *a, **k: _FakeHTTPClient(token)
        )

    state["set_token"] = _set_token
    yield state
    sso_service._discovery_cache.clear()


async def _start_sso_login(client):
    """GET /auth/sso/login without following the redirect; return the state."""
    resp = await client.get("/api/v1/auth/sso/login", follow_redirects=False)
    assert resp.status_code == 302, resp.text
    location = resp.headers["location"]
    assert location.startswith(f"{ISSUER}/oauth/authorize?")
    query = parse_qs(urlparse(location).query)
    assert query["response_type"] == ["code"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["client_id"] == [CLIENT_ID]
    return query["state"][0], query["nonce"][0]


async def _local_signup(client, email, password="Str0ng-pass!"):
    resp = await client.post(
        "/api/v1/auth/local/signup",
        json={"email": email, "password": password, "full_name": "Test User"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _totp_code(secret):
    return pyotp.TOTP(secret).now()


# ─── SSO config ──────────────────────────────────────────────────────


async def test_sso_config_unconfigured(client):
    resp = await client.get("/api/v1/auth/sso/config")
    assert resp.status_code == 200
    assert resp.json()["configured"] is False
    assert resp.json()["enabled"] is False


async def test_sso_config_configured(client, sso_env):
    resp = await client.get("/api/v1/auth/sso/config")
    assert resp.status_code == 200
    data = resp.json()
    assert data["configured"] is True
    assert data["enabled"] is True
    assert data["issuer_url"] == ISSUER
    assert "secret" not in resp.text.lower()


async def test_sso_login_unconfigured_400(client):
    resp = await client.get("/api/v1/auth/sso/login", follow_redirects=False)
    assert resp.status_code == 400


# ─── SSO login + callback ────────────────────────────────────────────


async def test_sso_login_stores_state(client, sso_env, fake_idp, firestore_client):
    state, nonce = await _start_sso_login(client)
    stored = FirestoreDB(client=firestore_client).get(sso_service.SSO_STATES, state)
    assert stored is not None
    assert stored["nonce"] == nonce
    assert stored["code_verifier"]
    assert stored["redirect_uri"] == REDIRECT_URI


async def test_sso_callback_creates_user(client, sso_env, fake_idp, firestore_client):
    state, nonce = await _start_sso_login(client)
    fake_idp["set_token"](_id_token(fake_idp["private_pem"], nonce))
    resp = await client.get(
        f"/api/v1/auth/sso/callback?code=auth-code&state={state}",
        follow_redirects=False,
    )
    assert resp.status_code == 302, resp.text
    location = resp.headers["location"]
    assert location.startswith("http://test/login?sso_code=")
    assert "sso_token" not in location
    query = parse_qs(urlparse(location).query)
    exchange = await client.post(
        "/api/v1/auth/sso/exchange", json={"code": query["sso_code"][0]}
    )
    assert exchange.status_code == 200, exchange.text
    token = exchange.json()["access_token"]
    # The code is single-use.
    replay = await client.post(
        "/api/v1/auth/sso/exchange", json={"code": query["sso_code"][0]}
    )
    assert replay.status_code == 401
    # The token opens the API and the user is the SSO account.
    me = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
    )
    assert me.status_code == 200, me.text
    assert me.json()["email"] == "sso@example.com"
    assert me.json()["is_verified"] is True
    # The state row is single-use: replaying it fails.
    again = await client.get(
        f"/api/v1/auth/sso/callback?code=auth-code&state={state}",
        follow_redirects=False,
    )
    assert "sso_error" in again.headers["location"]


async def test_sso_callback_second_login_links_same_user(client, sso_env, fake_idp):
    state, nonce = await _start_sso_login(client)
    fake_idp["set_token"](_id_token(fake_idp["private_pem"], nonce))
    first = await client.get(
        f"/api/v1/auth/sso/callback?code=c1&state={state}", follow_redirects=False
    )
    assert first.status_code == 302
    first_code = parse_qs(urlparse(first.headers["location"]).query)["sso_code"][0]
    first_id = (
        await client.post("/api/v1/auth/sso/exchange", json={"code": first_code})
    ).json()["access_token"]

    state2, nonce2 = await _start_sso_login(client)
    fake_idp["set_token"](_id_token(fake_idp["private_pem"], nonce2))
    second = await client.get(
        f"/api/v1/auth/sso/callback?code=c2&state={state2}", follow_redirects=False
    )
    assert second.status_code == 302
    second_code = parse_qs(urlparse(second.headers["location"]).query)["sso_code"][0]
    second_token = (
        await client.post("/api/v1/auth/sso/exchange", json={"code": second_code})
    ).json()["access_token"]
    me = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {second_token}"}
    )
    assert me.status_code == 200
    # Same user id as the first login: linked, not duplicated.
    first_me = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {first_id}"}
    )
    assert me.json()["id"] == first_me.json()["id"]


async def test_sso_callback_bad_state_redirects_to_error(client, sso_env, fake_idp):
    resp = await client.get(
        "/api/v1/auth/sso/callback?code=x&state=no-such-state", follow_redirects=False
    )
    assert resp.status_code == 302
    assert "sso_error" in resp.headers["location"]


async def test_sso_callback_bad_signature_redirects_to_error(client, sso_env, fake_idp):
    state, nonce = await _start_sso_login(client)
    # Sign with a different key: the JWKS check must reject it.
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other_pem = other_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    fake_idp["set_token"](_id_token(other_pem, nonce))
    resp = await client.get(
        f"/api/v1/auth/sso/callback?code=x&state={state}", follow_redirects=False
    )
    assert resp.status_code == 302
    assert "sso_error" in resp.headers["location"]


async def test_sso_callback_wrong_nonce_redirects_to_error(client, sso_env, fake_idp):
    state, nonce = await _start_sso_login(client)
    fake_idp["set_token"](_id_token(fake_idp["private_pem"], "not-the-nonce"))
    resp = await client.get(
        f"/api/v1/auth/sso/callback?code=x&state={state}", follow_redirects=False
    )
    assert resp.status_code == 302
    assert "sso_error" in resp.headers["location"]


async def test_sso_callback_registration_closed(
    client, sso_env, fake_idp, firestore_client
):
    # Close registration: a brand-new SSO user must be refused.
    FirestoreDB(client=firestore_client).set(
        deployment_module.DEPLOYMENT_SETTINGS,
        deployment_module.DEPLOYMENT_DOC_ID,
        {"registration_open": False},
    )
    state, nonce = await _start_sso_login(client)
    fake_idp["set_token"](_id_token(fake_idp["private_pem"], nonce))
    resp = await client.get(
        f"/api/v1/auth/sso/callback?code=x&state={state}", follow_redirects=False
    )
    assert resp.status_code == 302
    assert "sso_error" in resp.headers["location"]
    assert "Registration" in resp.headers["location"]


# ─── 2FA setup / verify / disable ────────────────────────────────────


async def _enroll(client, headers):
    """Setup + verify TOTP for the signed-in user; return (backup codes, secret)."""
    setup = await client.post("/api/v1/auth/2fa/setup", json={}, headers=headers)
    assert setup.status_code == 200, setup.text
    data = setup.json()
    assert data["secret"]
    assert data["otpauth_url"].startswith("otpauth://totp/")
    assert data["qr_svg_data_uri"].startswith("data:image/svg+xml")
    verify = await client.post(
        "/api/v1/auth/2fa/verify-setup",
        json={"code": _totp_code(data["secret"])},
        headers=headers,
    )
    assert verify.status_code == 200, verify.text
    codes = verify.json()["backup_codes"]
    assert len(codes) == 10
    return codes, data["secret"]


async def test_2fa_setup_verify_and_status(client):
    signup = await _local_signup(client, "twofa@example.com")
    headers = {"Authorization": f"Bearer {signup['access_token']}"}
    status = await client.get("/api/v1/auth/2fa/status", headers=headers)
    assert status.json() == {
        "enabled": False,
        "enrolled": False,
        "backup_codes_remaining": 0,
        "required_by_policy": False,
    }
    codes, secret = await _enroll(client, headers)
    status = await client.get("/api/v1/auth/2fa/status", headers=headers)
    assert status.json()["enabled"] is True
    assert status.json()["backup_codes_remaining"] == 10
    # The secret never appears in profile responses.
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.json()["totp_enabled"] is True
    assert "totp_secret" not in me.text
    assert codes[0] not in me.text


async def test_2fa_verify_setup_wrong_code(client):
    signup = await _local_signup(client, "wrong@example.com")
    headers = {"Authorization": f"Bearer {signup['access_token']}"}
    await client.post("/api/v1/auth/2fa/setup", json={}, headers=headers)
    verify = await client.post(
        "/api/v1/auth/2fa/verify-setup",
        json={"code": "000000"},
        headers=headers,
    )
    assert verify.status_code == 400
    status = await client.get("/api/v1/auth/2fa/status", headers=headers)
    assert status.json()["enabled"] is False


async def test_2fa_disable_needs_code(client):
    signup = await _local_signup(client, "disable@example.com")
    headers = {"Authorization": f"Bearer {signup['access_token']}"}
    _, secret = await _enroll(client, headers)
    bad = await client.post(
        "/api/v1/auth/2fa/disable", json={"code": "000000"}, headers=headers
    )
    assert bad.status_code == 400
    good = await client.post(
        "/api/v1/auth/2fa/disable",
        json={"code": _totp_code(secret)},
        headers=headers,
    )
    assert good.status_code == 200, good.text
    status = await client.get("/api/v1/auth/2fa/status", headers=headers)
    assert status.json()["enabled"] is False


# ─── 2FA at login ────────────────────────────────────────────────────


async def test_local_signin_requires_2fa_challenge(client):
    signup = await _local_signup(client, "login2fa@example.com")
    headers = {"Authorization": f"Bearer {signup['access_token']}"}
    codes, secret = await _enroll(client, headers)
    # Password alone no longer finishes login.
    resp = await client.post(
        "/api/v1/auth/local/signin",
        json={"email": "login2fa@example.com", "password": "Str0ng-pass!"},
    )
    assert resp.status_code == 401, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "two_factor_required"
    assert detail["setup_required"] is False
    challenge = detail["challenge_token"]
    # Wrong code fails, right code finishes login.
    bad = await client.post(
        "/api/v1/auth/2fa/challenge",
        json={"challenge_token": challenge, "code": "000000"},
    )
    assert bad.status_code == 401
    good = await client.post(
        "/api/v1/auth/2fa/challenge",
        json={"challenge_token": challenge, "code": _totp_code(secret)},
    )
    assert good.status_code == 200, good.text
    assert good.json()["access_token"]
    # A backup code works too, and is consumed on use.
    resp2 = await client.post(
        "/api/v1/auth/local/signin",
        json={"email": "login2fa@example.com", "password": "Str0ng-pass!"},
    )
    challenge2 = resp2.json()["detail"]["challenge_token"]
    backup_ok = await client.post(
        "/api/v1/auth/2fa/challenge",
        json={"challenge_token": challenge2, "code": codes[0]},
    )
    assert backup_ok.status_code == 200, backup_ok.text
    retry = await client.post(
        "/api/v1/auth/2fa/challenge",
        json={"challenge_token": challenge2, "code": codes[0]},
    )
    assert retry.status_code == 401
    status = await client.get(
        "/api/v1/auth/2fa/status",
        headers={"Authorization": f"Bearer {backup_ok.json()['access_token']}"},
    )
    assert status.json()["backup_codes_remaining"] == 9


async def test_firebase_token_rejected_for_2fa_user(client):
    # Firebase user enrolls in 2FA, then the Firebase token alone
    # stops opening the API: only the post-challenge local JWT works.
    fb_token = "firebase.fb2fa@example.com"
    me = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {fb_token}"}
    )
    assert me.status_code == 200
    headers = {"Authorization": f"Bearer {fb_token}"}
    codes, _secret = await _enroll(client, headers)
    rejected = await client.get("/api/v1/auth/me", headers=headers)
    assert rejected.status_code == 401
    assert "Two-factor" in rejected.json()["detail"]
    # The Firebase exchange returns a challenge instead of the profile.
    exchange = await client.post("/api/v1/auth/firebase", json={"id_token": fb_token})
    assert exchange.status_code == 401
    assert exchange.json()["detail"]["code"] == "two_factor_required"
    challenge = exchange.json()["detail"]["challenge_token"]
    bad = await client.post(
        "/api/v1/auth/2fa/challenge",
        json={"challenge_token": challenge, "code": "000000"},
    )
    assert bad.status_code == 401
    # A backup code completes the challenge; the local JWT then works.
    good = await client.post(
        "/api/v1/auth/2fa/challenge",
        json={"challenge_token": challenge, "code": codes[0]},
    )
    assert good.status_code == 200, good.text
    me2 = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {good.json()['access_token']}"},
    )
    assert me2.status_code == 200
    assert me2.json()["email"] == "fb2fa@example.com"


async def test_require_2fa_forces_enrolment_at_login(client, firestore_client):
    # Instance requires 2FA: a user with none enrolled cannot finish
    # login until they enroll, and enrolment finishes the login.
    await _local_signup(client, "required@example.com")
    FirestoreDB(client=firestore_client).set(
        deployment_module.DEPLOYMENT_SETTINGS,
        deployment_module.DEPLOYMENT_DOC_ID,
        {"registration_open": True, "require_2fa": True},
    )
    resp = await client.post(
        "/api/v1/auth/local/signin",
        json={"email": "required@example.com", "password": "Str0ng-pass!"},
    )
    assert resp.status_code == 401, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "two_factor_required"
    assert detail["setup_required"] is True
    challenge = detail["challenge_token"]
    # A code challenge is refused: there is no code yet.
    bad = await client.post(
        "/api/v1/auth/2fa/challenge",
        json={"challenge_token": challenge, "code": "123456"},
    )
    assert bad.status_code == 400
    # Enrol with the challenge token: QR setup, verify, session starts.
    setup = await client.post(
        "/api/v1/auth/2fa/setup", json={"challenge_token": challenge}
    )
    assert setup.status_code == 200, setup.text
    verify = await client.post(
        "/api/v1/auth/2fa/verify-setup",
        json={"code": _totp_code(setup.json()["secret"]), "challenge_token": challenge},
    )
    assert verify.status_code == 200, verify.text
    assert verify.json()["access_token"]
    assert len(verify.json()["backup_codes"]) == 10
    # Next login now asks for a code, not enrolment.
    again = await client.post(
        "/api/v1/auth/local/signin",
        json={"email": "required@example.com", "password": "Str0ng-pass!"},
    )
    assert again.json()["detail"]["setup_required"] is False


# ─── Admin reset ─────────────────────────────────────────────────────


async def test_admin_2fa_reset(client, monkeypatch):
    from tests.test_settings_enforcement import _make_admin

    admin_headers = await _make_admin(client, monkeypatch)
    signup = await _local_signup(client, "resetme@example.com")
    headers = {"Authorization": f"Bearer {signup['access_token']}"}
    await _enroll(client, headers)
    # Non-admin cannot reset.
    denied = await client.post(
        f"/api/v1/admin/users/{signup['user']['id']}/2fa/reset", headers=headers
    )
    assert denied.status_code == 403
    # Admin reset clears 2FA: the user signs in with just the password.
    reset = await client.post(
        f"/api/v1/admin/users/{signup['user']['id']}/2fa/reset", headers=admin_headers
    )
    assert reset.status_code == 200, reset.text
    signin = await client.post(
        "/api/v1/auth/local/signin",
        json={"email": "resetme@example.com", "password": "Str0ng-pass!"},
    )
    assert signin.status_code == 200, signin.text
    # An admin cannot reset their own 2FA (no second admin to fix it).
    admin_me = await client.get("/api/v1/auth/me", headers=admin_headers)
    self_reset = await client.post(
        f"/api/v1/admin/users/{admin_me.json()['id']}/2fa/reset", headers=admin_headers
    )
    assert self_reset.status_code == 400


# ─── New settings keys round-trip ────────────────────────────────────


def test_new_sso_2fa_keys_round_trip(db_session):
    deployment_module.reset_config_file_cache()
    updates = {
        "sso_enabled": True,
        "sso_issuer_url": ISSUER,
        "sso_client_id": CLIENT_ID,
        "sso_scopes": "openid email",
        "sso_display_name": "Company SSO",
        "require_2fa": True,
    }
    stored = deployment_module.save_stored_settings(db_session, dict(updates))
    values = deployment_module.effective_values(db_session)
    for key, expected in updates.items():
        assert values[key] == expected, key
        assert stored[key] == expected, key


async def test_settings_api_returns_new_keys(client, monkeypatch):
    from tests.test_settings_enforcement import _make_admin

    admin_headers = await _make_admin(client, monkeypatch)
    got = await client.get("/api/v1/admin/settings", headers=admin_headers)
    assert got.status_code == 200
    settings_out = got.json()["settings"]
    for key in (
        "sso_enabled",
        "sso_issuer_url",
        "sso_client_id",
        "sso_scopes",
        "sso_display_name",
        "require_2fa",
    ):
        assert key in settings_out, key
    saved = await client.patch(
        "/api/v1/admin/settings",
        json={"sso_enabled": True, "require_2fa": True},
        headers=admin_headers,
    )
    assert saved.status_code == 200, saved.text
