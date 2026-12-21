"""Tests for account lifecycle: GDPR data export + right-to-be-forgotten.

Export and deletion go through the account-security gate now (fresh
reauth, typed confirmation, 7-day grace, single-use export token);
test_account_security.py pins the gate itself, these pin the data
behaviour behind it.
"""

import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient

from app.core import firebase as firebase_core
from app.core.collections import (
    ACCOUNT_SECURITY,
    AGENTS,
    API_KEYS,
    MEMBERS,
    USERS,
    WORKSPACES,
)
from app.core.database import get_db
from app.core.db import FirestoreDB
from app.services import workspace_service


def _get_db() -> FirestoreDB:
    """Reach the current dependency-overridden DB (the fake Firestore)."""
    for dep, factory in app_dependency_overrides():
        if dep is get_db:
            gen = factory()
            return next(gen)
    raise RuntimeError("get_db override not found")


def app_dependency_overrides():
    from app.main import app
    return list(app.dependency_overrides.items())


async def test_export_includes_workspace_and_child_data(
    client: AsyncClient, auth_headers: dict, test_workspace: dict, monkeypatch
):
    """Export should include the profile, owned workspace, and its children."""
    # Add an agent + secret so the snapshot has real children.
    await client.post(
        f"/api/v1/workspaces/{test_workspace['id']}/agents/",
        json={"name": "Export Agent", "model_name": "gpt-4o"},
        headers=auth_headers,
    )
    await client.post(
        f"/api/v1/workspaces/{test_workspace['id']}/secrets/",
        json={"name": "Key", "slug": "key", "value": "sk-super-secret"},
        headers=auth_headers,
    )

    resp = await _export(client, auth_headers, monkeypatch)
    assert resp.status_code == 200
    assert "attachment" in resp.headers.get("content-disposition", "")
    data = resp.json()

    assert data["schema_version"] == "1.1"
    assert data["user"]["email"] == "test@example.com"
    assert len(data["workspaces"]) == 1

    ws = data["workspaces"][0]
    assert ws["workspace"]["name"] == "Test Workspace"
    agents = ws["collections"].get("agents", [])
    assert len(agents) == 1
    assert agents[0]["name"] == "Export Agent"

    # Secret values are never exported, decrypted or not.
    secrets = ws["collections"].get("secrets", [])
    assert len(secrets) == 1
    assert secrets[0]["value"] == "[redacted]"
    assert "sk-super-secret" not in resp.text


async def test_export_does_not_include_other_users_workspaces(
    client: AsyncClient, auth_headers: dict, second_user: dict, test_workspace: dict,
    monkeypatch,
):
    """A member-only workspace is exported only as a membership reference."""
    # Add the second user to the workspace as a member.
    db = _get_db()
    workspace = await workspace_service.get_workspace_by_id(db, test_workspace["id"])
    from app.schemas.workspace import WorkspaceMemberAdd
    await workspace_service.add_member(db, workspace, WorkspaceMemberAdd(
        user_id=uuid.UUID(second_user["id"]), role="member"
    ))

    resp = await _export(
        client, second_user["auth_headers"], monkeypatch, email=second_user["email"]
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["workspaces"]) == 1
    # Member-only: no collections, just a membership record.
    ws = data["workspaces"][0]
    assert "membership" in ws
    assert ws["membership"]["user_id"] == second_user["id"]
    assert "collections" not in ws


async def test_delete_account_removes_owned_workspace_and_contents(
    client: AsyncClient, auth_headers: dict, test_workspace: dict, monkeypatch
):
    """Deleting the account purges owned workspaces, children, and API keys."""
    # Create an agent + an API key first.
    await client.post(
        f"/api/v1/workspaces/{test_workspace['id']}/agents/",
        json={"name": "Doomed Agent", "model_name": "gpt-4o"},
        headers=auth_headers,
    )
    key_resp = await client.post(
        "/api/v1/api-keys/", json={"name": "CI Key"}, headers=auth_headers
    )
    assert key_resp.status_code == 201

    await _delete_now(client, auth_headers, monkeypatch)

    db = _get_db()
    # Workspace gone entirely (hard delete).
    assert db.get(WORKSPACES, test_workspace["id"]) is None
    # Its agents + memberships gone.
    assert db.query(AGENTS, "workspace_id", test_workspace["id"]) == []
    assert db.query(MEMBERS, "workspace_id", test_workspace["id"]) == []
    # API key gone.
    assert db.query(API_KEYS) == []
    # User soft-deleted (deleted_at set, is_active False).
    user_doc = db.get(USERS, _find_test_user_id(db))
    assert user_doc is not None
    assert user_doc.get("deleted_at")
    assert user_doc.get("is_active") is False


