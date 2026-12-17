"""Tests for local (Firebase-less) email/password auth.

Local auth is on when no Firebase project is configured (or the install
runs first-admin mode). First account on an empty install becomes
superuser; later signups follow the same registration-closed rule as
Firebase signups; local JWTs verify through get_current_user; the bcrypt
hash never leaves the server.
"""

import pytest
import pytest_asyncio
from httpx import AsyncClient

from app.core import deployment as deployment_module
from app.core.config import settings
from app.core.db import FirestoreDB
from tests.fake_firestore import FakeFirestoreClient


@pytest_asyncio.fixture
async def local_auth_client(client: AsyncClient, firestore_client: FakeFirestoreClient):
    """Client + the fake store, with local auth switched on."""
    # No Firebase project in the test env (firebase_configured is False),
    # so local_auth_enabled is True. Assert the precondition instead of
    # assuming it: if a Firebase project id ever lands in the test env,
    # these tests must fail loudly, not silently pass against Firebase.
    assert settings.local_auth_enabled, "local auth must be enabled in tests"
    return client


async def _signup(client, email, password="Str0ng-pass!", full_name="Test User"):
    return await client.post(
        "/api/v1/auth/local/signup",
        json={"email": email, "password": password, "full_name": full_name},
    )


async def test_first_signup_is_superuser(local_auth_client, firestore_client):
    resp = await _signup(local_auth_client, "first@example.com")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["user"]["is_superuser"] is True
    assert data["user"]["is_verified"] is True
    assert data["access_token"]
    assert "password_hash" not in data["user"]
    assert "password_hash" not in resp.text
    # The hash IS stored (bcrypt), just never returned.
    stored = FirestoreDB(client=firestore_client).get("users", data["user"]["id"])
    assert stored["password_hash"].startswith("$2")


async def test_second_signup_is_normal_user(local_auth_client):
    first = await _signup(local_auth_client, "first@example.com")
    assert first.status_code == 200
    second = await _signup(local_auth_client, "second@example.com")
    assert second.status_code == 200
    assert second.json()["user"]["is_superuser"] is False


async def test_signin_with_wrong_password_401(local_auth_client):
    await _signup(local_auth_client, "user@example.com")
    resp = await local_auth_client.post(
        "/api/v1/auth/local/signin",
        json={"email": "user@example.com", "password": "Wrong-pass-1"},
    )
    assert resp.status_code == 401


async def test_signin_unknown_user_401(local_auth_client):
    resp = await local_auth_client.post(
        "/api/v1/auth/local/signin",
        json={"email": "nobody@example.com", "password": "Str0ng-pass!"},
    )
    assert resp.status_code == 401


async def test_local_jwt_verifies_via_auth_me(local_auth_client):
    signup = await _signup(local_auth_client, "jwt@example.com")
    token = signup.json()["access_token"]
    me = await local_auth_client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
    )
    assert me.status_code == 200
    assert me.json()["email"] == "jwt@example.com"
    assert "password_hash" not in me.json()


async def test_signup_twice_same_email_400(local_auth_client):
    await _signup(local_auth_client, "dup@example.com")
    resp = await _signup(local_auth_client, "dup@example.com")
    assert resp.status_code == 400


async def test_weak_password_rejected(local_auth_client):
    resp = await _signup(local_auth_client, "weak@example.com", password="short")
    assert resp.status_code in (400, 422)
    assert "password" in resp.text.lower()


async def test_signup_when_registration_closed_401(local_auth_client, firestore_client):
    await _signup(local_auth_client, "first@example.com")
    # Close registration after the first (admin) account exists.
    FirestoreDB(client=firestore_client).set(
        deployment_module.DEPLOYMENT_SETTINGS,
        deployment_module.DEPLOYMENT_DOC_ID,
        {"registration_open": False},
    )
    resp = await _signup(local_auth_client, "late@example.com")
    assert resp.status_code == 401


async def test_password_survives_profile_update(local_auth_client, firestore_client):
    """A normalized user written back must not wipe the bcrypt hash."""
    signup = await _signup(local_auth_client, "keep@example.com")
    token = signup.json()["access_token"]
    # Sign in again: authenticate_local_user writes the user doc back.
    resp = await local_auth_client.post(
        "/api/v1/auth/local/signin",
        json={"email": "keep@example.com", "password": "Str0ng-pass!"},
    )
    assert resp.status_code == 200
    stored = FirestoreDB(client=firestore_client).get("users", signup.json()["user"]["id"])
    assert stored["password_hash"].startswith("$2")
    # And /auth/me still works with the original token afterwards.
    me = await local_auth_client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
    )
    assert me.status_code == 200


async def test_ready_reports_backend(local_auth_client):
    resp = await local_auth_client.get("/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ready"
    assert body["storage_backend"] == settings.effective_storage_backend


async def test_demo_mode_first_signup_blocked_when_registration_closed(
    local_auth_client, firestore_client, monkeypatch
):
    """Public demo on an empty (ephemeral) DB: no first-user superuser."""
    monkeypatch.setattr(settings, "AGENTOS_MODE", "demo")
    FirestoreDB(client=firestore_client).set(
        deployment_module.DEPLOYMENT_SETTINGS,
        deployment_module.DEPLOYMENT_DOC_ID,
        {"registration_open": False},
    )
    resp = await _signup(local_auth_client, "visitor@example.com")
    assert resp.status_code == 401, resp.text


async def test_setup_completed_first_signup_blocked_when_registration_closed(
    local_auth_client, firestore_client
):
    """Headless setup done but no users yet (ephemeral DB): still closed."""
    FirestoreDB(client=firestore_client).set(
        deployment_module.DEPLOYMENT_SETTINGS,
        deployment_module.DEPLOYMENT_DOC_ID,
        {"registration_open": False, "setup_completed": True},
    )
    resp = await _signup(local_auth_client, "visitor@example.com")
    assert resp.status_code == 401, resp.text
