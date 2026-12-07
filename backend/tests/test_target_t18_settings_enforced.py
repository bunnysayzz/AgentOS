"""T18 (G15, G32): the default provider setting is enforced, and every
deployment setting has a test proving it is read somewhere.

G15: ``default_provider`` was stored but never read outside the Admin
UI and the setup status. The provider chain now reads it in exactly
one place, ``mcp_service._resolve_provider_chain``, as the fallback
when an agent names no provider and no workspace override exists:
agent provider > workspace override > default provider > mode default.

G32: one test per setting key below asserts the setting is read
somewhere, so a future dead setting fails CI instead of going
unnoticed. The doc says 25 keys; the code has 27 (``SETTING_KEYS`` in
``app/core/deployment.py``), and all 27 are covered here. Each test
exercises the code path that reads its key, not a grep.
"""

from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient

from app.core import deployment
from app.core.db import FirestoreDB
from app.core.enums import LLMProvider
from app.schemas.artifact import ArtifactCreate
from app.schemas.mcp import ChatCompletionRequest, ChatMessage, ProviderConfigCreate
from app.services import (
    agent_runtime,
    artifact_service,
    budget_service,
    mcp_service,
    provider_service,
    session_service,
    telemetry_service,
    two_factor,
)
from app.services import (
    sso as sso_service,
)
from app.services.artifact_service import ArtifactError
from app.services.auth_service import AuthError, validate_local_password

OPENAI_URL = "https://api.openai.com/v1"
GROQ_URL = "https://api.groq.com/openai/v1"


def _set_settings(db_session, **overrides):
    """Save admin settings the way the Admin UI does (merged, coerced)."""
    deployment.reset_config_file_cache()
    return deployment.save_stored_settings(db_session, dict(overrides))


def _set_raw(db_session, **overrides):
    """Write the stored settings doc directly (for non-key fields)."""
    doc = deployment.get_stored_settings(db_session)
    doc.update(overrides)
    db_session.set(
        deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID, doc
    )
    return doc


def _req(model="gpt-4o"):
    return ChatCompletionRequest(
        model=model,
        messages=[ChatMessage(role="user", content="Say hello in one short sentence.")],
    )


async def _seed_openai_and_groq(db_session):
    await provider_service.upsert_provider_config(
        db_session,
        ProviderConfigCreate(
            provider=LLMProvider.OPENAI, api_key="<redacted>", base_url=OPENAI_URL,
            default_model="gpt-4o-mini",
        ),
    )
    await provider_service.upsert_provider_config(
        db_session,
        ProviderConfigCreate(
            provider=LLMProvider.GROQ, api_key="<redacted>", base_url=GROQ_URL,
            default_model="openai/gpt-oss-120b",
        ),
    )


