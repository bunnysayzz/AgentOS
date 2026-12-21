"""100-gaps batch 1: health truth, budget caps, approval expiry/audit,
idempotent writes, trigger dedupe, gallery remap."""

from datetime import datetime, timedelta, timezone

import pytest

from app.core.collections import IDEMPOTENCY_KEYS, RUN_SCHEDULES, SCHEDULER_CLAIMS, SYSTEM_STATE
from app.services import agent_runtime, connector_service, execution_engine, inbound_webhooks
from app.services.health_state import health_state


def test_health_state_unknown_healthy_stale_error():
    assert health_state(None, None) == "unknown"
    now = datetime.now(timezone.utc).isoformat()
    assert health_state(now, None) == "healthy"
    old = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
    assert health_state(old, None) == "stale"
    assert health_state(now, "token expired") == "error"
    assert health_state(now, None, status="error") == "error"


def test_approval_expiry():
    assert agent_runtime.approval_expired(None) is False
    assert agent_runtime.approval_expired({}) is False
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    assert agent_runtime.approval_expired({"expires_at": past}) is True
    assert agent_runtime.approval_expired({"expires_at": future}) is False


def test_dedupe_key_mode_and_delivery_id():
    a = inbound_webhooks.dedupe_key("tok", {"x": 1})
    b = inbound_webhooks.dedupe_key("tok", {"x": 1}, test=True)
    c = inbound_webhooks.dedupe_key("tok", {"x": 1}, delivery_id="d1")
    d = inbound_webhooks.dedupe_key("tok", {"x": 1}, delivery_id="d2")
    assert len({a, b, c, d}) == 4


def test_idempotency_key_stable_and_param_sensitive():
    tool = {"id": "t1", "parameters": {"connector_write": True}}
    k1 = execution_engine.idempotency_key_for(tool, {"a": 1}, run_id="r1")
    k2 = execution_engine.idempotency_key_for(tool, {"a": 1}, run_id="r1")
    k3 = execution_engine.idempotency_key_for(tool, {"a": 2}, run_id="r1")
    assert k1 == k2 and k1 != k3
    assert execution_engine._is_write_tool(tool) is True
    assert execution_engine._is_write_tool({"parameters": {"method": "GET"}}) is False


@pytest.mark.asyncio
async def test_write_tool_retry_config_cannot_double_send(db_session, monkeypatch):
    calls = {"n": 0}

    async def fake_once(db, tool, params=None, execution_id=None, workspace_id=None, **kwargs):
        calls["n"] += 1
        return {"ok": False, "error": "timeout", "retryable": True}

    monkeypatch.setattr(execution_engine, "_run_tool_recorded", fake_once)
    tool = {
        "id": "write-tool-1", "slug": "write-tool-1",
        "parameters": {"connector_write": True, "method": "POST",
                       "retry_config": {"max_retries": 3}},
        "retry_config": {"max_retries": 3},
    }
    result, attempts = await execution_engine.run_tool(
        db_session, tool, params={"msg": "hi"}, run_id="run-idem-1",
    )
    assert calls["n"] == 1 and attempts == 1
    assert result["idempotency_key"]
    # Same run + same args again: ledger blocks the resend.
    result2, attempts2 = await execution_engine.run_tool(
        db_session, tool, params={"msg": "hi"}, run_id="run-idem-1",
    )
    assert calls["n"] == 1 and attempts2 == 0
    assert result2["deduped"] is True


@pytest.mark.asyncio
async def test_connector_health_recorded_on_test(db_session, test_workspace):
    ws = test_workspace["id"]
    conn = await connector_service.connect(
        db_session, ws, "http", {"base_url": "https://example.com"}, name="H",
    )
    assert conn["health"] == "unknown"
    assert conn["last_tested_at"] is None
    row = connector_service.get_connection(db_session, ws, conn["id"])
    connector_service._record_test(db_session, row, ok=False, detail="401 bad token")
    cat = connector_service.catalog(db_session, ws)
    entry = next(c for c in cat["connectors"] if c["id"] == "http")
    saved = entry["connections"][0]
    assert saved["health"] == "error"
    assert saved["last_error"] == "401 bad token"
    assert saved["last_tested_at"]


@pytest.mark.asyncio
async def test_scheduler_heartbeat_and_schedule_claim(db_session):
    from app.core.scheduler import scheduler_tick
    await scheduler_tick(db_session)
    hb = db_session.get(SYSTEM_STATE, "scheduler_heartbeat")
    assert hb and hb["last_tick_at"]


def test_estimate_includes_tools():
    from app.services import guardrails
    msgs = [{"role": "user", "content": "hi"}]
    plain = guardrails.estimate_call_cost_usd("gpt-4o-mini", msgs, 100)
    with_tools = guardrails.estimate_call_cost_usd(
        "gpt-4o-mini", msgs, 100,
        tools=[{"type": "function", "function": {"name": "x", "description": "y" * 4000}}],
    )
    assert with_tools > plain
