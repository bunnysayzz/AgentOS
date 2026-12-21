"""Settings enforcement tests: the 9 Admin Settings keys from PR #75 were
stored-but-dead (never in SETTING_KEYS, so GET/PATCH dropped them and
_coerce raised KeyError). These tests pin the fix: all 19 keys round-trip,
each enforcement point actually enforces, and the pruner/demo-reset gates
behave.
"""

from datetime import datetime, timedelta, timezone

import pytest

from app.core import deployment
from app.core import scheduler as sched
from app.core.collections import ADMIN_AUDIT, AUDIT, EVENTS
from app.schemas.artifact import ArtifactCreate
from app.services import artifact_service, telemetry_service
from app.services.artifact_service import ArtifactError

ALL_19 = {
    "guest_enabled": True,
    "demo_enabled": True,
    "registration_open": False,
    "gallery_public": True,
    "default_provider": "openai",
    "default_model": "gpt-4o",
    "demo_budget_monthly_usd": 25.0,
    "demo_budget_daily_usd": 5.0,
    "guest_chat_per_minute": 5,
    "guest_chat_per_hour": 20,
    "password_min_length": 8,
    "session_timeout_hours": 24,
    "allow_user_provider_keys": False,
    "artifact_max_size_mb": 10,
    "telemetry_retention_days": 90,
    "audit_retention_days": 90,
    "instance_name": "AgentOS Studio",
    "instance_tagline": "test tagline",
    "demo_reset_enabled": True,
}


def _set_settings(db_session, **overrides):
    doc = {"registration_open": True}
    doc.update(overrides)
    db_session.set(deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID, doc)


async def _make_admin(client, monkeypatch):
    """Run first-run setup and return superuser auth headers."""
    monkeypatch.setenv("AGENTOS_SETUP_TOKEN", "setup-test-token")
    setup = await client.post(
        "/api/v1/admin/setup",
        json={"admin_email": "admin@example.com", "setup_token": "setup-test-token"},
    )
    assert setup.status_code == 201, setup.text
    me = await client.get(
        "/api/v1/auth/me", headers={"Authorization": "Bearer firebase.admin@example.com"}
    )
    assert me.json()["is_superuser"] is True
    return {"Authorization": "Bearer firebase.admin@example.com"}


def test_all_19_keys_round_trip(db_session):
    deployment.reset_config_file_cache()
    stored = deployment.save_stored_settings(db_session, dict(ALL_19))
    values = deployment.effective_values(db_session)
    for key, expected in ALL_19.items():
        assert values[key] == expected, key
        assert stored[key] == expected, key
    # _coerce no longer raises KeyError for the new keys, and the YAML
    # file path keeps them too (load_config_file filters to SETTING_KEYS).
    assert deployment._coerce("password_min_length", "12") == 12
    assert deployment._coerce("instance_name", "My Instance") == "My Instance"
    assert deployment._coerce("demo_reset_enabled", "false") is False


async def test_settings_api_returns_all_19_keys(client, monkeypatch, db_session):
    admin_headers = await _make_admin(client, monkeypatch)
    saved = await client.patch(
        "/api/v1/admin/settings", json=dict(ALL_19), headers=admin_headers
    )
    assert saved.status_code == 200, saved.text
    got = await client.get("/api/v1/admin/settings", headers=admin_headers)
    assert got.status_code == 200, got.text
    settings = got.json()["settings"]
    assert set(ALL_19) <= set(settings), sorted(set(ALL_19) - set(settings))
    for key, expected in ALL_19.items():
        assert settings[key]["value"] == expected, key
        assert settings[key]["source"] == "saved", key


async def test_public_flags_expose_new_keys(client):
    resp = await client.get("/api/v1/admin/setup/status")
    assert resp.status_code == 200, resp.text
    flags = resp.json()
    assert flags["password_min_length"] == 8
    assert flags["session_timeout_hours"] == 24
    assert flags["instance_name"] == "AgentOS Studio"
    assert flags["instance_tagline"] == ""


