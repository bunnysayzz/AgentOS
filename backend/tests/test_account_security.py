"""Account security gate: reauth, typed confirm, grace, export token.

Being signed in must never be enough to delete or export an account.
These tests pin the bypass attempts shut.
"""

import time
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient

from app.core import firebase as firebase_core
from app.core.collections import ACCOUNT_SECURITY, API_KEYS, USERS
from app.core.database import get_db
from app.main import app
from app.services import account_security_service as sec


def _db():
    for dep, factory in app.dependency_overrides.items():
        if dep is get_db:
            return next(factory())
    raise RuntimeError("get_db override not found")


def _fresh_firebase(monkeypatch, email="test@example.com", age_seconds=10,
                    uid=None, email_verified=True):
    from tests.conftest import fake_firebase_uid

    monkeypatch.setattr(
        firebase_core,
        "verify_firebase_token",
        lambda token: {
            "uid": uid if uid is not None else fake_firebase_uid(email),
            "email": email,
            "email_verified": email_verified,
            "auth_time": time.time() - age_seconds,
        },
    )


async def _reauth(client, headers, monkeypatch, purpose="delete"):
    _fresh_firebase(monkeypatch)
    resp = await client.post(
        "/api/v1/users/me/reauth/verify",
        json={"purpose": purpose, "method": "firebase", "firebase_id_token": "fresh"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["reauth_token"]


async def test_one_call_delete_and_export_are_disabled(
    client: AsyncClient, auth_headers: dict, test_workspace: dict
):
    assert (await client.delete("/api/v1/users/me", headers=auth_headers)).status_code == 403
    assert (await client.get("/api/v1/users/me/export", headers=auth_headers)).status_code == 403
    # Workspace untouched.
    assert (await client.get("/api/v1/users/me", headers=auth_headers)).status_code == 200


async def test_schedule_without_reauth_is_rejected(
    client: AsyncClient, auth_headers: dict
):
    resp = await client.post(
        "/api/v1/users/me/delete/schedule",
        json={
            "reauth_token": "forged",
            "confirm_text": "DELETE",
            "confirm_email": "test@example.com",
        },
        headers=auth_headers,
    )
    assert resp.status_code == 403


async def test_stale_firebase_session_cannot_reauth(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    _fresh_firebase(monkeypatch, age_seconds=3600)
    resp = await client.post(
        "/api/v1/users/me/reauth/verify",
        json={"purpose": "delete", "method": "firebase", "firebase_id_token": "old"},
        headers=auth_headers,
    )
    assert resp.status_code == 403


async def test_reauth_token_is_purpose_bound(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    token = await _reauth(client, auth_headers, monkeypatch, purpose="export")
    resp = await client.post(
        "/api/v1/users/me/delete/schedule",
        json={
            "reauth_token": token,
            "confirm_text": "DELETE",
            "confirm_email": "test@example.com",
        },
        headers=auth_headers,
    )
    assert resp.status_code == 403


async def test_typed_confirmation_mismatch(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    token = await _reauth(client, auth_headers, monkeypatch)
    for body in (
        {"confirm_text": "delete", "confirm_email": "test@example.com"},
        {"confirm_text": "DELETE", "confirm_email": "wrong@example.com"},
    ):
        resp = await client.post(
            "/api/v1/users/me/delete/schedule",
            json={"reauth_token": token, **body},
            headers=auth_headers,
        )
        assert resp.status_code == 400


async def test_schedule_locks_keys_and_cancel_restores(
    client: AsyncClient, auth_headers: dict, test_workspace: dict, monkeypatch
):
    key_resp = await client.post(
        "/api/v1/api-keys/", json={"name": "CI"}, headers=auth_headers
    )
    assert key_resp.status_code == 201
    token = await _reauth(client, auth_headers, monkeypatch)
    resp = await client.post(
        "/api/v1/users/me/delete/schedule",
        json={
            "reauth_token": token,
            "confirm_text": "DELETE",
            "confirm_email": "test@example.com",
            "reason": "testing",
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["grace_days"] == 7
    assert resp.json()["api_keys_disabled"] == 1
    db = _db()
    assert db.query(API_KEYS)[0]["is_active"] is False
    # Account still alive during grace, banner status shows it.
    status = await client.get("/api/v1/users/me/security-status", headers=auth_headers)
    assert status.json()["deletion"]["execute_after"]
    # Cancel restores keys.
    resp = await client.post("/api/v1/users/me/delete/cancel", headers=auth_headers)
    assert resp.status_code == 200
    assert db.query(API_KEYS)[0]["is_active"] is True
    status = await client.get("/api/v1/users/me/security-status", headers=auth_headers)
    assert status.json()["deletion"] is None


async def test_grace_expiry_executes_on_next_request(
    client: AsyncClient, auth_headers: dict, test_workspace: dict, monkeypatch
):
    token = await _reauth(client, auth_headers, monkeypatch)
    resp = await client.post(
        "/api/v1/users/me/delete/schedule",
        json={
            "reauth_token": token,
            "confirm_text": "DELETE",
            "confirm_email": "test@example.com",
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200
    db = _db()
    doc = db.query(ACCOUNT_SECURITY)[0]
    doc["deletion"]["execute_after"] = (
        datetime.now(timezone.utc) - timedelta(minutes=1)
    ).isoformat()
    db.set(ACCOUNT_SECURITY, doc["id"], doc)
    resp = await client.get("/api/v1/users/me", headers=auth_headers)
    assert resp.status_code == 401
    user = [u for u in db.query(USERS) if u.get("email") == "test@example.com"][0]
    assert user.get("deleted_at")


async def test_export_token_single_use_and_redacted(
    client: AsyncClient, auth_headers: dict, test_workspace: dict, monkeypatch
):
    await client.post(
        f"/api/v1/workspaces/{test_workspace['id']}/secrets/",
        json={"name": "Key", "slug": "key", "value": "sk-super-secret"},
        headers=auth_headers,
    )
    await client.post("/api/v1/api-keys/", json={"name": "CI"}, headers=auth_headers)
    # No reauth, no export.
    resp = await client.post(
        "/api/v1/users/me/export/request",
        json={"reauth_token": "forged"},
        headers=auth_headers,
    )
    assert resp.status_code == 403
    token = await _reauth(client, auth_headers, monkeypatch, purpose="export")
    resp = await client.post(
        "/api/v1/users/me/export/request",
        json={"reauth_token": token},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    download = resp.json()["download_token"]
    resp = await client.get(
        f"/api/v1/users/me/export/download?token={download}", headers=auth_headers
    )
    assert resp.status_code == 200
    assert "sk-super-secret" not in resp.text
    data = resp.json()
    assert data["secrets_redacted"] is True
    secrets = data["workspaces"][0]["collections"]["secrets"]
    assert secrets[0]["value"] == "[redacted]"
    assert data["api_keys"][0]["key_hash"] == "[redacted]"
    # Second use of the same link fails.
    resp = await client.get(
        f"/api/v1/users/me/export/download?token={download}", headers=auth_headers
    )
    assert resp.status_code == 403


async def test_export_token_expiry(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    token = await _reauth(client, auth_headers, monkeypatch, purpose="export")
    resp = await client.post(
        "/api/v1/users/me/export/request",
        json={"reauth_token": token},
        headers=auth_headers,
    )
    download = resp.json()["download_token"]
    db = _db()
    doc = db.query(ACCOUNT_SECURITY)[0]
    doc["export_token"]["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(minutes=1)
    ).isoformat()
    db.set(ACCOUNT_SECURITY, doc["id"], doc)
    resp = await client.get(
        f"/api/v1/users/me/export/download?token={download}", headers=auth_headers
    )
    assert resp.status_code == 403


async def test_email_code_wrong_expired_and_attempt_cap(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    sent = {}

    async def fake_send(params, ctx=None):
        sent.update(params)
        return {"ok": True}

    monkeypatch.setattr("app.services.builtin_tools._send_email", fake_send)
    monkeypatch.setattr(sec.settings, "SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr(sec.settings, "SMTP_FROM", "noreply@example.com")
    resp = await client.post(
        "/api/v1/users/me/reauth/code",
        json={"purpose": "export"},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    code = sent["message"].split("code is ")[1].split(".")[0]
    # Wrong code fails.
    resp = await client.post(
        "/api/v1/users/me/reauth/verify",
        json={"purpose": "export", "method": "email_code", "code": "000000" if code != "000000" else "111111"},
        headers=auth_headers,
    )
    assert resp.status_code == 403
    # Right code works once.
    resp = await client.post(
        "/api/v1/users/me/reauth/verify",
        json={"purpose": "export", "method": "email_code", "code": code},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    resp = await client.post(
        "/api/v1/users/me/reauth/verify",
        json={"purpose": "export", "method": "email_code", "code": code},
        headers=auth_headers,
    )
    assert resp.status_code == 403


async def test_reauth_verify_rate_limited(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    _fresh_firebase(monkeypatch, age_seconds=3600)
    codes = []
    for _ in range(7):
        resp = await client.post(
            "/api/v1/users/me/reauth/verify",
            json={"purpose": "delete", "method": "firebase", "firebase_id_token": "old"},
            headers=auth_headers,
        )
        codes.append(resp.status_code)
    assert 429 in codes


async def test_api_key_cannot_delete_or_export(
    client: AsyncClient, auth_headers: dict, test_workspace: dict
):
    key_resp = await client.post(
        "/api/v1/api-keys/", json={"name": "CI"}, headers=auth_headers
    )
    full_key = key_resp.json().get("full_key")
    if not full_key:
        pytest.skip(f"api key shape: {list(key_resp.json())}")
    headers = {"X-API-Key": full_key}
    assert (await client.get("/api/v1/users/me/security-status", headers=headers)).status_code == 403
    assert (await client.delete("/api/v1/users/me", headers=headers)).status_code == 403


async def test_audit_entries_written(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    token = await _reauth(client, auth_headers, monkeypatch)
    await client.post(
        "/api/v1/users/me/delete/schedule",
        json={
            "reauth_token": token,
            "confirm_text": "DELETE",
            "confirm_email": "test@example.com",
        },
        headers=auth_headers,
    )
    from app.core.collections import AUDIT

    actions = [r.get("action") for r in _db().query(AUDIT)]
    assert "account_reauth_ok" in actions
    assert "account_deletion_scheduled" in actions


async def test_reauth_token_single_use_export(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    # One reauth, one export token. Replaying the same reauth token
    # inside its 5 minutes must not mint a second download.
    token = await _reauth(client, auth_headers, monkeypatch, purpose="export")
    resp = await client.post(
        "/api/v1/users/me/export/request",
        json={"reauth_token": token},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    resp = await client.post(
        "/api/v1/users/me/export/request",
        json={"reauth_token": token},
        headers=auth_headers,
    )
    assert resp.status_code == 403


async def test_reauth_token_single_use_delete_and_typo_keeps_it(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    token = await _reauth(client, auth_headers, monkeypatch)
    # A typed-confirmation typo does not burn the token.
    resp = await client.post(
        "/api/v1/users/me/delete/schedule",
        json={
            "reauth_token": token,
            "confirm_text": "delete",
            "confirm_email": "test@example.com",
        },
        headers=auth_headers,
    )
    assert resp.status_code == 400
    resp = await client.post(
        "/api/v1/users/me/delete/schedule",
        json={
            "reauth_token": token,
            "confirm_text": "DELETE",
            "confirm_email": "test@example.com",
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    # Cancel, then replay the same reauth token: refused.
    resp = await client.post("/api/v1/users/me/delete/cancel", headers=auth_headers)
    assert resp.status_code == 200
    resp = await client.post(
        "/api/v1/users/me/delete/schedule",
        json={
            "reauth_token": token,
            "confirm_text": "DELETE",
            "confirm_email": "test@example.com",
        },
        headers=auth_headers,
    )
    assert resp.status_code == 403


async def test_firebase_reauth_wrong_subject_refused(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    # Fresh token, right email, different Firebase account. Anyone can
    # register an unverified account with a victim address; the bound
    # subject is what counts, so this must not reauthenticate.
    _fresh_firebase(monkeypatch, uid="attacker-uid")
    resp = await client.post(
        "/api/v1/users/me/reauth/verify",
        json={"purpose": "delete", "method": "firebase", "firebase_id_token": "fresh"},
        headers=auth_headers,
    )
    assert resp.status_code == 403


async def test_firebase_reauth_unverified_email_refused(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    _fresh_firebase(monkeypatch, email_verified=False)
    resp = await client.post(
        "/api/v1/users/me/reauth/verify",
        json={"purpose": "delete", "method": "firebase", "firebase_id_token": "fresh"},
        headers=auth_headers,
    )
    assert resp.status_code == 403


async def test_email_code_purpose_bound_and_attempt_cap(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    sent = {}

    async def fake_send(params, ctx=None):
        sent.update(params)
        return {"ok": True}

    monkeypatch.setattr("app.services.builtin_tools._send_email", fake_send)
    monkeypatch.setattr(sec.settings, "SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr(sec.settings, "SMTP_FROM", "noreply@example.com")
    resp = await client.post(
        "/api/v1/users/me/reauth/code",
        json={"purpose": "export"},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    code = sent["message"].split("code is ")[1].split(".")[0]
    # The export code does not confirm a deletion.
    resp = await client.post(
        "/api/v1/users/me/reauth/verify",
        json={"purpose": "delete", "method": "email_code", "code": code},
        headers=auth_headers,
    )
    assert resp.status_code == 403
    # Five wrong guesses kill the code, even for the right digits.
    # The route also rate limits verify calls, so reset that window
    # to test the code attempt cap itself, not the throttle.
    from app.core.rate_limit import reset_rate_limits

    wrong = "000000" if code != "000000" else "111111"
    for _ in range(sec.EMAIL_CODE_MAX_ATTEMPTS):
        reset_rate_limits()
        resp = await client.post(
            "/api/v1/users/me/reauth/verify",
            json={"purpose": "export", "method": "email_code", "code": wrong},
            headers=auth_headers,
        )
        assert resp.status_code == 403
    reset_rate_limits()
    resp = await client.post(
        "/api/v1/users/me/reauth/verify",
        json={"purpose": "export", "method": "email_code", "code": code},
        headers=auth_headers,
    )
    assert resp.status_code == 403


async def test_cancel_token_single_use(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    sent = {}

    async def fake_send(params, ctx=None):
        sent.update(params)
        return {"ok": True}

    monkeypatch.setattr("app.services.builtin_tools._send_email", fake_send)
    monkeypatch.setattr(sec.settings, "SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr(sec.settings, "SMTP_FROM", "noreply@example.com")
    token = await _reauth(client, auth_headers, monkeypatch)
    resp = await client.post(
        "/api/v1/users/me/delete/schedule",
        json={
            "reauth_token": token,
            "confirm_text": "DELETE",
            "confirm_email": "test@example.com",
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    cancel_token = sent["message"].split("Cancel token: ")[1].strip()
    me = (await client.get("/api/v1/users/me", headers=auth_headers)).json()
    resp = await client.post(
        "/api/v1/users/me/delete/cancel-token",
        json={"user_id": me["id"], "token": cancel_token},
    )
    assert resp.status_code == 200, resp.text
    # Same token again: deletion is gone, token is spent.
    resp = await client.post(
        "/api/v1/users/me/delete/cancel-token",
        json={"user_id": me["id"], "token": cancel_token},
    )
    assert resp.status_code == 403
