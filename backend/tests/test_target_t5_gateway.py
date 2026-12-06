"""T5 interconnection tests: one gateway, every model call a traced run.

Each test proves the link, not the unit: a raw chat call through the
gateway creates a run row in run_store, writes exactly one llm_calls
ledger row, and shows up in Dashboard, Telemetry, and trace with the
SAME tokens and cost; and a call the budget reservation rejects
produces no model spend and appears in the trace and telemetry as
blocked.

The provider is scripted at the HTTP transport layer
(``_call_openai_compatible`` / ``_stream_openai_compatible``), never
at the gateway, so the gateway still records the ledger row, prices
it, writes the run row and the telemetry event: a fake gateway would
prove nothing about the link at all.
"""

import pytest

from app.models.mcp import LLMProvider
from app.schemas.mcp import ChatCompletionRequest, ChatMessage, ProviderConfigCreate
from app.services import mcp_service, provider_service, run_store, telemetry_service
from app.services.model_pricing import calculate_cost


def _transport_fake(content="answer", prompt=100, completion=50, called=None):
    """Fake provider HTTP call with fixed usage."""

    async def fake_call(api_key, messages, model, temperature, max_tokens, base_url="https://api.openai.com/v1", **kwargs):
        if called is not None:
            called.append(True)
        return {
            "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        }

    return fake_call


async def _set_budget(client, ws_id, auth_headers, **kwargs):
    resp = await client.patch(
        f"/api/v1/workspaces/{ws_id}/budget",
        json=kwargs,
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _setup_openai(db_session, monkeypatch, called=None):
    await provider_service.upsert_provider_config(
        db_session,
        ProviderConfigCreate(provider=LLMProvider.OPENAI, api_key="<redacted>"),
    )
    monkeypatch.setattr(mcp_service, "_call_openai_compatible", _transport_fake(called=called))


def _ledger_rows(db_session, ws_id):
    return db_session.query(mcp_service.LLM_CALLS, "workspace_id", str(ws_id))


def _run_rows(db_session, ws_id):
    return db_session.query(run_store.RUNS, "workspace_id", str(ws_id))


async def _assert_run_agrees_everywhere(client, auth_headers, db_session, ws_id, expected_tokens, expected_cost):
    """One ledger row, one run row, one model step, one telemetry
    event, and Dashboard plus Telemetry stats all carrying the same
    tokens and cost."""
    rows = _ledger_rows(db_session, ws_id)
    assert len(rows) == 1, rows
    assert rows[0]["total_tokens"] == expected_tokens
    assert rows[0]["cost_usd"] == pytest.approx(expected_cost)
    assert rows[0]["is_error"] is False

    runs = _run_rows(db_session, ws_id)
    assert len(runs) == 1, runs
    run = runs[0]
    assert run["status"] == "completed"
    assert run["total_tokens"] == expected_tokens
    assert run["cost_usd"] == pytest.approx(expected_cost)
    # The ledger row joins the run both ways.
    assert rows[0]["trace_id"] == str(run["id"])
    assert rows[0]["execution_id"] == str(run["id"])

    steps = await run_store.list_steps(db_session, str(run["id"]))
    assert len(steps) == 1, steps
    assert steps[0]["kind"] == "model"
    assert steps[0]["prompt_tokens"] + steps[0]["completion_tokens"] == expected_tokens
    assert steps[0]["cost_usd"] == pytest.approx(expected_cost)

    events, total = await telemetry_service.list_events(
        db_session, workspace_id=str(ws_id), execution_id=str(run["id"])
    )
    assert total == 1, events
    assert events[0]["event_name"] == "agent_run_completed"
    assert events[0]["cost_usd"] == pytest.approx(expected_cost)
    assert events[0]["attributes"]["run_id"] == str(run["id"])

    dashboard = await client.get(
        f"/api/v1/dashboard/stats?workspace_id={ws_id}&days=30", headers=auth_headers
    )
    assert dashboard.status_code == 200, dashboard.text
    dash = dashboard.json()
    assert dash["call_count"] == 1
    assert dash["total_tokens"] == expected_tokens
    assert dash["total_cost_usd"] == pytest.approx(expected_cost)
    assert dash["workspace"]["call_count"] == 1
    assert dash["workspace"]["total_tokens"] == expected_tokens
    assert dash["workspace"]["total_cost_usd"] == pytest.approx(expected_cost)
    assert dash["workspace"]["run_count"] == 1
    assert [r["run_id"] for r in dash["workspace"]["recent_runs"]] == [str(run["id"])]

    stats = await client.get(
        f"/api/v1/workspaces/{ws_id}/events/stats?days=30", headers=auth_headers
    )
    assert stats.status_code == 200, stats.text
    tel = stats.json()
    assert tel["llm_calls"] == 1
    assert tel["total_tokens"] == expected_tokens
    assert tel["llm_cost_usd"] == pytest.approx(expected_cost)
    assert tel["total_cost_usd"] == pytest.approx(expected_cost)
    return run


# ─── 1. Raw chat is a traced run ─────────────────────────────────


class TestRawChatIsTracedRun:
    async def test_raw_gateway_call_agrees_everywhere(
        self, client, auth_headers, test_workspace, test_user, db_session, monkeypatch
    ):
        """A raw gateway call (route_chat_completion_raw) creates one
        run row, one ledger row, and agrees on Dashboard, Telemetry
        and trace with the same tokens and cost."""
        ws_id = test_workspace["id"]
        await _setup_openai(db_session, monkeypatch)
        expected_cost = calculate_cost("gpt-4o-mini", 100, 50)

        result = await mcp_service.route_chat_completion_raw(
            db_session,
            ChatCompletionRequest(
                model="gpt-4o-mini",
                messages=[ChatMessage(role="user", content="hi")],
            ),
            workspace_id=ws_id,
            user_id=test_user["id"],
        )
        assert result["message"]["content"] == "answer"
        assert result["cost_usd"] == pytest.approx(expected_cost)

        await _assert_run_agrees_everywhere(
            client, auth_headers, db_session, ws_id, 150, expected_cost
        )

    async def test_gateway_chat_endpoint_is_a_traced_run(
        self, client, auth_headers, test_workspace, db_session, monkeypatch
    ):
        """The public raw path (POST /mcp/chat/completions) is a traced
        run too, not just the service function."""
        ws_id = test_workspace["id"]
        await _setup_openai(db_session, monkeypatch)
        expected_cost = calculate_cost("gpt-4o-mini", 100, 50)

        chat = await client.post(
            "/api/v1/mcp/chat/completions",
            params={"workspace_id": ws_id},
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
            headers=auth_headers,
        )
        assert chat.status_code == 200, chat.text
        assert chat.json()["cost_usd"] == pytest.approx(expected_cost)

        await _assert_run_agrees_everywhere(
            client, auth_headers, db_session, ws_id, 150, expected_cost
        )

    async def test_streamed_call_is_a_traced_run(
        self, client, auth_headers, test_workspace, db_session, monkeypatch
    ):
        """A streamed gateway call creates one run row and one ledger
        row, and the done event carries the same usage."""
        ws_id = test_workspace["id"]
        await provider_service.upsert_provider_config(
            db_session,
            ProviderConfigCreate(provider=LLMProvider.OPENAI, api_key="<redacted>"),
        )

        async def fake_stream(api_key, messages, model, temperature, max_tokens, base_url, **kwargs):
            yield {"type": "delta", "content": "Hello"}
            yield {"type": "usage", "prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}

        monkeypatch.setattr(mcp_service, "_stream_openai_compatible", fake_stream)
        expected_cost = calculate_cost("gpt-4o-mini", 9, 4)

        events = [
            evt async for evt in mcp_service.stream_chat_completion(
                db_session,
                ChatCompletionRequest(
                    model="gpt-4o-mini",
                    messages=[ChatMessage(role="user", content="hi")],
                ),
                workspace_id=ws_id,
            )
        ]
        assert events[-1]["type"] == "done"
        assert events[-1]["usage"]["total_tokens"] == 13
        assert events[-1]["cost_usd"] == pytest.approx(expected_cost)

        await _assert_run_agrees_everywhere(
            client, auth_headers, db_session, ws_id, 13, expected_cost
        )


# ─── 2. A rejected reservation spends nothing ────────────────────


class TestBlockedCallSpendsNothing:
    async def test_blocked_call_has_no_spend_and_shows_blocked(
        self, client, auth_headers, test_workspace, db_session, monkeypatch
    ):
        """A call the budget reservation rejects: the provider is
        never called, no ledger row exists, and the run row plus the
        telemetry event both show the block."""
        ws_id = test_workspace["id"]
        called: list = []
        await _setup_openai(db_session, monkeypatch, called=called)
        # A $0.000001 monthly hard limit is below the reservation
        # estimate for any real call, so the very first call blocks.
        await _set_budget(
            client, ws_id, auth_headers,
            monthly_limit_usd=0.000001, hard_limit=True,
        )

        chat = await client.post(
            "/api/v1/mcp/chat/completions",
            params={"workspace_id": ws_id},
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
            headers=auth_headers,
        )
        assert chat.status_code == 402, chat.text
        assert "budget" in chat.json()["detail"].lower()

        # The raw path refuses the same way.
        with pytest.raises(mcp_service.MCPError) as exc_info:
            await mcp_service.route_chat_completion_raw(
                db_session,
                ChatCompletionRequest(
                    model="gpt-4o-mini",
                    messages=[ChatMessage(role="user", content="hi")],
                ),
                workspace_id=ws_id,
            )
        assert exc_info.value.status_code == 402
        assert "budget" in str(exc_info.value).lower()

        assert called == [], "blocked call must not reach the provider"
        assert _ledger_rows(db_session, ws_id) == []

        runs = _run_rows(db_session, ws_id)
        assert len(runs) == 2, runs
        for run in runs:
            assert run["status"] == "failed"
            assert "budget" in (run.get("error_message") or "").lower()
            assert run["total_tokens"] == 0
            assert run["cost_usd"] == 0.0
            steps = await run_store.list_steps(db_session, str(run["id"]))
            assert len(steps) == 1, steps
            assert steps[0]["kind"] == "guardrail"
            assert steps[0]["name"] == "budget reservation"
            assert steps[0]["status"] == "blocked"
            events, total = await telemetry_service.list_events(
                db_session, workspace_id=str(ws_id), execution_id=str(run["id"])
            )
            assert total == 1, events
            assert events[0]["event_name"] == "agent_run_failed"
            assert events[0]["cost_usd"] == 0.0

        dashboard = await client.get(
            f"/api/v1/dashboard/stats?workspace_id={ws_id}&days=30", headers=auth_headers
        )
        assert dashboard.status_code == 200, dashboard.text
        assert dashboard.json()["call_count"] == 0
        assert dashboard.json()["total_cost_usd"] == 0.0

    async def test_blocked_stream_spends_nothing(
        self, client, auth_headers, test_workspace, db_session, monkeypatch
    ):
        """A streamed call the reservation rejects yields an error
        event, never calls the provider, and leaves a blocked run."""
        ws_id = test_workspace["id"]
        called: list = []
        await _setup_openai(db_session, monkeypatch, called=called)

        async def fake_stream(api_key, messages, model, temperature, max_tokens, base_url, **kwargs):
            called.append(True)
            yield {"type": "delta", "content": "should not happen"}

        monkeypatch.setattr(mcp_service, "_stream_openai_compatible", fake_stream)
        await _set_budget(
            client, ws_id, auth_headers,
            monthly_limit_usd=0.000001, hard_limit=True,
        )

        events = [
            evt async for evt in mcp_service.stream_chat_completion(
                db_session,
                ChatCompletionRequest(
                    model="gpt-4o-mini",
                    messages=[ChatMessage(role="user", content="hi")],
                ),
                workspace_id=ws_id,
            )
        ]
        assert events[-1]["type"] == "error"
        assert "budget" in events[-1]["message"].lower()
        assert called == []
        assert _ledger_rows(db_session, ws_id) == []
        runs = _run_rows(db_session, ws_id)
        assert len(runs) == 1, runs
        assert runs[0]["status"] == "failed"
        steps = await run_store.list_steps(db_session, str(runs[0]["id"]))
        assert len(steps) == 1 and steps[0]["status"] == "blocked"


# ─── 3. A run-loop call still makes exactly one run ─────────────


class TestRunLoopCallMakesOneRun:
    async def test_agent_run_creates_exactly_one_run_row(
        self, db_session, test_user, monkeypatch
    ):
        """An agent run through the runtime still writes exactly one
        run row and one ledger row: the gateway must not create a
        second run for a call the run loop already records."""
        from app.models.agent import AgentStatus
        from app.schemas.agent import AgentCreate
        from app.schemas.workspace import WorkspaceCreate
        from app.services import agent_runtime, agent_service, workspace_service

        await _setup_openai(db_session, monkeypatch)
        ws = await workspace_service.create_workspace(
            db_session, WorkspaceCreate(name="T5 Agent WS"), owner=test_user
        )
        agent = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(
                name="T5 Agent",
                description="t5 test agent",
                system_prompt="You are a test agent.",
                model_provider="openai",
                model_name="gpt-4o-mini",
                temperature=0.2,
                max_tokens=256,
                tool_ids=[],
            ),
        )
        agent["status"] = AgentStatus.ACTIVE.value
        db_session.set(agent_service.AGENTS, agent["id"], agent)

        result = await agent_runtime.run_agent(
            db_session, agent, "hi", user_id=test_user["id"]
        )
        assert result["status"] == "completed", result
        assert result["output"] == "answer"

        runs = _run_rows(db_session, ws["id"])
        assert len(runs) == 1, runs
        assert runs[0]["total_tokens"] == 150
        rows = _ledger_rows(db_session, ws["id"])
        assert len(rows) == 1, rows
        assert rows[0]["total_tokens"] == 150
        assert rows[0]["trace_id"] == str(runs[0]["id"])
