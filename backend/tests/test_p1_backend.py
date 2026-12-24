"""Lag audit P1 backend items (issue #72): guest stats, budget emails,
A/B routing, memory summarisation, workspace provider overrides,
demo seed content, demo DAG, session-only BYOK."""

import pytest
from httpx import AsyncClient

from app.services import mcp_service


@pytest.fixture(autouse=True)
def _reset_demo_chat_buckets():
    from app.api import demo as demo_module

    demo_module._chat_hits.clear()
    yield
    demo_module._chat_hits.clear()


async def _fake_llm(api_key, messages, model, temperature, max_tokens, base_url=None, **kwargs):
    return {
        "choices": [{"message": {"role": "assistant", "content": "Mock LLM response"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


async def _demo_workspace(client: AsyncClient) -> dict:
    resp = await client.get("/api/v1/demo/workspace")
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.fixture
async def agentrouter_provider(client: AsyncClient, auth_headers: dict) -> dict:
    """Configure the AgentRouter provider through the API (the demo provider)."""
    response = await client.put(
        "/api/v1/mcp/providers/agentrouter",
        json={
            "provider": "agentrouter",
            "api_key": "<redacted>",
            "default_model": "deepseek/deepseek-v4-flash",
        },
        headers=auth_headers,
    )
    assert response.status_code == 200
    return response.json()


async def _create_prompt(client, headers, ws_id, name="Tone prompt"):
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/prompts",
        json={"name": name, "initial_content": "You are a helpful assistant."},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_ab_test(client, headers, ws_id, prompt_id, traffic_split=100):
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/ab-tests",
        json={
            "name": "Tone test",
            "prompt_id": prompt_id,
            "traffic_split": traffic_split,
            "variants": [
                {"name": "Control", "content": "You are warm and helpful."},
                {"name": "Variant B", "content": "You are terse and direct."},
            ],
        },
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


# ─── #5 guest dashboard stats ──────────────────────────────


async def test_guest_dashboard_stats_show_real_demo_usage(
    client, auth_headers, agentrouter_provider, monkeypatch
):
    """Guest stats count the demo workspace's own calls and providers."""
    demo = await _demo_workspace(client)
    agent = next(a for a in demo["published_agents"] if a["model_provider"] == "agentrouter")
    monkeypatch.setattr(mcp_service, "_call_openai_compatible", _fake_llm)

    chat = await client.post(
        "/api/v1/demo/chat",
        json={"agent_id": agent["id"], "messages": [{"role": "user", "content": "Hello"}]},
    )
    assert chat.status_code == 200, chat.text

    resp = await client.get("/api/v1/dashboard/stats")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["is_guest"] is True
    assert data["call_count"] == 1
    assert data["total_tokens"] == 15
    assert data["total_cost_usd"] >= 0
    assert data["configured_providers"] == 1


# ─── #8 budget alert emails ────────────────────────────────


async def test_budget_update_drops_alert_emails(client, auth_headers, test_workspace):
    ws_id = test_workspace["id"]
    resp = await client.patch(
        f"/api/v1/workspaces/{ws_id}/budget",
        json={"monthly_limit_usd": 10, "alert_emails": ["ops@example.com"]},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    assert "alert_emails" not in resp.json()

    got = await client.get(f"/api/v1/workspaces/{ws_id}/budget", headers=auth_headers)
    assert got.status_code == 200, got.text
    assert "alert_emails" not in got.json()["budget"]


# ─── #9 A/B routing ────────────────────────────────────────


class TestABRouting:
    async def test_running_test_routes_and_records(
        self, client, auth_headers, test_workspace, openai_provider, monkeypatch
    ):
        ws_id = test_workspace["id"]
        prompt = await _create_prompt(client, auth_headers, ws_id)
        test = await _create_ab_test(client, auth_headers, ws_id, prompt["id"], traffic_split=100)
        start = await client.post(
            f"/api/v1/workspaces/{ws_id}/ab-tests/{test['id']}/start", headers=auth_headers
        )
        assert start.status_code == 200, start.text

        seen: dict = {}

        async def _capture(api_key, messages, model, temperature, max_tokens, base_url=None, **kwargs):
            seen["messages"] = messages
            return await _fake_llm(api_key, messages, model, temperature, max_tokens)

        monkeypatch.setattr(mcp_service, "_call_openai_compatible", _capture)

        resp = await client.post(
            f"/api/v1/mcp/chat/completions?workspace_id={ws_id}",
            json={
                "model": "gpt-4o-mini",
                "messages": [
                    {"role": "system", "content": "You are a helpful assistant."},
                    {"role": "user", "content": "Hi there"},
                ],
                "prompt_id": prompt["id"],
            },
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        variants = await client.get(
            f"/api/v1/workspaces/{ws_id}/ab-tests/{test['id']}/variants", headers=auth_headers
        )
        control = next(v for v in variants.json() if v["is_control"])
        assert data["ab_variant_id"] == control["id"]
        # The provider saw the variant content as the system prompt.
        assert seen["messages"][0]["content"] == "You are warm and helpful."

        results = await client.get(
            f"/api/v1/workspaces/{ws_id}/ab-tests/{test['id']}/results", headers=auth_headers
        )
        assert results.status_code == 200, results.text
        control_stats = results.json()["variants"][control["id"]]
        assert control_stats["total_runs"] == 1
        assert control_stats["avg_tokens"] == 15

    async def test_split_zero_picks_variant_b(
        self, client, auth_headers, test_workspace, openai_provider, monkeypatch
    ):
        ws_id = test_workspace["id"]
        prompt = await _create_prompt(client, auth_headers, ws_id)
        test = await _create_ab_test(client, auth_headers, ws_id, prompt["id"], traffic_split=0)
        await client.post(
            f"/api/v1/workspaces/{ws_id}/ab-tests/{test['id']}/start", headers=auth_headers
        )
        monkeypatch.setattr(mcp_service, "_call_openai_compatible", _fake_llm)
        resp = await client.post(
            f"/api/v1/mcp/chat/completions?workspace_id={ws_id}",
            json={
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "Hi"}],
                "prompt_id": prompt["id"],
            },
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        variants = await client.get(
            f"/api/v1/workspaces/{ws_id}/ab-tests/{test['id']}/variants", headers=auth_headers
        )
        variant_b = next(v for v in variants.json() if not v["is_control"])
        assert resp.json()["ab_variant_id"] == variant_b["id"]

    async def test_draft_test_routes_nothing(
        self, client, auth_headers, test_workspace, openai_provider, monkeypatch
    ):
        ws_id = test_workspace["id"]
        prompt = await _create_prompt(client, auth_headers, ws_id)
        await _create_ab_test(client, auth_headers, ws_id, prompt["id"], traffic_split=100)
        monkeypatch.setattr(mcp_service, "_call_openai_compatible", _fake_llm)
        resp = await client.post(
            f"/api/v1/mcp/chat/completions?workspace_id={ws_id}",
            json={
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "Hi"}],
                "prompt_id": prompt["id"],
            },
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["ab_variant_id"] is None


# ─── #11 memory consolidation ──────────────────────────────


class TestMemoryConsolidation:
    async def _seed_session(self, client, headers, ws_id, session_id, n=12):
        for i in range(n):
            resp = await client.post(
                f"/api/v1/workspaces/{ws_id}/memory",
                json={"role": "user", "content": f"entry-{i} about refunds", "session_id": session_id},
                headers=headers,
            )
            assert resp.status_code == 201, resp.text

    async def test_consolidate_summarises_then_prunes(
        self, client, auth_headers, test_workspace, openai_provider, monkeypatch
    ):
        ws_id = test_workspace["id"]

        async def _summariser(api_key, messages, model, temperature, max_tokens, base_url=None, **kwargs):
            assert "Summarise these memory entries" in messages[-1]["content"]
            return {
                "choices": [{"message": {"role": "assistant", "content": "Summary: refunds take 5 business days."}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
            }

        monkeypatch.setattr(mcp_service, "_call_openai_compatible", _summariser)
        await self._seed_session(client, auth_headers, ws_id, "consol-sum")

        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/memory/consolidate",
            params={"session_id": "consol-sum", "max_entries": 10},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["consolidated"] == 2
        assert data["summarized"] is True
        assert data["summary_entry_id"]

        listing = await client.get(
            f"/api/v1/workspaces/{ws_id}/memory/sessions/consol-sum", headers=auth_headers
        )
        entries = listing.json()
        assert len(entries) == 11  # 10 kept + 1 summary
        summaries = [e for e in entries if e["memory_type"] == "summary"]
        assert len(summaries) == 1
        assert "5 business days" in summaries[0]["content"]
        assert not any(e["content"] == "entry-0 about refunds" for e in entries)

    async def test_consolidate_without_provider_prunes_and_says_so(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        await self._seed_session(client, auth_headers, ws_id, "consol-noprov")
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/memory/consolidate",
            params={"session_id": "consol-noprov", "max_entries": 10},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["consolidated"] == 2
        assert resp.json()["summarized"] is False
        assert resp.json()["summary_entry_id"] is None


# ─── #13 workspace provider overrides ──────────────────────


class TestWorkspaceProviderOverrides:
    async def test_override_key_wins_for_its_workspace(
        self, client, auth_headers, test_workspace, openai_provider, monkeypatch
    ):
        ws_id = test_workspace["id"]
        seen: dict = {}

        async def _capture(api_key, messages, model, temperature, max_tokens, base_url=None, **kwargs):
            seen["api_key"] = api_key
            return await _fake_llm(api_key, messages, model, temperature, max_tokens)

        monkeypatch.setattr(mcp_service, "_call_openai_compatible", _capture)

        put = await client.put(
            f"/api/v1/workspaces/{ws_id}/providers/openai",
            json={"provider": "openai", "api_key": "sk-ws-override-key", "default_model": "gpt-4o-mini"},
            headers=auth_headers,
        )
        assert put.status_code == 200, put.text
        assert "api_key" not in put.text and "sk-ws-override-key" not in put.text

        listing = await client.get(f"/api/v1/workspaces/{ws_id}/providers", headers=auth_headers)
        assert listing.status_code == 200, listing.text
        assert [o["provider"] for o in listing.json()] == ["openai"]

        resp = await client.post(
            f"/api/v1/mcp/chat/completions?workspace_id={ws_id}",
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Hi"}]},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert seen["api_key"] == "sk-ws-override-key"

        delete = await client.delete(
            f"/api/v1/workspaces/{ws_id}/providers/openai", headers=auth_headers
        )
        assert delete.status_code == 204, delete.text
        listing = await client.get(f"/api/v1/workspaces/{ws_id}/providers", headers=auth_headers)
        assert listing.json() == []

    async def test_override_only_provider_routes(
        self, client, auth_headers, test_workspace, monkeypatch
    ):
        """A workspace whose only key is an override still routes to it."""
        ws_id = test_workspace["id"]
        seen: dict = {}

        async def _capture(api_key, messages, model, temperature, max_tokens, base_url=None, **kwargs):
            seen["api_key"] = api_key
            seen["model"] = model
            return await _fake_llm(api_key, messages, model, temperature, max_tokens)

        monkeypatch.setattr(mcp_service, "_call_openai_compatible", _capture)
        put = await client.put(
            f"/api/v1/workspaces/{ws_id}/providers/groq",
            json={"provider": "groq", "api_key": "gsk_ws_only", "default_model": "openai/gpt-oss-120b"},
            headers=auth_headers,
        )
        assert put.status_code == 200, put.text

        resp = await client.post(
            f"/api/v1/mcp/chat/completions?workspace_id={ws_id}",
            json={"model": "openai/gpt-oss-120b", "messages": [{"role": "user", "content": "Hi"}]},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["provider"] == "groq"
        assert seen["api_key"] == "gsk_ws_only"


# ─── #10 demo DAG + #21 public seed content ────────────────


async def test_demo_seed_content_and_dag(client, db_session):
    demo = await _demo_workspace(client)
    assert len(demo["published_agents"]) == 3

    tools = await client.get("/api/v1/tools/public")
    assert tools.status_code == 200, tools.text
    assert len(tools.json()) >= 5

    prompts = await client.get("/api/v1/prompts/public")
    assert prompts.status_code == 200, prompts.text
    assert len(prompts.json()) >= 5

    gallery = await client.get("/api/v1/gallery")
    assert gallery.status_code == 200, gallery.text
    assert len(gallery.json()) >= 3

    workflows = db_session.query("workflows", "workspace_id", demo["id"])
    triage = next(w for w in workflows if w.get("name") == "Support Triage")
    nodes = triage["dag_definition"]["nodes"]
    # Real ticket flow: tool nodes, a condition, approval, then Slack.
    types = [n.get("type") for n in nodes]
    assert types.count("tool") == 3
    assert "condition" in types and "approval" in types
    assert nodes[-1]["id"] == "slack_notify"


# ─── #23 session-only BYOK ─────────────────────────────────


async def test_demo_chat_byok_uses_guest_key_for_one_request(
    client, auth_headers, monkeypatch
):
    demo = await _demo_workspace(client)
    agent = next(a for a in demo["published_agents"] if a["model_provider"] == "agentrouter")
    seen: dict = {}

    async def _capture(api_key, messages, model, temperature, max_tokens, base_url=None, **kwargs):
        seen["api_key"] = api_key
        return await _fake_llm(api_key, messages, model, temperature, max_tokens)

    monkeypatch.setattr(mcp_service, "_call_openai_compatible", _capture)

    resp = await client.post(
        "/api/v1/demo/chat",
        json={"agent_id": agent["id"], "messages": [{"role": "user", "content": "Hello"}]},
        headers={"X-Demo-Api-Key": "sk-guest-byok-key"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["choices"][0]["message"]["content"] == "Mock LLM response"
    assert seen["api_key"] == "sk-guest-byok-key"

    # The guest key was never stored as a provider config.
    configs = await client.get("/api/v1/mcp/providers", headers=auth_headers)
    assert configs.status_code == 200, configs.text
    assert configs.json() == []
