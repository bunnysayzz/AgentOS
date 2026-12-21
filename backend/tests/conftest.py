"""Pytest fixtures for Firestore-backed integration tests (no Firebase needed).

Uses an in-memory fake Firestore client and a monkeypatched Firebase token
verifier, so the whole suite runs offline and deterministically.
"""

import asyncio
import hashlib
import os
from typing import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.database import get_db
from app.core.db import FirestoreDB
from app.main import app
from tests.fake_firestore import FakeFirestoreClient

# ─── Local mode ───────────────────────────────────────
# Contract (see README "Run locally with no Firebase / no account"):
# AGENTOS_MODE=local or LOCAL_MODE=1 means no Firebase and no account:
# deps returns the synthetic local user below with a default workspace
# slug "local". Shared mode keeps Firebase-token auth. Tests that assert
# "unauthenticated → 401" must branch on is_local_mode() (see the
# guest-vs-local assertions in test_demo / test_gallery /
# test_workspace_rbac), and local-mode-only tests use local_mode_only.


def is_local_mode() -> bool:
    """True when the app under test runs in local mode (no account)."""
    return os.environ.get("AGENTOS_MODE") == "local" or os.environ.get("LOCAL_MODE") == "1"


# Synthetic local user returned by deps in local mode (no Firebase).
LOCAL_USER: dict = {
    "id": "local-user",
    "email": "local@agentos.local",
    "username": "local",
    "full_name": "Local User",
    "is_superuser": True,
    "is_active": True,
    "is_verified": True,
}

# Default workspace of the local user in local mode.
LOCAL_WORKSPACE: dict = {"slug": "local", "name": "Local"}


@pytest.fixture
def local_user() -> dict:
    """The synthetic local-mode user (data only, no app call)."""
    return dict(LOCAL_USER)


@pytest.fixture
def local_mode_only():
    """Skip the test unless the app runs in local mode.

    Use for assertions that only hold when no account is required
    (e.g. /auth/me with no token returns the local user).
    """
    if not is_local_mode():
        pytest.skip("local mode only (set AGENTOS_MODE=local or LOCAL_MODE=1)")
    return True


@pytest.fixture
def local_workspace() -> dict:
    """The default workspace of the local user in local mode (data only)."""
    return dict(LOCAL_WORKSPACE)


# ─── Async session scope ─────────────────────────────


@pytest.fixture(scope="session")
def event_loop():
    """Create a single event loop for the entire test session."""
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    loop.close()


# ─── Fake Firestore ──────────────────────────────────


@pytest.fixture
def firestore_client() -> FakeFirestoreClient:
    """A fresh in-memory Firestore per test."""
    return FakeFirestoreClient()


# ─── Fake Firebase token verification ────────────────


def fake_firebase_uid(email: str) -> str:
    """The uid the fake verifier binds to ``firebase.<email>`` tokens.

    Reauth tests must present this uid: Firebase reauth now requires
    the token subject to match the uid bound to the account.
    """
    return hashlib.sha256(f"firebase.{email}".encode()).hexdigest()[:28]


def fake_verify_firebase_token(token: str) -> dict:
    """Stand-in for app.core.firebase.verify_firebase_token.

    Token format: ``firebase.<email>`` (or ``firebase.<email>:<name>``).
    A token whose name ends with ``~<url>`` carries a picture claim (mirrors
    the Google ``picture`` claim). A name ending in ``!unverified`` carries
    ``email_verified=False``; every other token is verified, because the
    backend now refuses to create or link an account for an unverified
    email and the suite signs in as established users. Anything else
    raises ValueError, mirroring an invalid token.
    """
    if not token.startswith("firebase."):
        raise ValueError("Invalid Firebase token")
    body = token[len("firebase."):]
    # Split on the FIRST colon only - the optional name suffix may itself
    # contain colons (a Google photo URL like https://…).
    email, sep, name = body.partition(":")
    name = name if sep else email.split("@")[0]
    picture = None
    if "~" in name:
        name, picture = name.split("~", 1)
    email_verified = True
    if name.endswith("!unverified"):
        name = name[: -len("!unverified")] or email.split("@")[0]
        email_verified = False
    return {
        "uid": fake_firebase_uid(email),
        "email": email,
        "name": name,
        "picture": picture,
        "email_verified": email_verified,
    }


