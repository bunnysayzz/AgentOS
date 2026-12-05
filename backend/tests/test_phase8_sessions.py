"""Phase 8c sessions: refresh, logout revocation, server-side cap/timeout.

Every test goes through the HTTP API against the fake Firestore, the
same way a client would: sign in, refresh, log out, sign in again.
No mocks of the session service itself.
"""

from datetime import datetime, timedelta, timezone

import pytest

from app.core import deployment as deployment_module
from app.core.config import settings
from app.core.db import FirestoreDB
from app.core.security import create_access_token
from app.services import session_service


async def _signup(client, email, password="pw-" + "12345678"):
    resp = await client.post(
        "/api/v1/auth/local/signup",
        json={"email": email, "password": password, "full_name": "Test User"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _signin(client, email, password="pw-" + "12345678"):
    return await client.post(
        "/api/v1/auth/local/signin",
        json={"email": email, "password": password},
    )


async def _refresh(client, refresh_token):
    return await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": refresh_token}
    )


def _set_settings(db_session, **overrides):
    doc = {"registration_open": True}
    doc.update(overrides)
    db_session.set(
        deployment_module.DEPLOYMENT_SETTINGS,
        deployment_module.DEPLOYMENT_DOC_ID,
        doc,
    )


def _sessions_for(db_session, user_id):
    return db_session.query(session_service.SESSIONS, "user_id", user_id)


@pytest.fixture
def local_auth_on():
    assert settings.local_auth_enabled, "local auth must be enabled in tests"


async def test_signup_returns_refresh_token(local_auth_on, client):
    data = await _signup(client, "refresh@example.com")
    assert data["access_token"]
    assert data["refresh_token"]
    assert data["refresh_token"] != data["access_token"]


async def test_refresh_returns_working_token(local_auth_on, client):
    data = await _signup(client, "works@example.com")
    resp = await _refresh(client, data["refresh_token"])
    assert resp.status_code == 200, resp.text
    fresh = resp.json()
    assert fresh["access_token"]
    assert fresh["access_token"] != data["access_token"]
    assert fresh["refresh_token"] != data["refresh_token"]
    assert fresh["user"]["id"] == data["user"]["id"]
    me = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {fresh['access_token']}"},
    )
    assert me.status_code == 200, me.text
    assert me.json()["id"] == data["user"]["id"]


async def test_refresh_rejects_access_token(local_auth_on, client):
    data = await _signup(client, "wrongtype@example.com")
    resp = await _refresh(client, data["access_token"])
    assert resp.status_code == 401


async def test_refresh_rejects_garbage(local_auth_on, client):
    resp = await _refresh(client, "not-a-token")
    assert resp.status_code == 401


async def test_refresh_rotates_old_token_rejected(local_auth_on, client):
    data = await _signup(client, "rotate@example.com")
    first = await _refresh(client, data["refresh_token"])
    assert first.status_code == 200, first.text
    # The original refresh token was revoked by the rotation.
    replay = await _refresh(client, data["refresh_token"])
    assert replay.status_code == 401
    # The rotated token still works.
    second = await _refresh(client, first.json()["refresh_token"])
    assert second.status_code == 200, second.text


async def test_logout_revokes_refresh_token(local_auth_on, client):
    data = await _signup(client, "logout@example.com")
    resp = await client.post(
        "/api/v1/auth/logout",
        headers={"Authorization": f"Bearer {data['access_token']}"},
    )
    assert resp.status_code == 204, resp.text
    # The refresh token is dead now.
    gone = await _refresh(client, data["refresh_token"])
    assert gone.status_code == 401
    # The access token no longer authenticates either: its session is gone.
    me = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {data['access_token']}"},
    )
    assert me.status_code == 401


