"""Guest role + demo workspace + guest chat + setup flow tests.

Covers the P0 guest contract end to end on the fake Firestore:
- GET /demo/workspace is public, auto-seeds, and idempotent.
- Guests read the demo workspace (agents list) but get 403 on any other
  workspace, 401 on mutations and on secrets.
- Guests get demo stats from /dashboard/stats.
- POST /demo/chat answers 503 with no demo provider key, 200 with a
  mocked provider, and 429 over the per-IP cap.
- Guest/demo/gallery/registration toggles gate the right surfaces.
- First-run setup: token-gated, nominate-then-promote on sign-in, and the
  Admin Settings API (source badges, locked keys, export).
"""

import os

import pytest
from httpx import AsyncClient

from app.core.config import settings
from app.services import mcp_service


@pytest.fixture(autouse=True)
def _reset_guest_chat_buckets():
    """Demo-chat rate limits are module-global; reset per test so tests
    never consume each other's 5/minute budget. The YAML config cache is
    too: a stale file must never leak into the guest tests."""
    from app.api import demo as demo_module
    from app.core import deployment

    demo_module._chat_hits.clear()
    deployment.reset_config_file_cache()
    yield
    demo_module._chat_hits.clear()
    deployment.reset_config_file_cache()


async def _demo_workspace(client: AsyncClient) -> dict:
    resp = await client.get("/api/v1/demo/workspace")
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _own_workspace_id(client: AsyncClient, auth_headers: dict) -> str:
    resp = await client.post("/api/v1/demo/seed", headers=auth_headers)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def test_demo_workspace_public_and_idempotent(client: AsyncClient):
    first = await _demo_workspace(client)
    assert first["counts"]["agents"] == 9
    assert len(first["published_agents"]) >= 2
    assert first["is_demo"] is True

    second = await _demo_workspace(client)
    assert second["id"] == first["id"]
    assert second["counts"]["agents"] == 9


async def test_guest_reads_demo_agents_but_not_other_workspaces(client: AsyncClient, auth_headers: dict):
    demo = await _demo_workspace(client)
    demo_id = demo["id"]

    agents = await client.get(f"/api/v1/workspaces/{demo_id}/agents")
    assert agents.status_code == 200, agents.text
    assert len(agents.json()) == 9

    own_id = await _own_workspace_id(client, auth_headers)
    other = await client.get(f"/api/v1/workspaces/{own_id}/agents")
    assert other.status_code == 403, other.text


async def test_guest_mutations_and_secrets_are_denied(client: AsyncClient):
    demo = await _demo_workspace(client)
    demo_id = demo["id"]

    create = await client.post(
        f"/api/v1/workspaces/{demo_id}/agents",
        json={"name": "Sneaky", "system_prompt": "x", "model_name": "gpt-4o-mini"},
    )
    assert create.status_code in (401, 403), create.text

    secrets = await client.get(f"/api/v1/workspaces/{demo_id}/secrets")
    assert secrets.status_code == 401, secrets.text


async def test_guest_dashboard_stats(client: AsyncClient):
    demo = await _demo_workspace(client)
    resp = await client.get("/api/v1/dashboard/stats")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["is_guest"] is True
    assert data["workspace_count"] == 1
    assert data["workspaces"][0]["id"] == demo["id"]
    assert data["workspace"]["agent_count"] == 9