@pytest.fixture(autouse=True)
def fake_firebase_token_auth(monkeypatch, firestore_client):
    """Wire the fake Firestore + fake token verifier into the app."""
    from app.api import auth as auth_module
    from app.api import deps as deps_module
    from app.core import firebase as firebase_core

    # Rate limiting is in-memory and global - reset windows so a fast test
    # run doesn't trip the per-minute caps (each test starts fresh).
    from app.core.rate_limit import reset_rate_limits
    reset_rate_limits()

    # The provider-config TTL cache is module-global - drop it so a test never
    # sees another test's cached provider list.
    from app.services.provider_service import invalidate_provider_cache
    invalidate_provider_cache()

    # Same for the dashboard/counts read cache: keys are per user /
    # workspace, and the test user id is stable across tests while the
    # fake Firestore is fresh per test, so a stale entry would hand a
    # later test an earlier test's numbers.
    from app.services.read_cache import clear_read_cache
    clear_read_cache()

    # Deterministic DNS for fake hosts: the SSRF guard resolves at
    # registration and pins at send time, so example/test hosts must
    # resolve to a public address offline. Real hosts keep real DNS,
    # and tests that stub _resolve_host themselves still win.
    from app.services import ssrf_guard as ssrf_module

    real_resolve = ssrf_module._resolve_host

    def fake_resolve(hostname):
        host = (hostname or "").lower()
        if host.endswith((".example.com", ".example.org", ".example.net", ".test")) or host in (
            "example.com", "example.org", "example.net", "hooks.slack.com",
        ):
            return ["93.184.216.34"]
        return real_resolve(hostname)

    monkeypatch.setattr(ssrf_module, "_resolve_host", fake_resolve)

    monkeypatch.setattr(deps_module, "verify_firebase_token", fake_verify_firebase_token)
    monkeypatch.setattr(auth_module, "verify_firebase_token", fake_verify_firebase_token)
    monkeypatch.setattr(firebase_core, "verify_firebase_token", fake_verify_firebase_token)

    # Tests run as an instance where the operator opened signup (the old
    # default): most tests create users by first sign-in, which needs
    # registration open. Fresh-install defaults are asserted directly in
    # test_deployment_config, where tests replace the settings doc, and
    # tests for the closed posture store registration_open False
    # themselves. Seeding here never leaks into those: a stored value is
    # per-test fake Firestore, wiped with the next test.
    # allow_user_provider_keys is likewise on here only so the existing
    # provider tests (ordinary users managing provider keys) keep their
    # posture: the prod default is False, and the gate itself is tested
    # in test_settings_enforcement with the setting explicitly off/on.
    from app.core import deployment as deployment_module

    FirestoreDB(client=firestore_client).set(
        deployment_module.DEPLOYMENT_SETTINGS,
        deployment_module.DEPLOYMENT_DOC_ID,
        {"registration_open": True, "allow_user_provider_keys": True},
    )

    def _override_get_db():
        yield FirestoreDB(client=firestore_client)

    # ``get_db`` builds a fresh handle per request (T22, B16), so there
    # is no module singleton to patch anymore: the dependency override
    # below is the only wiring.
    app.dependency_overrides[get_db] = _override_get_db
    yield
    app.dependency_overrides.clear()


# ─── Test client ──────────────────────────────────────


@pytest_asyncio.fixture
async def client() -> AsyncGenerator[AsyncClient, None]:
    """FastAPI test client with the fake Firestore wired in."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


# ─── Service-level session (replaces the old SQLAlchemy db_session) ──


@pytest.fixture
async def db_session(firestore_client) -> FirestoreDB:
    """A Firestore-backed DB handle for direct service-level tests."""
    return FirestoreDB(client=firestore_client)


# ─── Test user fixtures ───────────────────────────────


@pytest_asyncio.fixture
async def test_user_data():
    """Default test user registration data."""
    return {
        "email": "test@example.com",
        "username": "testuser",
        "full_name": "Test User",
    }


@pytest_asyncio.fixture
async def test_user(client: AsyncClient, test_user_data: dict) -> dict:
    """Create a Firebase-token user via auto-registration on first /auth/me."""
    token = f"firebase.{test_user_data['email']}:{test_user_data['full_name']}"
    resp = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    data = resp.json()
    return {
        "id": data["id"],
        "email": data["email"],
        "username": data["username"],
        "full_name": data["full_name"],
        "access_token": token,
        "refresh_token": token,
    }


@pytest_asyncio.fixture
async def auth_headers(test_user: dict) -> dict:
    """Authorization headers for the test user."""
    return {"Authorization": f"Bearer {test_user['access_token']}"}


@pytest_asyncio.fixture
async def second_user(client: AsyncClient) -> dict:
    """Create and return a second user for multi-user tests."""
    token = "firebase.other@example.com:Other User"
    resp = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    data = resp.json()
    return {
        "id": data["id"],
        "email": data["email"],
        "username": data["username"],
        "auth_headers": {"Authorization": f"Bearer {token}"},
    }


# ─── Test workspace fixture ───────────────────────────


@pytest_asyncio.fixture
async def test_workspace(client: AsyncClient, auth_headers: dict) -> dict:
    """Create and return a test workspace."""
    response = await client.post(
        "/api/v1/workspaces/",
        json={"name": "Test Workspace", "description": "A workspace for testing"},
        headers=auth_headers,
    )
    assert response.status_code == 201
    return response.json()


# ─── Provider config fixture ──────────────────────────


@pytest_asyncio.fixture
async def openai_provider(client: AsyncClient, auth_headers: dict) -> dict:
    """Configure the OpenAI provider through the API."""
    response = await client.put(
        "/api/v1/mcp/providers/openai",
        json={
            "provider": "openai",
            "api_key": "sk-test-1234567890abcdef",
            "default_model": "gpt-4o-mini",
        },
        headers=auth_headers,
    )
    assert response.status_code == 200
    return response.json()


# ─── Fake HTTP transport for mocking provider connections ──


class FakeResponse:
    def __init__(self, status_code: int = 200, json_data: dict | None = None):
        self.status_code = status_code
        self._json_data = json_data or {}

    def json(self) -> dict:
        return self._json_data


class FakeAsyncClient:
    """Drop-in replacement for httpx.AsyncClient used in tests."""

    def __init__(self, *args, **kwargs):
        self._get_response = FakeResponse(200, {"data": [{"id": "gpt-4o"}]})
        self._post_response = FakeResponse(
            200,
            {
                "content": [{"text": "ok"}],
                "usage": {"input_tokens": 3, "output_tokens": 3},
            },
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url: str, **kwargs) -> FakeResponse:
        return self._get_response

    async def post(self, url: str, **kwargs) -> FakeResponse:
        return self._post_response


# ─── Mocked OpenAI-compatible LLM call ────────────────


async def fake_openai_compatible_call(
    api_key: str,
    messages: list[dict],
    model: str,
    temperature: float,
    max_tokens: int | None,
    base_url: str = "https://api.openai.com/v1",
) -> dict:
    """Canned OpenAI-format response used to mock MCP chat calls."""
    return {
        "choices": [
            {"message": {"role": "assistant", "content": "Mock LLM response"}, "finish_reason": "stop"}
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }
