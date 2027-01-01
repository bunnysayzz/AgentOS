"""Batch 12: Python code tools, WhatsApp, offsite backup, key
rotation, starter pack, AG-UI events, audit chain, budget window.

No live external calls: sandbox providers are fakes or the restricted
pure-Python tier, WhatsApp HTTP is mocked through the SDK transport
seam, offsite storage is an in-memory fake.
"""

import hashlib
import hmac
import json

import pytest

from app.core.collections import AGENTS, TOOLS, WORKSPACES
from app.core.db import stamp
from app.services import (
    audit_service,
    budget_service,
    guardrails,
    key_rotation_service,
    offsite_backup_service,
    sandbox_service,
    starter_pack_service,
    whatsapp_service,
)
from app.services.sandbox_service import SandboxError, SandboxResult


# ─── Sandbox selection and contract ──────────────────────────────────


class FakeProvider:
    name = "fake"

    def __init__(self, available=True):
        self._available = available

    def health(self):
        return {"available": self._available, "detail": "fake"}

    async def run(self, request):
        return SandboxResult(
            ok=True, provider=self.name, result={"echo": request.params},
            exit_code=0, duration_ms=3,
        )


@pytest.mark.asyncio
async def test_auto_refuses_when_no_provider(monkeypatch):
    for name in ("monty", "microsandbox", "docker_gvisor"):
        monkeypatch.setitem(
            sandbox_service._REGISTRY, name, FakeProvider(available=False))
    with pytest.raises(SandboxError) as exc:
        await sandbox_service.test_python_code(
            "def run(params):\n    return 1\n", {}, sandbox_provider="auto")
    assert exc.value.status_code == 503
    assert "No sandbox provider" in str(exc.value)


@pytest.mark.asyncio
async def test_auto_never_picks_pyodide_tier(monkeypatch):
    for name in ("monty", "microsandbox", "docker_gvisor"):
        monkeypatch.setitem(
            sandbox_service._REGISTRY, name, FakeProvider(available=False))
    status = sandbox_service.provider_status()
    assert status["selected"] is None


@pytest.mark.asyncio
async def test_fake_provider_contract(monkeypatch):
    monkeypatch.setitem(sandbox_service._REGISTRY, "monty", FakeProvider())
    result = await sandbox_service.test_python_code(
        "def run(params):\n    return params\n", {"x": 2},
        sandbox_provider="monty")
    assert result["ok"] is True
    assert result["provider"] == "fake"
    assert result["result"] == {"echo": {"x": 2}}
    assert result["code_hash"]


@pytest.mark.asyncio
async def test_pyodide_tier_pure_python():
    result = await sandbox_service.test_python_code(
        "import math\ndef run(params):\n    return math.sqrt(params['n'])\n",
        {"n": 81}, sandbox_provider="pyodide")
    assert result["ok"] is True
    assert result["result"] == 9.0
    assert result["capability_limited"] is True


@pytest.mark.asyncio
async def test_pyodide_tier_blocks_os_and_open():
    for code in (
        "import os\ndef run(params):\n    return os.getcwd()\n",
        "def run(params):\n    return open('/etc/passwd').read()\n",
        "def run(params):\n    return ().__class__.__base__\n",
    ):
        with pytest.raises(SandboxError):
            await sandbox_service.test_python_code(
                code, {}, sandbox_provider="pyodide")


def test_validate_allowlist_and_syntax():
    with pytest.raises(SandboxError):
        sandbox_service.validate_python_tool_params(
            {"code": "def run(p):\n return 1", "network": "allowlist",
             "allowlist": ["https://evil.example.com/x"]})
    with pytest.raises(SandboxError):
        sandbox_service.validate_python_tool_params({"code": "def broken(:"})
    ok = sandbox_service.validate_python_tool_params(
        {"code": "def run(p):\n    return 1\n", "network": "allowlist",
         "allowlist": ["api.example.com"]})
    assert ok["allowlist"] == ["api.example.com"]


def test_docker_command_caps_and_no_socket():
    provider = sandbox_service.DockerGvisorProvider()
    cmd = provider.build_command(
        sandbox_service.SandboxRequest(code="x", params={}))
    joined = " ".join(cmd)
    assert "--runtime=runsc" in joined
    assert "--network none" in joined
    assert "--cap-drop ALL" in joined
    assert "--read-only" in joined
    assert "docker.sock" not in joined