async def test_logout_all_revokes_every_session(local_auth_on, client):
    first = await _signup(client, "all@example.com")
    second = await _signin(client, "all@example.com")
    assert second.status_code == 200, second.text
    second = second.json()
    assert second["refresh_token"] != first["refresh_token"]
    resp = await client.post(
        "/api/v1/auth/logout-all",
        headers={"Authorization": f"Bearer {first['access_token']}"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["revoked"] == 2
    assert (await _refresh(client, first["refresh_token"])).status_code == 401
    assert (await _refresh(client, second["refresh_token"])).status_code == 401


async def test_session_cap_blocks_new_signin(local_auth_on, client, db_session):
    await _signup(client, "cap@example.com")
    # Default cap is 5 live sessions (deployment default).
    assert deployment_module.effective_values(db_session)[
        "max_sessions_per_user"
    ] == 5
    tokens = []
    for _ in range(4):
        resp = await _signin(client, "cap@example.com")
        assert resp.status_code == 200, resp.text
        tokens.append(resp.json()["refresh_token"])
    # 1 (signup) + 4 (signins) = 5 live sessions: the next one is refused.
    blocked = await _signin(client, "cap@example.com")
    assert blocked.status_code == 429, blocked.text
    assert "Too many active sessions" in blocked.text
    # The sessions already held still work (refresh rotates the token).
    rotated = await _refresh(client, tokens[0])
    assert rotated.status_code == 200, rotated.text
    fresh = rotated.json()
    # Ending all sessions frees the cap.
    gone = await client.post(
        "/api/v1/auth/logout-all",
        headers={"Authorization": f"Bearer {fresh['access_token']}"},
    )
    assert gone.status_code == 200, gone.text
    freed = await _signin(client, "cap@example.com")
    assert freed.status_code == 200, freed.text


async def test_session_cap_follows_admin_setting(
    local_auth_on, client, db_session
):
    _set_settings(db_session, max_sessions_per_user=2)
    assert deployment_module.effective_values(db_session)[
        "max_sessions_per_user"
    ] == 2
    await _signup(client, "cap2@example.com")
    ok = await _signin(client, "cap2@example.com")
    assert ok.status_code == 200, ok.text
    blocked = await _signin(client, "cap2@example.com")
    assert blocked.status_code == 429, blocked.text


async def test_session_timeout_enforced_server_side(
    local_auth_on, client, db_session
):
    data = await _signup(client, "timeout@example.com")
    user_id = data["user"]["id"]
    rows = _sessions_for(db_session, user_id)
    assert len(rows) == 1
    row = rows[0]
    # The session was issued with the default 24h timeout. Backdate its
    # absolute expiry past now: the server must refuse it from here on,
    # without any frontend involvement.
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    db_session.set(
        session_service.SESSIONS,
        str(row["id"]),
        {**dict(row), "absolute_expires_at": past},
    )
    assert (await _refresh(client, data["refresh_token"])).status_code == 401
    me = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {data['access_token']}"},
    )
    assert me.status_code == 401


async def test_refresh_keeps_original_absolute_expiry(
    local_auth_on, client, db_session
):
    """Rotation must not stretch a session past session_timeout_hours."""
    data = await _signup(client, "stretch@example.com")
    user_id = data["user"]["id"]
    original = _sessions_for(db_session, user_id)[0]
    absolute = original["absolute_expires_at"]
    assert absolute is not None
    refreshed = await _refresh(client, data["refresh_token"])
    assert refreshed.status_code == 200, refreshed.text
    rows = _sessions_for(db_session, user_id)
    live = [r for r in rows if not r.get("revoked_at")]
    assert len(live) == 1
    assert live[0]["absolute_expires_at"] == absolute
    assert live[0]["id"] != original["id"]


async def test_firebase_token_still_authenticates(local_auth_on, client):
    resp = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer " + "firebase." + "plain@example.com"},
    )
    assert resp.status_code == 200, resp.text


async def test_pre_session_access_token_still_works(local_auth_on, client):
    """Tokens issued before sessions existed carry no sid and still work."""
    data = await _signup(client, "legacy@example.com")
    legacy = create_access_token(subject=data["user"]["id"])
    me = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {legacy}"}
    )
    assert me.status_code == 200, me.text


async def test_two_factor_challenge_issues_refresh_token(
    local_auth_on, client, db_session, monkeypatch
):
    """The 2FA login path issues a session the same way sign-in does."""
    from app.services import two_factor

    data = await _signup(client, "tfa@example.com")
    user_id = data["user"]["id"]
    setup = two_factor.start_setup(db_session, user_id)
    # Enrol with a code from the setup secret (test-only: use the
    # secret start_setup just returned).
    from app.services.two_factor import _totp_for_secret

    code = _totp_for_secret(setup["secret"]).now()
    codes = two_factor.verify_setup(db_session, user_id, code)
    assert codes
    # Sign in again: 2FA challenge instead of tokens.
    challenged = await _signin(client, "tfa@example.com")
    assert challenged.status_code == 401, challenged.text
    challenge_token = challenged.json()["detail"]["challenge_token"]
    done = await client.post(
        "/api/v1/auth/2fa/challenge",
        json={"challenge_token": challenge_token, "code": code},
    )
    assert done.status_code == 200, done.text
    assert done.json()["refresh_token"]
    assert (await _refresh(client, done.json()["refresh_token"])).status_code == 200
