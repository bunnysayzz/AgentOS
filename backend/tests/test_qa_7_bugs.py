"""Dec 20 broad-test round: the 7 queued bugs, one test each side.

1 is frontend (DemoChat/ChatInterface scroll containment, covered in
the component tests). 6 is README text. The rest land here.
"""

import pytest

from app.core.collections import LOG_EVENTS, PROVIDER_CONFIGS
from app.services import (
    dashboard_service,
    log_service,
    mcp_service,
    provider_service,
    read_cache,
    run_store,
)
from app.services.workspace_service import create_workspace
from app.schemas.workspace import WorkspaceCreate


@pytest.fixture(autouse=True)
def _clean():
    read_cache.clear_read_cache()
    log_service.reset_state()
    yield
    read_cache.clear_read_cache()
    log_service.reset_state()


# ─── 2: GraphQL apiKeys guest partial data ────────────────────────


async def test_graphql_api_keys_guest_partial_data(client):
    resp = await client.post("/graphql", json={
        "query": "{ dashboardStats { workspaceCount } apiKeys { totalCount } }"
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["data"] is not None
    assert body["data"]["dashboardStats"] is not None
    assert body["data"]["apiKeys"] is None
    assert body.get("errors")
    assert body["errors"][0]["extensions"]["code"] == "UNAUTHENTICATED"


# ─── 3 + 5: demo chat stamps provider health, returns run_id ─────


async def test_demo_chat_success_stamps_health_and_run_id(
    client, auth_headers, monkeypatch
):
    demo = (await client.get("/api/v1/demo/workspace")).json()
    agent = demo["published_agents"][0]
    provider = agent["model_provider"]
    resp = await client.put(
        f"/api/v1/mcp/providers/{provider}",
        json={
            "provider": provider,
            "api_key": "test-key-for-demo-health",
            "default_model": agent["model_name"],
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text

    async def _fake(api_key, messages, model, temperature, max_tokens, base_url=None, **kwargs):
        return {
            "choices": [{
                "message": {"role": "assistant", "content": "Mock LLM response"},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }

    monkeypatch.setattr(mcp_service, "_call_openai_compatible", _fake)

    # Before any chat the provider is unverified: key decrypts, never tested.
    before = (await client.get("/health/features")).json()
    entry = [e for e in before["providers"]["configured"] if e["provider"] == provider]
    assert entry and entry[0]["status"] == "unverified", before

    chat = await client.post(
        "/api/v1/demo/chat",
        json={"agent_id": agent["id"], "messages": [{"role": "user", "content": "hi"}]},
    )
    assert chat.status_code == 200, chat.text
    body = chat.json()
    assert body["run_id"]
    assert body["id"] == f"chatcmpl-{body['run_id']}"
    assert body["usage"]["total_tokens"] > 0

    after = (await client.get("/health/features")).json()
    entry = [e for e in after["providers"]["configured"] if e["provider"] == provider]
    assert entry and entry[0]["status"] == "ok", after
    assert entry[0]["last_tested_at"]


def test_mark_provider_success_clears_error_and_throttles(db_session):
    db_session.set(PROVIDER_CONFIGS, "agentrouter", {
        "id": "cfg-1", "provider": "agentrouter",
        "encrypted_api_key": provider_service._encrypt_key("k"),
        "is_active": True, "last_tested_at": None,
        "last_error": "provider did not answer",
    })
    assert provider_service.mark_provider_success(db_session, "agentrouter") is True
    row = db_session.get(PROVIDER_CONFIGS, "agentrouter")
    assert row["last_error"] is None
    assert row["last_tested_at"]
    # Clean and fresh: no second write inside the hour.
    assert provider_service.mark_provider_success(db_session, "agentrouter") is False
    # Unknown provider: nothing stamped, no error.
    assert provider_service.mark_provider_success(db_session, "nope") is False


# ─── 4: logs export guest gate ────────────────────────────────────


async def test_logs_export_guest_401_signed_in_200(client, auth_headers):
    guest = await client.get("/api/v1/logs/export")
    assert guest.status_code == 401, guest.text
    # The sink routes give an unauthenticated caller the same 401.
    sinks = await client.get("/api/v1/logs/sinks")
    assert sinks.status_code == 401, sinks.text
    signed_in = await client.get("/api/v1/logs/export", headers=auth_headers)
    assert signed_in.status_code == 200, signed_in.text


# ─── 5: run log metadata ──────────────────────────────────────────


async def test_run_log_events_carry_provider_model_trace(db_session):
    agent = {
        "id": "agent-1", "name": "Support Hero", "workspace_id": "ws-1",
        "model_provider": "agentrouter",
        "model_name": "deepseek/deepseek-v4-flash", "version": 1,
    }
    run = await run_store.create_run(db_session, agent, "hi")
    run_store.finish_run(db_session, run, "completed", output="hello")
    events = db_session.query(LOG_EVENTS)
    by_type = {e["event_type"]: e for e in events}
    for event_type in ("agent.run.started", "agent.run.completed"):
        event = by_type[event_type]
        assert event["provider"] == "agentrouter", event
        assert event["model"] == "deepseek/deepseek-v4-flash", event
        assert event["trace_id"] == str(run["id"]), event
        assert event["run_id"] == str(run["id"]), event


# ─── 7: dashboard cache stale truth, sync after run ──────────────


async def test_dashboard_cache_hit_is_labelled_and_run_finish_syncs(db_session):
    user = {"id": "qa7-user"}
    ws = await create_workspace(
        db_session, WorkspaceCreate(name="QA7", slug=None, description=""), user
    )
    first = await dashboard_service.get_dashboard_stats(
        db_session, user=user, workspace_id=ws["id"]
    )
    assert first["stale"] is False
    assert first["workspace"]["agent_count"] == 0

    db_session.add("agents", {"workspace_id": ws["id"], "name": "A1"})
    cached = await dashboard_service.get_dashboard_stats(
        db_session, user=user, workspace_id=ws["id"]
    )
    # Inside the TTL: cached counts, labelled from_cache with the
    # original cached_at, not falsely stale.
    assert cached["workspace"]["agent_count"] == 0
    assert cached["stale"] is False
    assert cached["from_cache"] is True
    assert cached["cached_at"] == first["cached_at"]

    # A finished run invalidates: next load recomputes and syncs.
    run = await run_store.create_run(
        db_session,
        {"id": "agent-1", "name": "A", "workspace_id": ws["id"],
         "model_provider": "agentrouter", "model_name": "m", "version": 1},
        "hi",
    )
    run_store.finish_run(db_session, run, "completed", output="done")
    synced = await dashboard_service.get_dashboard_stats(
        db_session, user=user, workspace_id=ws["id"]
    )
    assert synced["stale"] is False
    assert synced["workspace"]["agent_count"] == 1
    assert synced["workspace"]["run_count"] == 1