async def test_guest_dashboard_usage_agrees_with_workspace_block(client: AsyncClient, db_session):
    """#373: guest headline usage and the workspace block are one source.

    A completed demo run (829 tokens) plus a failed and a parked run:
    global totals, workspace totals and recent runs must all report the
    same tokens and cost, and failed or parked runs must never read as
    completed.
    """
    from app.core.collections import LLM_CALLS, RUNS
    from app.core.db import now_iso
    from app.services import read_cache

    demo = await _demo_workspace(client)
    ws_id = demo["id"]
    stamp = now_iso()
    for run_id, status in (
        ("run-ok-373", "completed"),
        ("run-bad-373", "failed"),
        ("run-parked-373", "awaiting_approval"),
    ):
        db_session.set(RUNS, run_id, {
            "id": run_id, "workspace_id": ws_id, "agent_id": "a1",
            "agent_name": "Support Hero", "status": status,
            "created_at": stamp, "updated_at": stamp,
        })
    db_session.add(LLM_CALLS, {
        "workspace_id": ws_id, "agent_id": "a1", "trace_id": "run-ok-373",
        "provider": "agentrouter", "model_name": "m",
        "prompt_tokens": 700, "completion_tokens": 129,
        "total_tokens": 829, "cost_usd": 0.000412, "is_error": False,
        "created_at": stamp,
    })
    db_session.add(LLM_CALLS, {
        "workspace_id": ws_id, "agent_id": "a1", "trace_id": "run-bad-373",
        "provider": "agentrouter", "model_name": "m",
        "prompt_tokens": 10, "completion_tokens": 0,
        "total_tokens": 10, "cost_usd": 0.0, "is_error": True,
        "created_at": stamp,
    })
    read_cache.clear_read_cache()

    resp = await client.get("/api/v1/dashboard/stats?days=7")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    ws = data["workspace"]
    assert data["total_tokens"] == ws["total_tokens"] == 829
    assert data["total_cost_usd"] == ws["total_cost_usd"] == 0.000412
    assert data["call_count"] == ws["call_count"] == 1
    assert data["failed_call_count"] == ws["failed_call_count"] == 1
    assert ws["run_count"] >= 3
    by_id = {r["run_id"]: r for r in ws["recent_runs"]}
    assert by_id["run-ok-373"]["status"] == "completed"
    assert by_id["run-ok-373"]["total_tokens"] == 829
    assert by_id["run-ok-373"]["cost_usd"] == 0.000412
    assert by_id["run-bad-373"]["status"] == "failed"
    assert by_id["run-parked-373"]["status"] == "awaiting_approval"


async def test_guest_dashboard_stats_contain_no_user_workspace_ids(
    client: AsyncClient, auth_headers: dict
):
    # A signed-in user has their own workspace; the guest stats payload
    # must never mention it. Guests see the demo workspace only.
    own_id = await _own_workspace_id(client, auth_headers)
    demo = await _demo_workspace(client)
    resp = await client.get("/api/v1/dashboard/stats")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["is_guest"] is True
    assert data["workspace_count"] == 1
    ws_ids = [w["id"] for w in data["workspaces"]]
    assert ws_ids == [demo["id"]]
    assert own_id not in ws_ids
    assert data["first_ws"] == demo["id"]


async def test_signed_in_workspace_list_excludes_public_demo(
    client: AsyncClient, auth_headers: dict
):
    # The public demo workspace is never a membership, so a signed-in
    # user's own list must not contain it - the default-workspace heal
    # relies on this list containing only their own workspaces.
    demo = await _demo_workspace(client)
    own_id = await _own_workspace_id(client, auth_headers)
    resp = await client.get("/api/v1/workspaces/", headers=auth_headers)
    assert resp.status_code == 200, resp.text
    ws_ids = [w["id"] for w in resp.json()]
    assert own_id in ws_ids
    assert demo["id"] not in ws_ids


async def test_demo_summary_tool_count_matches_tools_page(client: AsyncClient):
    """Demo summary tools count agrees with the Tools page (workspace + public).

    Regression: the summary counted workspace-scoped tools only (3) while
    the Tools page lists workspace + public builtins (5 live, 6 seeded),
    so the dashboard card disagreed with the page it links to.
    """
    demo = await _demo_workspace(client)
    tools = await client.get(f"/api/v1/workspaces/{demo['id']}/tools")
    assert tools.status_code == 200, tools.text
    assert demo["counts"]["tools"] == len(tools.json())
    assert demo["counts"]["tools"] > 3  # public builtins are included


async def test_workspace_stats_endpoint_guest(client: AsyncClient):
    """GET /workspaces/{id}/stats serves real counts to guests (demo only).

    Regression: the workspace overview hardcoded "-" for agents/workflows/
    secrets and showed 0 members for guests, next to content that exists.
    """
    demo = await _demo_workspace(client)
    resp = await client.get(f"/api/v1/workspaces/{demo['id']}/stats")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["agent_count"] == 9
    assert data["workflow_count"] == 10
    # Public prompts merge into the workspace list like public
    # tools, so the count matches the prompts page, not just the
    # workspace-owned rows.
    prompts = await client.get(f"/api/v1/workspaces/{demo['id']}/prompts")
    assert prompts.status_code == 200, prompts.text
    assert data["prompt_count"] == len(prompts.json())
    assert data["prompt_count"] >= 3
    assert data["tool_count"] == demo["counts"]["tools"]
    assert data["member_count"] == 1
    assert data["secret_count"] == 0