async def test_provider_write_gate(client, monkeypatch, db_session, auth_headers):
    admin_headers = await _make_admin(client, monkeypatch)
    payload = {"provider": "openai", "api_key": "sk-test-key", "default_model": "gpt-4o-mini"}

    # Default posture (allow off): ordinary users get 403 on write.
    _set_settings(db_session, allow_user_provider_keys=False)
    denied = await client.put("/api/v1/mcp/providers/openai", json=payload, headers=auth_headers)
    assert denied.status_code == 403, denied.text
    denied_del = await client.delete("/api/v1/mcp/providers/openai", headers=auth_headers)
    assert denied_del.status_code == 403, denied_del.text

    # Superusers always pass, even with the setting off.
    ok = await client.put("/api/v1/mcp/providers/openai", json=payload, headers=admin_headers)
    assert ok.status_code == 200, ok.text

    # With the setting on, ordinary users can write again.
    _set_settings(db_session, allow_user_provider_keys=True)
    ok = await client.put("/api/v1/mcp/providers/openai", json=payload, headers=auth_headers)
    assert ok.status_code == 200, ok.text
    gone = await client.delete("/api/v1/mcp/providers/openai", headers=auth_headers)
    assert gone.status_code == 204, gone.text


async def test_artifact_size_rejection(client, auth_headers, test_workspace, db_session):
    _set_settings(db_session, artifact_max_size_mb=1)

    # Service level: raw data over the cap is rejected, small data passes.
    with pytest.raises(ArtifactError) as exc:
        await artifact_service.create_artifact(
            db_session, test_workspace["id"],
            ArtifactCreate(name="big.bin", content_type="application/octet-stream"),
            data=b"x" * (2 * 1024 * 1024),
        )
    assert exc.value.status_code == 400
    small = await artifact_service.create_artifact(
        db_session, test_workspace["id"],
        ArtifactCreate(name="small.bin", content_type="application/octet-stream"),
        data=b"x" * 100,
    )
    assert small["size_bytes"] == 100

    # API level: the register-only path carries metadata, so an oversized
    # metadata payload is rejected with a 400, a normal one with a 201.
    huge = await client.post(
        f"/api/v1/workspaces/{test_workspace['id']}/artifacts",
        json={"name": "huge", "content_type": "text/plain", "metadata": {"blob": "y" * (2 * 1024 * 1024)}},
        headers=auth_headers,
    )
    assert huge.status_code == 400, huge.text
    fine = await client.post(
        f"/api/v1/workspaces/{test_workspace['id']}/artifacts",
        json={"name": "fine", "content_type": "text/plain", "metadata": {"note": "ok"}},
        headers=auth_headers,
    )
    assert fine.status_code == 201, fine.text


def test_pruner_cutoff(db_session):
    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    old = "2026-01-01T00:00:00+00:00"
    new = "2026-12-01T00:00:00+00:00"
    for coll in (EVENTS, AUDIT, ADMIN_AUDIT):
        db_session.add(coll, {"created_at": old, "note": "old"})
        db_session.add(coll, {"created_at": new, "note": "new"})
    counts = telemetry_service.prune_retention(db_session, telemetry_days=90, audit_days=90, now=now)
    assert counts == {"telemetry_events": 1, "audit_logs": 1, "admin_audit": 1, "scheduler_claims": 0, "run_queue": 0}
    for coll in (EVENTS, AUDIT, ADMIN_AUDIT):
        rows = db_session.query(coll)
        assert len(rows) == 1, coll
        assert rows[0]["note"] == "new", coll


def test_pruner_runs_at_most_once_a_day(db_session):
    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    first = sched.maybe_prune_retention(db_session, now=now)
    assert first.get("skipped") is not True
    second = sched.maybe_prune_retention(db_session, now=now)
    assert second == {"skipped": True}
    next_day = sched.maybe_prune_retention(db_session, now=now + timedelta(days=1))
    assert next_day.get("skipped") is not True


def test_demo_reset_gate(db_session):
    _set_settings(db_session, demo_enabled=True, demo_reset_enabled=True)
    assert deployment.is_demo_reset_enabled(db_session) is True
    _set_settings(db_session, demo_enabled=True, demo_reset_enabled=False)
    assert deployment.is_demo_reset_enabled(db_session) is False
    _set_settings(db_session, demo_enabled=False, demo_reset_enabled=True)
    assert deployment.is_demo_reset_enabled(db_session) is False


def test_new_key_defaults_by_mode(db_session):
    for mode in ("shared", "local", "demo", "server"):
        _set_settings(db_session, mode=mode)
        values = deployment.effective_values(db_session)
        assert values["password_min_length"] == 8, mode
        assert values["session_timeout_hours"] == 24, mode
        assert values["allow_user_provider_keys"] is False, mode
        assert values["artifact_max_size_mb"] == 10, mode
        assert values["telemetry_retention_days"] == 90, mode
        assert values["audit_retention_days"] == 90, mode
        assert values["instance_name"] == "AgentOS Studio", mode
        assert values["instance_tagline"] == "", mode
        assert values["demo_reset_enabled"] is True, mode