def _fake_openai_compatible(seen):
    async def fake_call(
        api_key, messages, model, temperature, max_tokens,
        base_url="https://api.openai.com/v1", **kwargs
    ):
        seen.append((base_url, model, kwargs.get("provider")))
        return {
            "choices": [{"message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3},
        }

    return fake_call


# ─── G15: default_provider ──────────────────────────────────────────


async def test_default_provider_changes_model_used(db_session: FirestoreDB, monkeypatch):
    """No agent provider, no workspace override: the default provider runs
    the call, on its own default model."""
    await _seed_openai_and_groq(db_session)
    _set_settings(db_session, default_provider="groq")
    seen = []
    monkeypatch.setattr(mcp_service, "_call_openai_compatible", _fake_openai_compatible(seen))

    resp = await mcp_service.route_chat_completion(db_session, _req("gpt-4o"))

    assert resp.provider == LLMProvider.GROQ
    assert resp.model == "openai/gpt-oss-120b"
    assert seen[0] == (GROQ_URL, "openai/gpt-oss-120b", "groq")


async def test_default_provider_ignored_when_agent_names_provider(
    db_session: FirestoreDB, monkeypatch
):
    """An agent-named provider still beats the default provider."""
    await _seed_openai_and_groq(db_session)
    _set_settings(db_session, default_provider="groq")
    seen = []
    monkeypatch.setattr(mcp_service, "_call_openai_compatible", _fake_openai_compatible(seen))

    resp = await mcp_service.route_chat_completion(
        db_session, _req("gpt-4o"), preferred_provider=LLMProvider.OPENAI
    )

    assert resp.provider == LLMProvider.OPENAI
    assert resp.model == "gpt-4o"
    assert seen[0] == (OPENAI_URL, "gpt-4o", "openai")


async def test_workspace_override_beats_default_provider(
    db_session: FirestoreDB, monkeypatch
):
    """A workspace override for the provider the model points at beats
    the instance default provider. Only the workspace override key for
    openai exists here (no instance openai config), so the override is
    load-bearing, not decorative."""
    await provider_service.upsert_provider_config(
        db_session,
        ProviderConfigCreate(
            provider=LLMProvider.GROQ, api_key="<redacted>", base_url=GROQ_URL,
            default_model="openai/gpt-oss-120b",
        ),
    )
    await provider_service.upsert_workspace_provider_config(
        db_session,
        "ws-override-1",
        ProviderConfigCreate(
            provider=LLMProvider.OPENAI, api_key="<redacted>", base_url=OPENAI_URL,
            default_model="gpt-4o",
        ),
    )
    _set_settings(db_session, default_provider="groq")
    seen = []
    monkeypatch.setattr(mcp_service, "_call_openai_compatible", _fake_openai_compatible(seen))

    resp = await mcp_service.route_chat_completion(
        db_session, _req("gpt-4o"), workspace_id="ws-override-1"
    )

    assert resp.provider == LLMProvider.OPENAI
    assert resp.model == "gpt-4o"
    assert seen[0] == (OPENAI_URL, "gpt-4o", "openai")


async def test_agent_run_without_provider_uses_default_provider(
    db_session: FirestoreDB, monkeypatch
):
    """The run-level proof: an agent naming no provider runs on the
    default provider, through the runtime's model call."""
    await _seed_openai_and_groq(db_session)
    _set_settings(db_session, default_provider="groq")
    seen = []
    monkeypatch.setattr(mcp_service, "_call_openai_compatible", _fake_openai_compatible(seen))

    agent = {"id": "agent-1", "model_name": "gpt-4o", "workspace_id": None}
    assert agent_runtime._preferred_provider(agent) is None
    assert agent_runtime._preferred_provider({"model_provider": "openai"}) == LLMProvider.OPENAI

    result = await agent_runtime._call_model(
        db_session, agent, [ChatMessage(role="user", content="hi")],
        tool_schemas=None, execution_id=None,
    )

    assert result["provider"] == "groq"
    assert result["model"] == "openai/gpt-oss-120b"
    assert seen[0] == (GROQ_URL, "openai/gpt-oss-120b", "groq")


async def test_default_provider_mode_default_is_demo_agentrouter(db_session):
    """With no saved value, the mode default is the default provider:
    demo mode resolves to agentrouter, shared mode to openai."""
    _set_raw(db_session, mode="demo")
    assert deployment.resolve_default_provider(db_session) == "agentrouter"
    _set_raw(db_session, mode="shared")
    assert deployment.resolve_default_provider(db_session) == "openai"


async def test_unknown_default_provider_slug_is_ignored(
    db_session: FirestoreDB, monkeypatch
):
    """A stored value naming no known provider never breaks routing:
    the chain falls back to the model-implied provider."""
    await _seed_openai_and_groq(db_session)
    _set_settings(db_session, default_provider="not-a-provider")
    seen = []
    monkeypatch.setattr(mcp_service, "_call_openai_compatible", _fake_openai_compatible(seen))

    resp = await mcp_service.route_chat_completion(db_session, _req("gpt-4o"))

    assert resp.provider == LLMProvider.OPENAI
    assert resp.model == "gpt-4o"


async def test_default_provider_never_hijacks_a_named_model(
    db_session: FirestoreDB, monkeypatch
):
    """The default provider is the provider for the default model. A
    call naming a specific model keeps that model's provider, even
    when the default provider is configured: a llama model must never
    be posted to openai just because openai is the default."""
    await _seed_openai_and_groq(db_session)
    _set_settings(db_session, default_provider="openai")
    seen = []
    monkeypatch.setattr(mcp_service, "_call_openai_compatible", _fake_openai_compatible(seen))

    resp = await mcp_service.route_chat_completion(
        db_session, _req("llama-3.3-70b-versatile")
    )

    assert resp.provider == LLMProvider.GROQ
    assert OPENAI_URL not in [url for url, _, _ in seen]


# ─── G32: one read test per setting key ─────────────────────────────
# The doc says 25 keys; the code has 27. Every key in SETTING_KEYS is
# covered: the completeness test at the bottom pins the list.


def test_setting_guest_enabled_is_read(db_session):
    assert deployment.is_guest_enabled(db_session) is True
    _set_settings(db_session, guest_enabled=False)
    assert deployment.is_guest_enabled(db_session) is False
    _set_settings(db_session, guest_enabled=True)
    assert deployment.is_guest_enabled(db_session) is True


async def test_setting_demo_enabled_is_read(client: AsyncClient, db_session):
    # The demo chat endpoint refuses guests outright when demo is off.
    _set_settings(db_session, demo_enabled=False)
    assert deployment.is_demo_enabled(db_session) is False
    resp = await client.post(
        "/api/v1/demo/chat",
        json={
            "agent_id": "00000000-0000-0000-0000-000000000000",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert resp.status_code == 403, resp.text
    assert "Demo mode is disabled" in resp.text
    _set_settings(db_session, demo_enabled=True)
    assert deployment.is_demo_enabled(db_session) is True


def test_setting_registration_open_is_read(db_session):
    assert deployment.is_registration_open(db_session) is True
    _set_settings(db_session, registration_open=False)
    assert deployment.is_registration_open(db_session) is False


def test_setting_gallery_public_is_read(db_session):
    assert deployment.is_gallery_public(db_session) is True
    _set_settings(db_session, gallery_public=False)
    assert deployment.is_gallery_public(db_session) is False


def test_setting_default_provider_is_read(db_session):
    # Behavioural proof lives in the G15 route tests above; this pins
    # the resolver itself, env > file > saved > mode default.
    assert deployment.resolve_default_provider(db_session) == "openai"
    _set_settings(db_session, default_provider="groq")
    assert deployment.resolve_default_provider(db_session) == "groq"


def test_setting_default_model_is_read(db_session):
    assert deployment.resolve_default_model(db_session) == "gpt-4o"
    _set_settings(db_session, default_model="gpt-4o-mini")
    assert deployment.resolve_default_model(db_session) == "gpt-4o-mini"


async def test_setting_demo_budget_monthly_usd_is_read(
    client: AsyncClient, auth_headers: dict, db_session
):
    _set_settings(db_session, demo_budget_monthly_usd=40.0)
    resp = await client.post("/api/v1/demo/seed", headers=auth_headers)
    assert resp.status_code == 201, resp.text
    budget = budget_service.get_budget_settings(db_session, resp.json()["id"])
    assert budget["monthly_limit_usd"] == 40.0


async def test_setting_demo_budget_daily_usd_is_read(
    client: AsyncClient, auth_headers: dict, db_session
):
    _set_settings(db_session, demo_budget_daily_usd=7.0)
    resp = await client.post("/api/v1/demo/seed", headers=auth_headers)
    assert resp.status_code == 201, resp.text
    budget = budget_service.get_budget_settings(db_session, resp.json()["id"])
    assert budget["daily_limit_usd"] == 7.0


async def test_setting_guest_chat_per_minute_is_read(client: AsyncClient, db_session):
    from app.api import demo as demo_api

    _set_settings(db_session, guest_chat_per_minute=1)
    demo_api._chat_hits.clear()
    body = {
        "agent_id": "00000000-0000-0000-0000-000000000000",
        "messages": [{"role": "user", "content": "hi"}],
    }
    first = await client.post("/api/v1/demo/chat", json=body)
    assert first.status_code == 503, first.text  # cap spent, demo not seeded
    second = await client.post("/api/v1/demo/chat", json=body)
    assert second.status_code == 429, second.text
    assert "1 messages a minute" in second.text


async def test_setting_guest_chat_per_hour_is_read(client: AsyncClient, db_session):
    from app.api import demo as demo_api

    _set_settings(db_session, guest_chat_per_hour=1)
    demo_api._chat_hits.clear()
    body = {
        "agent_id": "00000000-0000-0000-0000-000000000000",
        "messages": [{"role": "user", "content": "hi"}],
    }
    first = await client.post("/api/v1/demo/chat", json=body)
    assert first.status_code == 503, first.text  # cap spent, demo not seeded
    second = await client.post("/api/v1/demo/chat", json=body)
    assert second.status_code == 429, second.text
    assert "1 messages an hour" in second.text


def test_setting_password_min_length_is_read(db_session):
    _set_settings(db_session, password_min_length=12)
    with pytest.raises(AuthError):
        validate_local_password(db_session, "eleven-char")
    validate_local_password(db_session, "twelve-chars")
    _set_settings(db_session, password_min_length=8)
    validate_local_password(db_session, "eight888")


def test_setting_session_timeout_hours_is_read(db_session):
    assert session_service.session_timeout_hours(db_session) == 24.0
    _set_settings(db_session, session_timeout_hours=48)
    assert session_service.session_timeout_hours(db_session) == 48.0


def test_setting_max_sessions_per_user_is_read(db_session):
    _set_settings(db_session, max_sessions_per_user=2)
    assert session_service.max_sessions_per_user(db_session) == 2
    session_service.issue_session(db_session, "user-1")
    session_service.issue_session(db_session, "user-1")
    with pytest.raises(session_service.SessionCapError):
        session_service.issue_session(db_session, "user-1")
    _set_settings(db_session, max_sessions_per_user=5)
    session_service.issue_session(db_session, "user-1")


def test_setting_allow_user_provider_keys_is_read(db_session):
    user = {"id": "user-1", "is_superuser": False}
    _set_settings(db_session, allow_user_provider_keys=False)
    assert deployment.user_may_write_provider_keys(db_session, user) is False
    _set_settings(db_session, allow_user_provider_keys=True)
    assert deployment.user_may_write_provider_keys(db_session, user) is True


async def test_setting_artifact_max_size_mb_is_read(db_session, test_workspace):
    _set_settings(db_session, artifact_max_size_mb=1)
    with pytest.raises(ArtifactError):
        await artifact_service.create_artifact(
            db_session, test_workspace["id"],
            ArtifactCreate(name="big.bin", content_type="application/octet-stream"),
            data=b"x" * (2 * 1024 * 1024),
        )
    small = await artifact_service.create_artifact(
        db_session, test_workspace["id"],
        ArtifactCreate(name="small.bin", content_type="application/octet-stream"),
        data=b"x" * 100,
    )
    assert small["size_bytes"] == 100


def test_setting_telemetry_retention_days_is_read(db_session):
    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    _set_settings(db_session, telemetry_retention_days=30, audit_retention_days=90)
    db_session.add("telemetry_events", {"created_at": "2026-10-26T00:00:00+00:00", "note": "old"})
    db_session.add("telemetry_events", {"created_at": "2026-12-01T00:00:00+00:00", "note": "new"})
    counts = telemetry_service.prune_retention(db_session, now=now)
    assert counts["telemetry_events"] == 1
    rows = db_session.query("telemetry_events")
    assert [r["note"] for r in rows] == ["new"]


def test_setting_audit_retention_days_is_read(db_session):
    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    _set_settings(db_session, telemetry_retention_days=90, audit_retention_days=30)
    db_session.add("audit_logs", {"created_at": "2026-10-26T00:00:00+00:00", "note": "old"})
    db_session.add("audit_logs", {"created_at": "2026-12-01T00:00:00+00:00", "note": "new"})
    counts = telemetry_service.prune_retention(db_session, now=now)
    assert counts["audit_logs"] == 1
    rows = db_session.query("audit_logs")
    assert [r["note"] for r in rows] == ["new"]


async def test_setting_instance_name_is_read(client: AsyncClient, db_session):
    _set_settings(db_session, instance_name="My Instance")
    resp = await client.get("/api/v1/admin/setup/status")
    assert resp.status_code == 200, resp.text
    assert resp.json()["instance_name"] == "My Instance"


async def test_setting_instance_tagline_is_read(client: AsyncClient, db_session):
    _set_settings(db_session, instance_tagline="Ship it")
    resp = await client.get("/api/v1/admin/setup/status")
    assert resp.status_code == 200, resp.text
    assert resp.json()["instance_tagline"] == "Ship it"


def test_setting_demo_reset_enabled_is_read(db_session):
    _set_settings(db_session, demo_enabled=True, demo_reset_enabled=True)
    assert deployment.is_demo_reset_enabled(db_session) is True
    _set_settings(db_session, demo_enabled=True, demo_reset_enabled=False)
    assert deployment.is_demo_reset_enabled(db_session) is False


def test_setting_sso_enabled_is_read(db_session):
    assert sso_service.get_sso_config(db_session)["enabled"] is False
    _set_settings(db_session, sso_enabled=True)
    assert sso_service.get_sso_config(db_session)["enabled"] is True


def test_setting_sso_issuer_url_is_read(db_session):
    _set_settings(db_session, sso_issuer_url="https://idp.example.com")
    assert (
        sso_service.get_sso_config(db_session)["issuer_url"]
        == "https://idp.example.com"
    )


def test_setting_sso_client_id_is_read(db_session):
    _set_settings(db_session, sso_client_id="client-123")
    assert sso_service.get_sso_config(db_session)["client_id"] == "client-123"


def test_setting_sso_scopes_is_read(db_session):
    _set_settings(db_session, sso_scopes="openid email custom")
    assert (
        sso_service.get_sso_config(db_session)["scopes"] == "openid email custom"
    )


def test_setting_sso_display_name_is_read(db_session):
    _set_settings(db_session, sso_display_name="Company Login")
    assert (
        sso_service.get_sso_config(db_session)["display_name"] == "Company Login"
    )


def test_setting_require_2fa_is_read(db_session):
    user = {"id": "user-1"}
    assert two_factor.login_2fa_decision(db_session, user) is None
    _set_settings(db_session, require_2fa=True)
    decision = two_factor.login_2fa_decision(db_session, user)
    assert decision == {"required": True, "setup_required": True}
    _set_settings(db_session, require_2fa=False)
    assert two_factor.login_2fa_decision(db_session, user) is None


def test_setting_otel_enabled_is_read(db_session):
    """T21: the OTel toggle is read by otel_export.is_enabled, which
    gates every run-trace export. Default off; a saved True turns the
    read on. (The span-export behaviour itself is covered in
    test_target_t21_otel.py.)"""
    from app.services import otel_export

    assert otel_export.is_enabled(db_session) is False
    _set_settings(db_session, otel_enabled=True)
    assert otel_export.is_enabled(db_session) is True
    _set_settings(db_session, otel_enabled=False)
    assert otel_export.is_enabled(db_session) is False


def test_every_setting_key_has_a_read_test():
    """The inventory: 27 keys, not the 25 the target doc claims. If a
    key is added to SETTING_KEYS, this fails until it gets a test."""
    assert list(deployment.SETTING_KEYS) == [
        "guest_enabled",
        "demo_enabled",
        "registration_open",
        "gallery_public",
        "default_provider",
        "default_model",
        "demo_budget_monthly_usd",
        "demo_budget_daily_usd",
        "guest_chat_per_minute",
        "guest_chat_per_hour",
        "password_min_length",
        "session_timeout_hours",
        "max_sessions_per_user",
        "allow_user_provider_keys",
        "artifact_max_size_mb",
        "telemetry_retention_days",
        "audit_retention_days",
        "instance_name",
        "instance_tagline",
        "demo_reset_enabled",
        "sso_enabled",
        "sso_issuer_url",
        "sso_client_id",
        "sso_scopes",
        "sso_display_name",
        "require_2fa",
        "otel_enabled",
    ]