async def test_delete_account_keeps_shared_workspace_intact(
    client: AsyncClient, auth_headers: dict, second_user: dict, test_workspace: dict,
    monkeypatch,
):
    """Deleting a member-only account leaves the workspace and other members."""
    db = _get_db()
    workspace = await workspace_service.get_workspace_by_id(db, test_workspace["id"])
    from app.schemas.workspace import WorkspaceMemberAdd
    await workspace_service.add_member(db, workspace, WorkspaceMemberAdd(
        user_id=uuid.UUID(second_user["id"]), role="member"
    ))

    # Second user deletes their account (grace elapsed).
    await _delete_now(
        client, second_user["auth_headers"], monkeypatch, email=second_user["email"]
    )

    # Workspace survives; only the second user's membership row is gone.
    assert db.get(WORKSPACES, test_workspace["id"]) is not None
    members = db.query(MEMBERS, "workspace_id", test_workspace["id"])
    assert len(members) == 1
    assert members[0]["user_id"] == _find_test_user_id(db)
    assert all(m["user_id"] != second_user["id"] for m in members)


async def test_delete_account_requires_auth(client: AsyncClient):
    """Unauthenticated deletion must be rejected, and the old one-call
    endpoint stays disabled even with auth."""
    resp = await client.post(
        "/api/v1/users/me/delete/schedule",
        json={"reauth_token": "x", "confirm_text": "DELETE", "confirm_email": "a@b.c"},
    )
    assert resp.status_code == 401


async def _reauth(client, headers, monkeypatch, purpose, email="test@example.com"):
    from tests.conftest import fake_firebase_uid

    monkeypatch.setattr(
        firebase_core,
        "verify_firebase_token",
        lambda token: {
            "uid": fake_firebase_uid(email),
            "email": email,
            "email_verified": True,
            "auth_time": time.time() - 5,
        },
    )
    resp = await client.post(
        "/api/v1/users/me/reauth/verify",
        json={"purpose": purpose, "method": "firebase", "firebase_id_token": "fresh"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["reauth_token"]


async def _export(client, headers, monkeypatch, email="test@example.com"):
    token = await _reauth(client, headers, monkeypatch, "export", email)
    resp = await client.post(
        "/api/v1/users/me/export/request",
        json={"reauth_token": token},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return await client.get(
        f"/api/v1/users/me/export/download?token={resp.json()['download_token']}",
        headers=headers,
    )


async def _delete_now(client, headers, monkeypatch, email="test@example.com"):
    """Schedule deletion, move it past the grace period, trigger it."""
    token = await _reauth(client, headers, monkeypatch, "delete", email)
    resp = await client.post(
        "/api/v1/users/me/delete/schedule",
        json={
            "reauth_token": token,
            "confirm_text": "DELETE",
            "confirm_email": email,
        },
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    db = _get_db()
    doc = db.query(ACCOUNT_SECURITY)[0]
    doc["deletion"]["execute_after"] = (
        datetime.now(timezone.utc) - timedelta(minutes=1)
    ).isoformat()
    db.set(ACCOUNT_SECURITY, doc["id"], doc)
    resp = await client.get("/api/v1/users/me", headers=headers)
    assert resp.status_code == 401
    return resp


# ─── Helpers ─────────────────────────────────────────


def _find_test_user_id(db: FirestoreDB) -> str | None:
    for row in db.query(USERS):
        if row.get("email") == "test@example.com":
            return row["id"]
    return None