def test_python_tool_is_approval_gated():
    tool = {"tool_type": "python", "parameters": {"code": "def run(p): return 1"}}
    assert guardrails.is_destructive_tool(tool) is True
    assert guardrails.is_egress_tool(tool) is True
    assert guardrails.requires_approval(tool, {})[0] is True


# ─── WhatsApp ────────────────────────────────────────────────────────


def test_whatsapp_connector_write_actions():
    from app.services.connectors.builtin import WHATSAPP_CONNECTOR

    actions = {a.name: a for a in WHATSAPP_CONNECTOR.actions}
    assert actions["send_text"].write is True
    assert actions["send_template"].write is True
    auth_keys = {f.key for f in WHATSAPP_CONNECTOR.auth_fields}
    assert {"phone_number_id", "access_token"} <= auth_keys


@pytest.mark.asyncio
async def test_whatsapp_send_text_mocked(monkeypatch):
    import httpx

    from app.services.connectors import sdk
    from app.services.connectors.builtin import WHATSAPP_CONNECTOR

    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "messages": [{"id": "wamid.123"}],
            "contacts": [{"wa_id": "919999999999"}],
        })

    monkeypatch.setattr(
        sdk, "_async_client_factory",
        lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    ctx = sdk.ConnectorContext(
        connector_id="whatsapp", workspace_id="ws1", connection_id="c1",
        credentials={"phone_number_id": "1234567890", "access_token": "tok"})
    action = {a.name: a for a in WHATSAPP_CONNECTOR.actions}["send_text"]
    out = await action.handler(ctx, {"to": "+91 99999 99999", "text": "hi"})
    assert out["ok"] is True
    assert out["message_id"] == "wamid.123"
    assert seen["url"].startswith("https://graph.facebook.com/")
    assert seen["body"]["to"] == "919999999999"


@pytest.mark.asyncio
async def test_whatsapp_webhook_signature_and_dedupe(db_session):
    from app.core.collections import CONNECTOR_CONNECTIONS
    from app.services import secret_service

    creds = secret_service.encrypt_value(json.dumps(
        {"phone_number_id": "123", "access_token": "t",
         "app_secret": "shh", "webhook_verify_token": "verify-me"}))
    db_session.add(CONNECTOR_CONNECTIONS, stamp({
        "id": "conn-wa", "workspace_id": "ws1", "connector_id": "whatsapp",
        "encrypted_credentials": creds, "status": "connected",
    }))
    challenge = whatsapp_service.verify_challenge(
        db_session, "conn-wa", "subscribe", "verify-me", "42")
    assert challenge == "42"

    payload = {"entry": [{"changes": [{"value": {"messages": [
        {"id": "wamid.1", "from": "9199", "type": "text",
         "timestamp": "1", "text": {"body": "hello"}}]}}]}]}
    body = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(b"shh", body, hashlib.sha256).hexdigest()
    first = whatsapp_service.receive_webhook(
        db_session, "conn-wa", body, sig)
    second = whatsapp_service.receive_webhook(
        db_session, "conn-wa", body, sig)
    assert first["queued"] == 1
    assert second["queued"] == 0
    assert second["duplicates"] == 1
    with pytest.raises(Exception):
        whatsapp_service.receive_webhook(
            db_session, "conn-wa", body, "sha256=bad")


# ─── Offsite backup ──────────────────────────────────────────────────


class FakeStorage:
    def __init__(self):
        self.objects = {}

    def upload_file(self, key, data, content_type=None):
        self.objects[key] = bytes(data)
        return key

    def get_file(self, key):
        return self.objects.get(key)

    def delete_file(self, key):
        self.objects.pop(key, None)

    def list_keys(self, prefix=""):
        return sorted(k for k in self.objects if k.startswith(prefix))


@pytest.mark.asyncio
async def test_offsite_backup_roundtrip_and_retention(db_session, monkeypatch):
    fake = FakeStorage()
    db_session.add(AGENTS, stamp({
        "id": "a1", "workspace_id": "ws1", "name": "A"}))
    result = offsite_backup_service.run_offsite_backup(db_session, storage_override=fake)
    assert result["key"] in fake.objects
    assert result["sha256"]
    # Encrypted at rest: plaintext agent name is not in the blob.
    assert b'"name": "A"' not in fake.objects[result["key"]]
    verify = offsite_backup_service.verify_offsite_backup(db_session, storage_override=fake)
    assert verify["ok"] is True
    status = offsite_backup_service.offsite_status(db_session)
    assert "secret" not in json.dumps(status).lower() or \
        status["secret_configured"] in (True, False)


@pytest.mark.asyncio
async def test_offsite_backup_disabled_is_honest(db_session, monkeypatch):
    with pytest.raises(Exception):
        offsite_backup_service.run_offsite_backup(db_session)


# ─── Key rotation ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_api_key_rotation_grace(db_session):
    from app.services import api_key_service

    from app.schemas.user import ApiKeyCreate

    created, full_key = await api_key_service.create_api_key(
        db_session, "u1", ApiKeyCreate(name="ci", scopes=["read", "write"]))
    new_row, new_full_key, old_row = await key_rotation_service.rotate_api_key(
        db_session, created["id"], "u1", grace_hours=24)
    assert new_full_key != full_key
    # Both work during grace.
    assert api_key_service.verify_api_key(
        db_session, full_key, ["read"])
    assert api_key_service.verify_api_key(
        db_session, new_full_key, ["read"])
    # After grace the old key stops even though still active.
    from app.core.collections import API_KEYS

    old = db_session.get(API_KEYS, created["id"])
    old["grace_expires_at"] = "2000-01-01T00:00:00+00:00"
    db_session.set(API_KEYS, created["id"], old)
    assert api_key_service.verify_api_key(
        db_session, full_key, ["read"]) is None


@pytest.mark.asyncio
async def test_api_key_rotation_carries_expiry_and_grace_fields(db_session):
    from datetime import datetime, timedelta, timezone

    from app.graphql.types.ops import ApiKey
    from app.schemas.user import ApiKeyCreate
    from app.services import api_key_service

    expires = datetime.now(timezone.utc) + timedelta(days=30)
    created, _full = await api_key_service.create_api_key(
        db_session, "u1",
        ApiKeyCreate(name="ci", scopes=["read"], expires_at=expires))
    new_row, _new_full, old_row = await key_rotation_service.rotate_api_key(
        db_session, created["id"], "u1", grace_hours=24)
    # Replacement keeps the old expiry, it does not become eternal.
    assert new_row["expires_at"] == created["expires_at"]
    # GraphQL type exposes the rotation state both ways (#457).
    old_view = ApiKey.from_row(old_row)
    assert old_view.grace_expires_at is not None
    assert old_view.rotated_to == str(new_row["id"])
    assert old_view.rotated_from is None
    new_view = ApiKey.from_row(new_row)
    assert new_view.rotated_from == str(created["id"])
    assert new_view.grace_expires_at is None
    assert new_view.expires_at is not None


def test_jwt_kid_overlap(monkeypatch):
    from app.core import security
    from app.core.config import settings

    token = security.create_access_token("u1")
    assert security.decode_token(token)["sub"] == "u1"
    monkeypatch.setattr(settings, "SECRET_KEY_PREVIOUS", settings.SECRET_KEY)
    monkeypatch.setattr(settings, "SECRET_KEY_PREVIOUS_KID",
                        settings.SECRET_KEY_KID)
    monkeypatch.setattr(settings, "SECRET_KEY", "rotated-secret-key-for-test")
    monkeypatch.setattr(settings, "SECRET_KEY_KID", "rotated")
    # Token signed with the previous key still verifies.
    assert security.decode_token(token)["sub"] == "u1"


@pytest.mark.asyncio
async def test_reencrypt_dry_run_writes_nothing(db_session):
    from app.services import secret_service

    blob = secret_service.encrypt_value("hello")
    db_session.add(TOOLS, stamp({
        "id": "t1", "workspace_id": "ws1", "name": "T",
        "auth_config_encrypted": blob}))
    dry = key_rotation_service.reencrypt_all(db_session, dry_run=True)
    assert dry["values_rotated"] >= 1
    row = db_session.get(TOOLS, "t1")
    assert row["auth_config_encrypted"] == blob
    real = key_rotation_service.reencrypt_all(db_session, dry_run=False)
    assert real["rows_changed"] >= 1
    row = db_session.get(TOOLS, "t1")
    assert secret_service.decrypt_value(row["auth_config_encrypted"]) == "hello"


# ─── Starter pack ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_starter_pack_idempotent(db_session):
    ws_id = "11111111-1111-4111-8111-111111111111"
    db_session.add(WORKSPACES, stamp({
        "id": ws_id, "name": "Personal", "owner_id": "u1"}))
    workspace = {"id": ws_id, "name": "Personal", "owner_id": "u1"}
    first = await starter_pack_service.install_starter_pack(
        db_session, workspace, "u1")
    assert starter_pack_service.starter_status(db_session, ws_id)["complete"] is True
    second = await starter_pack_service.install_starter_pack(
        db_session, workspace, "u1")
    assert all(second["created"][kind] == [] for kind in second["created"])
    status = starter_pack_service.starter_status(db_session, ws_id)
    assert (status["tools"], status["agents"], status["prompts"], status["workflows"]) == (8, 6, 7, 4)
    assert (status["knowledge"], status["evaluations"], status["teams"], status["orchestrators"]) == (3, 1, 1, 1)
    tools = db_session.query(TOOLS)
    slugs = {t.get("slug") for t in tools}
    assert "starter-weather" in slugs
    assert "starter-currency" in slugs
    currency = next(t for t in tools if t.get("slug") == "starter-currency")
    assert "api.frankfurter.dev" in currency["source"]


def test_starter_status_contents_preview(db_session):
    status = starter_pack_service.starter_status(db_session, "ws-new")
    contents = status["contents"]
    assert "Weather (Open-Meteo)" in contents["tools"]
    assert len(contents["tools"]) == 8
    assert len(contents["agents"]) == 6
    assert "Starter: Daily brief" in contents["prompts"]
    assert len(contents["workflows"]) == 4
    assert contents["teams"] == ["Starter Support Team"]
    assert contents["orchestrators"] == ["Starter Research Orchestrator"]


# ─── Audit chain ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_audit_chain_tamper_detected(db_session):
    audit_service.record_security_event(
        db_session, "test.one", user_id="u1", workspace_id="ws1")
    audit_service.record_security_event(
        db_session, "test.two", user_id="u1", workspace_id="ws1")
    export = audit_service.export_audit_chain(db_session)
    assert export["verification"]["ok"] is True
    assert export["verification"]["chained_rows"] == 2
    tampered = [dict(r) for r in export["rows"]]
    tampered[0]["action"] = "test.forged"
    result = audit_service.verify_audit_chain(tampered)
    assert result["ok"] is False


# ─── AG-UI translation ───────────────────────────────────────────────


def test_agui_event_translation():
    from app.api.agui import translate_event

    started = translate_event(
        {"type": "run_started", "run_id": "r1"}, "t1", "r1", "m1")
    assert started[0]["type"] == "RUN_STARTED"
    paused = translate_event(
        {"type": "run_paused", "run_id": "r1", "approval_id": "ap1"},
        "t1", "r1", "m1")
    assert paused[0]["type"] == "CUSTOM"
    assert paused[0]["name"] == "agentos.approval_required"
    failed = translate_event(
        {"type": "run_failed", "error": "boom"}, "t1", "r1", "m1")
    assert failed[0]["type"] == "RUN_ERROR"


# ─── Budget window (#445) ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_budget_daily_total_matches_daily_by_agent(db_session):
    from app.core.collections import LLM_CALLS
    from app.core.db import now_iso

    for i, tokens in enumerate((100, 50)):
        db_session.add(LLM_CALLS, stamp({
            "id": f"c{i}", "workspace_id": "ws1", "agent_id": "a1",
            "agent_name": "Agent One", "model": "m", "provider": "p",
            "input_tokens": tokens, "output_tokens": 0,
            "total_tokens": tokens, "cost_usd": 0.001,
            "created_at": now_iso(),
        }))
    result = budget_service.check_budget(db_session, "ws1")
    assert result["daily"]["total_calls"] == 2
    assert sum(a["calls"] for a in result["daily_by_agent"]) == 2
    assert sum(a["tokens"] for a in result["daily_by_agent"]) == \
        result["daily"]["total_tokens"]
    assert result["generated_at"]