async def test_workspace_stats_endpoint_forbidden_for_other_workspaces(
    client: AsyncClient, auth_headers: dict
):
    own_id = await _own_workspace_id(client, auth_headers)
    resp = await client.get(f"/api/v1/workspaces/{own_id}/stats")
    assert resp.status_code == 403, resp.text


async def test_demo_chat_no_provider_503(client: AsyncClient):
    demo = await _demo_workspace(client)
    agent_id = demo["published_agents"][0]["id"]
    resp = await client.post(
        "/api/v1/demo/chat",
        json={"agent_id": agent_id, "messages": [{"role": "user", "content": "Hello"}]},
    )
    assert resp.status_code == 503, resp.text
    assert "not configured" in resp.json()["detail"].lower()


async def _configure_provider_for_agent(client: AsyncClient, auth_headers: dict, agent: dict, monkeypatch) -> None:
    provider = agent["model_provider"]
    resp = await client.put(
        f"/api/v1/mcp/providers/{provider}",
        json={"provider": provider, "api_key": "<redacted>", "default_model": agent["model_name"]},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text

    async def _fake(api_key, messages, model, temperature, max_tokens, base_url=None, **kwargs):
        return {
            "choices": [{"message": {"role": "assistant", "content": "Mock LLM response"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }

    monkeypatch.setattr(mcp_service, "_call_openai_compatible", _fake)


async def test_demo_chat_with_mocked_provider_200(client: AsyncClient, auth_headers: dict, monkeypatch):
    demo = await _demo_workspace(client)
    agent = demo["published_agents"][0]
    await _configure_provider_for_agent(client, auth_headers, agent, monkeypatch)

    resp = await client.post(
        "/api/v1/demo/chat",
        json={"agent_id": agent["id"], "messages": [{"role": "user", "content": "Hello"}]},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["choices"][0]["message"]["content"] == "Mock LLM response"


async def test_demo_chat_all_published_agents_answer_on_demo_provider(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    """Every published demo agent answers with only the demo provider set.

    Regression: Support Hero and Brief Writer were seeded on openai with
    no OpenAI key on the deployment, so their demo chat 503d with "no
    demo provider key is set" while Research Analyst (agentrouter)
    answered. All demo agents now run on the AgentRouter model the
    deployment configures, so configuring that one provider is enough.
    """
    from app.api import demo as demo_api

    demo_api._chat_hits.clear()
    demo = await _demo_workspace(client)
    agents = demo["published_agents"]
    assert len(agents) == 9, agents
    await _configure_provider_for_agent(client, auth_headers, agents[0], monkeypatch)
    for agent in agents:
        # 9 published agents exceed the 5/minute guest cap by design;
        # reset the window so each agent itself is verified.
        demo_api._chat_hits.clear()
        assert agent["model_provider"] == "agentrouter", agent["name"]
        resp = await client.post(
            "/api/v1/demo/chat",
            json={"agent_id": agent["id"], "messages": [{"role": "user", "content": "Hello"}]},
        )
        assert resp.status_code == 200, (agent["name"], resp.text)
        assert resp.json()["choices"][0]["message"]["content"] == "Mock LLM response"


async def test_demo_chat_stream_sse_with_receipt(client: AsyncClient, auth_headers: dict, monkeypatch):
    """#466: stream=true answers SSE deltas plus a terminal receipt,
    not one JSON blob after a long Thinking..."""
    import json as _json

    demo = await _demo_workspace(client)
    agent = demo["published_agents"][0]
    await _configure_provider_for_agent(client, auth_headers, agent, monkeypatch)

    async def _fake_stream(api_key, messages, model, temperature, max_tokens, base_url=None, **kwargs):
        yield {"type": "delta", "content": "Mock LLM "}
        yield {"type": "delta", "content": "response"}
        yield {"type": "usage", "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        yield {"type": "finish", "finish_reason": "stop"}

    monkeypatch.setattr(mcp_service, "_stream_openai_compatible", _fake_stream)
    resp = await client.post(
        "/api/v1/demo/chat",
        json={"agent_id": agent["id"], "stream": True,
              "messages": [{"role": "user", "content": "Hello"}]},
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers["x-demo-chat-remaining-minute"] == "4"
    events = [
        _json.loads(line[5:])
        for line in resp.text.splitlines() if line.startswith("data:")
    ]
    types = [e["type"] for e in events]
    assert types[0] == "run_started", types
    assert "model_delta" in types, types
    assert "".join(e.get("content") or "" for e in events) == "Mock LLM response"
    terminal = events[-1]
    assert terminal["type"] == "run_completed"
    assert terminal["run_id"]
    assert terminal["usage"]["total_tokens"] == 15
    # Tool internals never reach a guest.
    assert all("args" not in e and "output" not in e or e["type"] == "run_completed" for e in events)


async def test_demo_chat_stream_failed_run_still_carries_receipt(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    """#466: a failed streamed run ends with run_failed carrying the
    run id and usage, so the chat can show a receipt instead of a
    bare error while the dashboard shows the spend."""
    import json as _json

    demo = await _demo_workspace(client)
    agent = demo["published_agents"][0]
    await _configure_provider_for_agent(client, auth_headers, agent, monkeypatch)

    async def _boom(api_key, messages, model, temperature, max_tokens, base_url=None, **kwargs):
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(mcp_service, "_call_openai_compatible", _boom)

    async def _boom_stream(api_key, messages, model, temperature, max_tokens, base_url=None, **kwargs):
        raise RuntimeError("provider exploded")
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(mcp_service, "_stream_openai_compatible", _boom_stream)
    resp = await client.post(
        "/api/v1/demo/chat",
        json={"agent_id": agent["id"], "stream": True,
              "messages": [{"role": "user", "content": "Hello"}]},
    )
    assert resp.status_code == 200, resp.text
    events = [
        _json.loads(line[5:])
        for line in resp.text.splitlines() if line.startswith("data:")
    ]
    terminal = events[-1]
    assert terminal["type"] == "run_failed", events
    assert terminal["run_id"]
    assert "usage" in terminal
    assert "did not" in terminal["error"]


async def test_demo_chat_stream_no_provider_still_503_json(client: AsyncClient):
    """#466: validation failures answer plain HTTP errors even when
    stream=true, never a broken half-stream."""
    demo = await _demo_workspace(client)
    agent_id = demo["published_agents"][0]["id"]
    resp = await client.post(
        "/api/v1/demo/chat",
        json={"agent_id": agent_id, "stream": True,
              "messages": [{"role": "user", "content": "Hello"}]},
    )
    assert resp.status_code == 503, resp.text
    assert "not configured" in resp.json()["detail"].lower()


async def test_demo_chat_rate_limit_429(client: AsyncClient, auth_headers: dict, monkeypatch):
    demo = await _demo_workspace(client)
    agent = demo["published_agents"][0]
    await _configure_provider_for_agent(client, auth_headers, agent, monkeypatch)

    body = {"agent_id": agent["id"], "messages": [{"role": "user", "content": "Hi"}]}
    statuses = []
    headers = None
    for _ in range(6):
        resp = await client.post("/api/v1/demo/chat", json=body)
        statuses.append(resp.status_code)
        if resp.status_code == 200 and headers is None:
            headers = resp.headers
    assert statuses[:5] == [200] * 5, statuses
    assert statuses[5] == 429, statuses
    # Remaining counts are surfaced so the UI can show them.
    assert headers is not None
    assert headers["x-demo-chat-remaining-minute"] == "4"
    assert headers["x-demo-chat-remaining-hour"] == "19"


async def test_guest_mode_off_blocks_guest_reads(client: AsyncClient, monkeypatch):
    demo = await _demo_workspace(client)
    monkeypatch.setattr(settings, "AGENTOS_GUEST_ENABLED", False)

    agents = await client.get(f"/api/v1/workspaces/{demo['id']}/agents")
    assert agents.status_code == 401, agents.text

    stats = await client.get("/api/v1/dashboard/stats")
    assert stats.status_code == 401, stats.text

    # The demo workspace itself is demo-mode content, gated by demo_enabled,
    # not guest_enabled - it stays public while demo mode is on.
    again = await client.get("/api/v1/demo/workspace")
    assert again.status_code == 200, again.text


async def test_demo_mode_off_blocks_demo_surfaces(client: AsyncClient, monkeypatch):
    demo = await _demo_workspace(client)
    monkeypatch.setattr(settings, "AGENTOS_DEMO_ENABLED", False)

    resp = await client.get("/api/v1/demo/workspace")
    assert resp.status_code == 403, resp.text

    chat = await client.post(
        "/api/v1/demo/chat",
        json={"agent_id": demo["published_agents"][0]["id"], "messages": [{"role": "user", "content": "Hi"}]},
    )
    assert chat.status_code == 403, chat.text


async def test_gallery_private_blocks_guests(client: AsyncClient, auth_headers: dict, monkeypatch):
    await _demo_workspace(client)
    monkeypatch.setattr(settings, "AGENTOS_GALLERY_PUBLIC", False)

    public = await client.get("/api/v1/gallery")
    assert public.status_code == 401, public.text

    authed = await client.get("/api/v1/gallery", headers=auth_headers)
    assert authed.status_code == 200, authed.text


async def test_registration_closed_blocks_new_users_only(client: AsyncClient, auth_headers: dict, monkeypatch):
    # The fixture user already exists; closing registration must not lock them out.
    monkeypatch.setattr(settings, "AGENTOS_REGISTRATION_OPEN", False)

    existing = await client.get("/api/v1/auth/me", headers=auth_headers)
    assert existing.status_code == 200, existing.text

    new_token = "Bearer firebase.newperson@example.com"
    resp = await client.get("/api/v1/auth/me", headers={"Authorization": new_token})
    # 403, not 401: valid token, operator decision. A 401 dropped the
    # frontend session to guest seconds after sign-in.
    assert resp.status_code == 403, resp.text
    assert "Registration is closed" in resp.json()["detail"]


async def test_setup_flow_token_gate_and_nominate_then_promote(client: AsyncClient, monkeypatch):
    monkeypatch.setenv("AGENTOS_SETUP_TOKEN", "setup-test-token")

    status = await client.get("/api/v1/admin/setup/status")
    assert status.status_code == 200
    assert status.json()["setup_available"] is True

    # No token, wrong token: locked.
    no_token = await client.post("/api/v1/admin/setup", json={"admin_email": "admin@example.com"})
    assert no_token.status_code == 403, no_token.text
    wrong = await client.post(
        "/api/v1/admin/setup",
        json={"admin_email": "admin@example.com", "setup_token": "nope"},
    )
    assert wrong.status_code == 403, wrong.text

    # Right token + mode choice: setup completes, admin nominated.
    done = await client.post(
        "/api/v1/admin/setup",
        json={
            "admin_email": "admin@example.com",
            "admin_name": "Admin",
            "mode": "server",
            "setup_token": "setup-test-token",
            "settings": {"registration_open": False, "guest_enabled": True},
        },
    )
    assert done.status_code == 201, done.text
    assert done.json()["claimed"] is False
    assert done.json()["mode"] == "server"

    # Setup is once-per-install now.
    again = await client.post(
        "/api/v1/admin/setup",
        json={"admin_email": "admin@example.com", "setup_token": "setup-test-token"},
    )
    assert again.status_code == 403, again.text

    # The nominated admin is promoted to superuser on first sign-in, even
    # though registration is closed (the admin is always exempt).
    me = await client.get(
        "/api/v1/auth/me", headers={"Authorization": "Bearer firebase.admin@example.com"}
    )
    assert me.status_code == 200, me.text
    assert me.json()["is_superuser"] is True

    # ...and a non-admin new user is still refused (registration closed).
    stranger = await client.get(
        "/api/v1/auth/me", headers={"Authorization": "Bearer firebase.stranger@example.com"}
    )
    assert stranger.status_code == 403, stranger.text


async def test_admin_settings_api(client: AsyncClient, monkeypatch):
    monkeypatch.setenv("AGENTOS_SETUP_TOKEN", "setup-test-token")
    setup = await client.post(
        "/api/v1/admin/setup",
        json={"admin_email": "admin@example.com", "setup_token": "setup-test-token"},
    )
    assert setup.status_code == 201, setup.text
    admin_headers = {"Authorization": "Bearer firebase.admin@example.com"}
    me = await client.get("/api/v1/auth/me", headers=admin_headers)
    assert me.json()["is_superuser"] is True

    got = await client.get("/api/v1/admin/settings", headers=admin_headers)
    assert got.status_code == 200, got.text
    data = got.json()
    assert data["settings"]["guest_enabled"]["value"] is True
    assert data["settings"]["guest_enabled"]["source"] in ("default", "saved")

    # Non-admins cannot read or write deployment settings.
    user_headers = {"Authorization": "Bearer firebase.regular@example.com"}
    await client.get("/api/v1/auth/me", headers=user_headers)
    denied = await client.get("/api/v1/admin/settings", headers=user_headers)
    assert denied.status_code == 403, denied.text

    # Save a toggle: it applies immediately (guest reads now 401).
    saved = await client.patch(
        "/api/v1/admin/settings", json={"guest_enabled": False}, headers=admin_headers
    )
    assert saved.status_code == 200, saved.text
    demo = await _demo_workspace(client)
    agents = await client.get(f"/api/v1/workspaces/{demo['id']}/agents")
    assert agents.status_code == 401, agents.text

    # Env-locked keys are refused with a 400 naming them.
    monkeypatch.setattr(settings, "AGENTOS_GUEST_ENABLED", True)
    locked = await client.patch(
        "/api/v1/admin/settings", json={"guest_enabled": True}, headers=admin_headers
    )
    assert locked.status_code == 400, locked.text
    assert "guest_enabled" in locked.json()["detail"]

    # Export is the effective config, secrets redacted by construction.
    exported = await client.get("/api/v1/admin/settings/export", headers=admin_headers)
    assert exported.status_code == 200, exported.text
    assert exported.json()["settings"]["guest_enabled"]["value"] is True
    assert "redacted" in exported.json()["secrets"]


async def test_mcp_chat_requires_auth_now(client: AsyncClient):
    """The open relay is closed: unauthenticated /mcp/chat/completions 401s."""
    resp = await client.post(
        "/api/v1/mcp/chat/completions",
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Hi"}]},
    )
    assert resp.status_code == 401, resp.text


def test_demo_terminal_event_carries_duration_and_post_message_quota():
    """#560: receipt duration + quota after this message, in the
    terminal SSE event, not only in pre-run response headers."""
    from app.api.demo import _demo_stream_event

    event = _demo_stream_event(
        {
            "type": "run_completed",
            "run_id": "run-1",
            "output": "pong",
            "usage": {"total_tokens": 10, "cost_usd": 0.0001, "duration_ms": 1500},
        },
        (0, 8),
    )
    assert event["duration_ms"] == 1500
    assert event["remaining_minute"] == 0
    assert event["remaining_hour"] == 8


def test_guest_tool_seed_count_is_21():
    """Guest tools page count, verified Jan 2 (#560): 10 public
    builtins + 8 starter pack tools + 3 demo workspace tools
    (search-knowledge-base, get-order-status, slack-notify) = 21.
    The expected 22 was a memory rounding error, no tool is missing.
    A seed change must update this count on purpose."""
    from app.services import demo_service, starter_pack_service

    assert len(demo_service.PUBLIC_TOOLS) == 10
    assert len(starter_pack_service._TOOLS) == 8
    assert len(demo_service.PUBLIC_TOOLS) + len(starter_pack_service._TOOLS) + 3 == 21


def test_try_samples_cover_starter_agents():
    """#560: Writing/Research Starter must not fall back to the
    support order question in guest chat."""
    from app.services import demo_service

    for name in ("Writing Starter", "Research Starter", "Support Starter",
                 "Data Starter", "Meeting Starter", "Daily Helper"):
        assert demo_service.DEMO_TRY_SAMPLES[name], name
    assert "ORD-1234" not in " ".join(demo_service.DEMO_TRY_SAMPLES["Writing Starter"])
    assert "ORD-1234" in " ".join(demo_service.DEMO_TRY_SAMPLES["Support Starter"])


async def test_starter_agent_try_samples_heal_on_backfill(db_session):
    """#560 follow-up: starter agents created after the guest-max
    backfill (fresh seed order) still get their try samples."""
    from app.core.collections import AGENTS
    from app.services import demo_service

    ws = await demo_service.seed_public_demo_workspace(db_session)
    db_session.set(AGENTS, "starter-writing", {
        "id": "starter-writing",
        "workspace_id": str(ws["id"]),
        "name": "Writing Starter",
        "description": "Drafts",
        "status": "active",
        "published": False,
        "model_provider": "agentrouter",
        "model_name": "deepseek/deepseek-v4-flash",
        "config": {"starter_pack": "starter-pack-v1"},
    })
    await demo_service._backfill_demo_presets(db_session, ws, force=True)
    row = db_session.get(AGENTS, "starter-writing")
    assert row["config"]["try_samples"] == demo_service.DEMO_TRY_SAMPLES["Writing Starter"]
    assert row["published"] is True
