"""Dynamic email: Settings SMTP, env precedence, tokens, demo gate.

Covers the owner rules: provider presets, write only encrypted
password, test email with inline error, complete env wins read only,
partial env warns and is ignored, honest email off states with admin
copy links, verify 24h and reset 45min hashed single use tokens with
POST redeem, rate limits, and the guest demo hard gate where no SMTP
client is ever constructed.
"""

import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from app.core import deployment as deployment_module
from app.core.config import settings
from app.core.db import FirestoreDB
from app.services import email_service

SECRET = "re_test_secret_value_123"


class FakeSMTP:
    instances = []

    def __init__(self, host, port, timeout=None):
        self.host = host
        self.port = port
        self.started_tls = False
        self.login_args = None
        self.messages = []
        FakeSMTP.instances.append(self)

    def starttls(self):
        self.started_tls = True

    def login(self, username, password):
        self.login_args = (username, password)

    def send_message(self, msg):
        self.messages.append(msg)

    def quit(self):
        pass


@pytest.fixture
def fake_smtp(monkeypatch):
    FakeSMTP.instances = []
    monkeypatch.setattr(email_service.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(email_service.smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


@pytest.fixture
def no_smtp_env(monkeypatch):
    for attr, value in (
        ("SMTP_HOST", ""), ("SMTP_USERNAME", ""), ("SMTP_PASSWORD", ""),
        ("SMTP_FROM", ""), ("SMTP_FROM_NAME", ""), ("SMTP_PROVIDER", ""),
        ("SMTP_TLS_MODE", ""), ("AGENTOS_PUBLIC_URL", ""),
    ):
        monkeypatch.setattr(settings, attr, value)
    monkeypatch.setattr(settings, "AGENTOS_MODE", "shared")
    monkeypatch.setattr(settings, "LOCAL_MODE", False)


async def _admin(client):
    resp = await client.post(
        "/api/v1/auth/local/signup",
        json={"email": "admin@example.com", "password": "Str0ng-pass!",
              "full_name": "Admin"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["user"]["is_superuser"] is True
    return {"Authorization": f"Bearer {data['access_token']}"}, data


async def _save_email(client, headers, **overrides):
    body = {
        "provider": "resend",
        "host": "smtp.resend.com",
        "port": 587,
        "username": "resend",
        "password": SECRET,
        "from_name": "AgentOS",
        "from_address": "noreply@example.com",
        "tls_mode": "starttls",
        "public_url": "https://agentos.example.com",
        "enabled": True,
    }
    body.update(overrides)
    return await client.patch("/api/v1/admin/settings/email", json=body, headers=headers)


async def test_presets_and_off_state(client, no_smtp_env):
    headers, _ = await _admin(client)
    resp = await client.get("/api/v1/admin/settings/email", headers=headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "off"
    assert data["configured"] is False
    keys = [p["key"] for p in data["presets"]]
    assert keys == ["resend", "brevo", "mailgun", "ses", "gmail", "custom"]
    gmail = next(p for p in data["presets"] if p["key"] == "gmail")
    assert gmail["host"] == "smtp.gmail.com"
    assert "app password" in gmail["username_hint"]


async def test_save_encrypts_password_and_never_returns_it(
    client, firestore_client, no_smtp_env
):
    headers, _ = await _admin(client)
    resp = await _save_email(client, headers)
    assert resp.status_code == 200, resp.text
    assert SECRET not in resp.text
    saved = resp.json()["settings"]
    assert saved["status"] == "connected"
    assert saved["password_set"] is True
    assert "password" not in saved

    db = FirestoreDB(client=firestore_client)
    doc = db.get(deployment_module.DEPLOYMENT_SETTINGS,
                 deployment_module.DEPLOYMENT_DOC_ID)
    assert doc["email_password_encrypted"] != SECRET
    assert SECRET not in str(doc)

    # Blank password on save keeps the saved one.
    resp = await _save_email(client, headers, password="", from_name="Renamed")
    assert resp.status_code == 200, resp.text
    assert resp.json()["settings"]["password_set"] is True
    cfg = email_service.resolve_email_config(db)
    assert cfg["password"] == SECRET

    # Audit has no secret either.
    audit = db.query("admin_audit")
    assert SECRET not in str(audit)
    assert any(r["action"] == "settings.email_updated" for r in audit)


async def test_clear_password_and_incomplete_state(client, no_smtp_env):
    headers, _ = await _admin(client)
    await _save_email(client, headers)
    resp = await client.patch(
        "/api/v1/admin/settings/email",
        json={"clear_password": True},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    saved = resp.json()["settings"]
    assert saved["password_set"] is False
    assert saved["configured"] is False
    assert saved["status"] == "incomplete"


async def test_complete_env_wins_and_form_is_read_only(
    client, no_smtp_env, monkeypatch
):
    headers, _ = await _admin(client)
    await _save_email(client, headers)
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.env.example.com")
    monkeypatch.setattr(settings, "SMTP_FROM", "env@example.com")
    monkeypatch.setattr(settings, "SMTP_USERNAME", "envuser")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "env-secret")
    resp = await client.get("/api/v1/admin/settings/email", headers=headers)
    data = resp.json()
    assert data["source"] == "env"
    assert data["read_only"] is True
    assert data["host"] == "smtp.env.example.com"
    assert data["from_address"] == "env@example.com"
    assert "env-secret" not in resp.text
    resp = await _save_email(client, headers)
    assert resp.status_code == 400
    assert "environment variables" in resp.json()["detail"]


async def test_partial_env_warns_and_is_ignored(client, no_smtp_env, monkeypatch):
    headers, _ = await _admin(client)
    await _save_email(client, headers)
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.half.example.com")
    resp = await client.get("/api/v1/admin/settings/email", headers=headers)
    data = resp.json()
    assert data["env_state"] == "partial"
    assert data["read_only"] is False
    # Saved config still wins, fields are never merged with env.
    assert data["host"] == "smtp.resend.com"
    assert data["configured"] is True
    assert any("incomplete" in w for w in data["warnings"])


async def test_test_email_sends_and_records_status(
    client, no_smtp_env, fake_smtp
):
    headers, _ = await _admin(client)
    await _save_email(client, headers)
    resp = await client.post(
        "/api/v1/admin/settings/email/test",
        json={"to": "admin@example.com"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["ok"] is True
    assert len(fake_smtp.instances) == 1
    server = fake_smtp.instances[0]
    assert server.host == "smtp.resend.com"
    assert server.started_tls is True
    assert server.login_args == ("resend", SECRET)
    assert server.messages[0]["To"] == "admin@example.com"

    resp = await client.get("/api/v1/admin/settings/email", headers=headers)
    assert resp.json()["last_test_ok"] is True
    assert resp.json()["last_test_at"]


async def test_test_email_uses_unsaved_form_and_inline_error(
    client, no_smtp_env, monkeypatch
):
    headers, _ = await _admin(client)

    class BoomSMTP(FakeSMTP):
        def login(self, username, password):
            raise RuntimeError(f"535 auth failed for {password}")

    monkeypatch.setattr(email_service.smtplib, "SMTP", BoomSMTP)
    resp = await client.post(
        "/api/v1/admin/settings/email/test",
        json={
            "to": "admin@example.com", "provider": "custom",
            "host": "smtp.unsaved.example.com", "port": 587,
            "username": "u", "password": SECRET,
            "from_address": "noreply@example.com", "tls_mode": "starttls",
        },
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is False
    assert "535 auth failed" in body["detail"]
    # The password is scrubbed out of the provider error.
    assert SECRET not in resp.text


async def test_demo_gate_never_constructs_smtp(
    client, firestore_client, no_smtp_env, fake_smtp, monkeypatch
):
    headers, _ = await _admin(client)
    await _save_email(client, headers)
    monkeypatch.setattr(settings, "AGENTOS_MODE", "demo")
    # Signed-in operator mail works on the demo/hosted deployment
    # once a sender is configured (verification, send-email tool).
    resp = await client.post(
        "/api/v1/admin/settings/email/test",
        json={"to": "admin@example.com"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["ok"] is True
    sent = len(fake_smtp.instances)
    assert sent >= 1

    # Guests still never construct an SMTP client.
    db = FirestoreDB(client=firestore_client)
    result = await email_service.send_email(
        db, "a@example.com", "hi", "body", user={"is_guest": True}
    )
    assert result["suppressed"] is True
    assert len(fake_smtp.instances) == sent


async def test_email_off_reset_is_honest_and_copy_link_works(
    client, no_smtp_env
):
    headers, _ = await _admin(client)
    resp = await client.post(
        "/api/v1/auth/local/signup",
        json={"email": "user@example.com", "password": "Str0ng-pass!"},
    )
    assert resp.status_code == 200

    resp = await client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": "user@example.com"},
    )
    assert resp.status_code == 200
    assert resp.json()["email_enabled"] is False
    assert "not set up" in resp.json()["message"]

    # Admin copies a reset link by hand, user redeems it by POST.
    resp = await client.post(
        "/api/v1/admin/email/copy-link",
        json={"email": "user@example.com", "purpose": "reset"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    link = resp.json()["link"]
    token = link.split("token=")[1]
    resp = await client.post(
        "/api/v1/auth/password-reset/redeem",
        json={"token": token, "new_password": "New-pass-123!"},
    )
    assert resp.status_code == 200, resp.text
    # Single use: the same token is dead now.
    resp = await client.post(
        "/api/v1/auth/password-reset/redeem",
        json={"token": token, "new_password": "Other-pass-123!"},
    )
    assert resp.status_code == 400
    # New password signs in, old one does not, no auto login happened.
    resp = await client.post(
        "/api/v1/auth/local/signin",
        json={"email": "user@example.com", "password": "New-pass-123!"},
    )
    assert resp.status_code == 200
    resp = await client.post(
        "/api/v1/auth/local/signin",
        json={"email": "user@example.com", "password": "Str0ng-pass!"},
    )
    assert resp.status_code == 401


async def test_signup_sends_verify_and_post_redeem_verifies(
    client, firestore_client, no_smtp_env, fake_smtp
):
    headers, _ = await _admin(client)
    await _save_email(client, headers)
    resp = await client.post(
        "/api/v1/auth/local/signup",
        json={"email": "new@example.com", "password": "Str0ng-pass!"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["user"]["is_verified"] is False
    assert len(fake_smtp.instances) == 1
    body = fake_smtp.instances[0].messages[0].get_content()
    assert "https://agentos.example.com/verify-email?token=" in body
    token = body.split("token=")[1].split()[0].strip()

    # Token is stored hashed only.
    db = FirestoreDB(client=firestore_client)
    rows = db.query("email_tokens")
    assert rows and rows[0]["token_hash"] == hashlib.sha256(token.encode()).hexdigest()
    assert token not in str(rows)
    expires = datetime.fromisoformat(rows[0]["expires_at"].replace("Z", "+00:00"))
    delta = expires - datetime.now(timezone.utc)
    assert timedelta(hours=23) < delta <= timedelta(hours=24)

    # GET redeem does not exist, scanners cannot burn the token.
    resp = await client.get(f"/api/v1/auth/email/verify/redeem?token={token}")
    assert resp.status_code in (404, 405)

    resp = await client.post(
        "/api/v1/auth/email/verify/redeem", json={"token": token}
    )
    assert resp.status_code == 200, resp.text
    user = db.query("users", "email", "new@example.com")[0]
    assert user["is_verified"] is True
    resp = await client.post(
        "/api/v1/auth/email/verify/redeem", json={"token": token}
    )
    assert resp.status_code == 400


async def test_reset_request_uniform_and_revokes_sessions(
    client, firestore_client, no_smtp_env, fake_smtp
):
    headers, _ = await _admin(client)
    await _save_email(client, headers)
    resp = await client.post(
        "/api/v1/auth/local/signup",
        json={"email": "user@example.com", "password": "Str0ng-pass!"},
    )
    user_token = resp.json()["access_token"]
    fake_smtp.instances = []

    known = await client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": "user@example.com"},
    )
    unknown = await client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": "ghost@example.com"},
    )
    assert known.status_code == unknown.status_code == 200
    assert known.json() == unknown.json()
    assert len(fake_smtp.instances) == 1
    body = fake_smtp.instances[0].messages[0].get_content()
    token = body.split("token=")[1].split()[0].strip()

    db = FirestoreDB(client=firestore_client)
    row = db.query("email_tokens", "purpose", "reset")[0]
    expires = datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00"))
    delta = expires - datetime.now(timezone.utc)
    assert timedelta(minutes=30) < delta <= timedelta(minutes=60)

    resp = await client.post(
        "/api/v1/auth/password-reset/redeem",
        json={"token": token, "new_password": "New-pass-123!"},
    )
    assert resp.status_code == 200, resp.text
    # Old session is revoked.
    resp = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {user_token}"},
    )
    assert resp.status_code == 401


async def test_expired_and_wrong_purpose_tokens_refused(
    client, firestore_client, no_smtp_env
):
    headers, _ = await _admin(client)
    await client.post(
        "/api/v1/auth/local/signup",
        json={"email": "user@example.com", "password": "Str0ng-pass!"},
    )
    db = FirestoreDB(client=firestore_client)
    user = db.query("users", "email", "user@example.com")[0]
    token = email_service.create_email_token(db, user, "reset")
    # Wrong purpose.
    resp = await client.post(
        "/api/v1/auth/email/verify/redeem", json={"token": token}
    )
    assert resp.status_code == 400
    # Expired.
    row = db.query("email_tokens")[0]
    row["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(minutes=1)
    ).isoformat().replace("+00:00", "Z")
    db.set("email_tokens", row["id"], row)
    resp = await client.post(
        "/api/v1/auth/password-reset/redeem",
        json={"token": token, "new_password": "New-pass-123!"},
    )
    assert resp.status_code == 400


async def test_new_token_invalidates_old(client, firestore_client, no_smtp_env):
    await _admin(client)
    await client.post(
        "/api/v1/auth/local/signup",
        json={"email": "user@example.com", "password": "Str0ng-pass!"},
    )
    db = FirestoreDB(client=firestore_client)
    user = db.query("users", "email", "user@example.com")[0]
    first = email_service.create_email_token(db, user, "reset")
    second = email_service.create_email_token(db, user, "reset")
    resp = await client.post(
        "/api/v1/auth/password-reset/redeem",
        json={"token": first, "new_password": "New-pass-123!"},
    )
    assert resp.status_code == 400
    resp = await client.post(
        "/api/v1/auth/password-reset/redeem",
        json={"token": second, "new_password": "New-pass-123!"},
    )
    assert resp.status_code == 200


async def test_verify_resend_rate_limit(
    client, no_smtp_env, fake_smtp
):
    headers, _ = await _admin(client)
    await _save_email(client, headers)
    resp = await client.post(
        "/api/v1/auth/local/signup",
        json={"email": "new@example.com", "password": "Str0ng-pass!"},
    )
    user_headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    # Signup already sent one, an instant resend hits the cooldown.
    resp = await client.post(
        "/api/v1/auth/email/verify/request", headers=user_headers
    )
    assert resp.status_code == 429


async def test_reset_request_ip_rate_limit(client, no_smtp_env, fake_smtp):
    headers, _ = await _admin(client)
    await _save_email(client, headers)
    for _ in range(10):
        resp = await client.post(
            "/api/v1/auth/password-reset/request",
            json={"email": "ghost@example.com"},
        )
        assert resp.status_code == 200
    resp = await client.post(
        "/api/v1/auth/password-reset/request",
        json={"email": "ghost@example.com"},
    )
    assert resp.status_code == 429


async def test_metadata_host_refused(client, no_smtp_env):
    headers, _ = await _admin(client)
    resp = await _save_email(client, headers, host="169.254.169.254")
    assert resp.status_code == 400
    assert "metadata" in resp.json()["detail"]


async def test_non_admin_cannot_touch_email_settings(client, no_smtp_env):
    await _admin(client)
    resp = await client.post(
        "/api/v1/auth/local/signup",
        json={"email": "user@example.com", "password": "Str0ng-pass!"},
    )
    user_headers = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    resp = await client.get("/api/v1/admin/settings/email", headers=user_headers)
    assert resp.status_code == 403
    resp = await client.post(
        "/api/v1/admin/email/copy-link",
        json={"email": "user@example.com", "purpose": "reset"},
        headers=user_headers,
    )
    assert resp.status_code == 403


async def test_public_flags_report_email_enabled(
    client, no_smtp_env, fake_smtp
):
    resp = await client.get("/api/v1/admin/setup/status")
    assert resp.json()["email_enabled"] is False
    headers, _ = await _admin(client)
    await _save_email(client, headers)
    resp = await client.get("/api/v1/admin/setup/status")
    assert resp.json()["email_enabled"] is True


async def test_graphql_email_settings_round_trip(client, no_smtp_env):
    headers, _ = await _admin(client)
    mutation = """
    mutation {
      updateEmailSettings(input: {
        provider: "resend", host: "smtp.resend.com", port: 587,
        username: "resend", password: "%s",
        fromAddress: "noreply@example.com", tlsMode: "starttls",
        publicUrl: "https://agentos.example.com", enabled: true
      }) { status configured passwordSet host }
    }
    """ % SECRET
    resp = await client.post("/graphql", json={"query": mutation}, headers=headers)
    assert resp.status_code == 200, resp.text
    assert SECRET not in resp.text
    data = resp.json()["data"]["updateEmailSettings"]
    assert data == {
        "status": "connected", "configured": True,
        "passwordSet": True, "host": "smtp.resend.com",
    }
    resp = await client.post(
        "/graphql",
        json={"query": "{ emailSettings { status passwordSet } setupStatus { emailEnabled } }"},
        headers=headers,
    )
    assert resp.json()["data"]["emailSettings"]["status"] == "connected"
    assert resp.json()["data"]["setupStatus"]["emailEnabled"] is True


async def test_demo_workspace_tool_send_is_suppressed(
    client, firestore_client, no_smtp_env, fake_smtp
):
    headers, _ = await _admin(client)
    await _save_email(client, headers)
    db = FirestoreDB(client=firestore_client)
    db.set("workspaces", "demo-ws", {"id": "demo-ws", "is_demo": True})
    from app.services.builtin_tools import _send_email

    result = await _send_email(
        {"to": "a@example.com", "subject": "hi", "message": "body"},
        {"db": db, "workspace_id": "demo-ws"},
    )
    assert result["ok"] is False
    assert "guest demo" in result["error"]
    assert fake_smtp.instances == []
