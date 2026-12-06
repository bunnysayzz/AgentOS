"""T8 interconnection tests: one ledger, one enforcement point.

Dashboard, Telemetry and the budget check all read cost and tokens
from the ``llm_calls`` ledger, and a run row's own totals are a
projection of that ledger, never a second sum. The budget reservation
runs exactly once per model call, inside ``mcp_service.route()``.

The provider is scripted at the HTTP transport layer, never at the
gateway, so the gateway still records the ledger rows, prices them
and enforces the reservation: a fake gateway would prove nothing
about the link at all.
"""

import pytest

from app.models.agent import AgentStatus
from app.models.mcp import LLMProvider
from app.schemas.agent import AgentCreate
from app.schemas.mcp import ChatCompletionRequest, ChatMessage, ProviderConfigCreate
from app.schemas.workspace import WorkspaceCreate
from app.services import (
    agent_runtime,
    agent_service,
    budget_service,
    guardrails,
    mcp_service,
    provider_service,
    run_store,
    telemetry_service,
    workspace_service,
)
from app.services.model_pricing import calculate_cost

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
}


def _scripted_transport(script, called=None):
    """Fake provider HTTP call: each call pops the next scripted
    (content, prompt_tokens, completion_tokens) turn."""

    calls = {"n": 0}

    async def fake_call(api_key, messages, model, temperature, max_tokens, base_url="https://api.openai.com/v1", **kwargs):
        if called is not None:
            called.append(True)
        calls["n"] += 1
        content, prompt, completion = script[calls["n"] - 1]
        return {
            "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        }

    fake_call.calls = calls
    return fake_call


async def _setup_openai(db_session, monkeypatch, script, called=None):
    await provider_service.upsert_provider_config(
        db_session,
        ProviderConfigCreate(provider=LLMProvider.OPENAI, api_key="x"),
    )
    monkeypatch.setattr(mcp_service, "_call_openai_compatible", _scripted_transport(script, called=called))


async def _make_agent(db_session, ws_id, test_user, schema=False):
    agent = await agent_service.create_agent(
        db_session,
        ws_id,
        AgentCreate(
            name="T8 Agent",
            description="t8 test agent",
            system_prompt="You are a test agent. Answer as JSON.",
            model_provider="openai",
            model_name="gpt-4o-mini",
            temperature=0.2,
            max_tokens=256,
            tool_ids=[],
            config={"guardrails": {"output_schema": OUTPUT_SCHEMA}} if schema else None,
        ),
    )
    agent["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, agent["id"], agent)
    return agent


def _ledger_sum(db_session, ws_id):
    rows = db_session.query(mcp_service.LLM_CALLS, "workspace_id", str(ws_id))
    return (
        rows,
        sum(r.get("total_tokens") or 0 for r in rows),
        round(float(sum(r.get("cost_usd") or 0 for r in rows)), 6),
    )


async def _set_budget(client, ws_id, auth_headers, **kwargs):
    resp = await client.patch(
        f"/api/v1/workspaces/{ws_id}/budget",
        json=kwargs,
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


# ─── 1. One run, one number everywhere ───────────────────────────


class TestOneRunOneNumberEverywhere:
    async def test_two_turn_run_agrees_on_dashboard_telemetry_budget(
        self, client, auth_headers, test_workspace, test_user, db_session, monkeypatch
    ):
        """Two model turns: Dashboard, Telemetry, the budget check and
        the run row all report the ledger sum for the run."""
        ws_id = test_workspace["id"]
        await _setup_openai(
            db_session, monkeypatch,
            script=[("not json", 100, 50), ('{"answer": "done"}', 100, 50)],
        )
        agent = await _make_agent(db_session, ws_id, test_user, schema=True)

        result = await agent_runtime.run_agent(db_session, agent, "hi", user_id=test_user["id"])
        assert result["status"] == "completed", result

        rows, ledger_tokens, ledger_cost = _ledger_sum(db_session, ws_id)
        assert len(rows) == 2, rows
        assert ledger_tokens == 300
        assert ledger_cost == pytest.approx(2 * calculate_cost("gpt-4o-mini", 100, 50))

        run = db_session.query(run_store.RUNS, "workspace_id", str(ws_id))[0]
        assert run["total_tokens"] == ledger_tokens
        assert run["cost_usd"] == pytest.approx(ledger_cost)
        steps = await run_store.list_steps(db_session, str(run["id"]))
        model_steps = [s for s in steps if s.get("kind") == "model"]
        assert len(model_steps) == 2

        dashboard = await client.get(
            f"/api/v1/dashboard/stats?workspace_id={ws_id}&days=30", headers=auth_headers
        )
        assert dashboard.status_code == 200, dashboard.text
        dash = dashboard.json()
        assert dash["call_count"] == 2
        assert dash["total_tokens"] == ledger_tokens
        assert dash["total_cost_usd"] == pytest.approx(ledger_cost)
        assert dash["workspace"]["call_count"] == 2
        assert dash["workspace"]["total_tokens"] == ledger_tokens
        assert dash["workspace"]["total_cost_usd"] == pytest.approx(ledger_cost)
        assert len(dash["workspace"]["recent_runs"]) == 1
        assert dash["workspace"]["recent_runs"][0]["total_tokens"] == ledger_tokens
        assert dash["workspace"]["recent_runs"][0]["cost_usd"] == pytest.approx(ledger_cost)

        stats = await client.get(
            f"/api/v1/workspaces/{ws_id}/events/stats?days=30", headers=auth_headers
        )
        assert stats.status_code == 200, stats.text
        tel = stats.json()
        assert tel["llm_calls"] == 2
        assert tel["total_tokens"] == ledger_tokens
        assert tel["total_cost_usd"] == pytest.approx(ledger_cost)
        assert tel["llm_cost_usd"] == pytest.approx(ledger_cost)

        monthly = budget_service.get_period_costs(db_session, str(ws_id), "monthly")
        assert monthly["total_calls"] == 2
        assert monthly["total_tokens"] == ledger_tokens
        assert monthly["total_cost_usd"] == pytest.approx(ledger_cost)
        checked = budget_service.check_budget(db_session, str(ws_id))
        assert checked["monthly"]["total_cost_usd"] == pytest.approx(ledger_cost)


# ─── 2. A budget-rejected agent run spends nothing ───────────────


class TestBlockedAgentRunSpendsNothing:
    async def test_blocked_agent_run_has_no_spend_and_shows_blocked(
        self, client, auth_headers, test_workspace, test_user, db_session, monkeypatch
    ):
        """The workspace hard limit refuses the run loop's first call
        inside the gateway: the provider is never called, no ledger
        row exists, and the run shows the block with zero spend."""
        ws_id = test_workspace["id"]
        called: list = []
        await _setup_openai(db_session, monkeypatch, script=[("answer", 100, 50)], called=called)
        agent = await _make_agent(db_session, ws_id, test_user)
        await _set_budget(
            client, ws_id, auth_headers,
            monthly_limit_usd=0.000001, hard_limit=True,
        )

        result = await agent_runtime.run_agent(db_session, agent, "hi", user_id=test_user["id"])
        assert result["status"] == "failed", result
        assert "budget" in (result.get("error") or "").lower()

        assert called == [], "blocked call must not reach the provider"
        rows, ledger_tokens, ledger_cost = _ledger_sum(db_session, ws_id)
        assert rows == []
        assert ledger_tokens == 0
        assert ledger_cost == 0.0

        runs = db_session.query(run_store.RUNS, "workspace_id", str(ws_id))
        assert len(runs) == 1, runs
        run = runs[0]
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
        assert events[0]["cost_usd"] == 0.0


# ─── 3. No parallel total is maintained ──────────────────────────


class TestNoParallelTotal:
    async def test_step_without_ledger_row_funds_nothing(
        self, db_session, test_workspace, test_user
    ):
        """A model step carrying tokens and cost but no ledger row
        behind it leaves the run at zero: the step's numbers are
        trace detail, the ledger is the only source of run totals."""
        ws_id = test_workspace["id"]
        agent = await _make_agent(db_session, ws_id, test_user)
        run = await run_store.create_run(db_session, agent, "hi")
        await run_store.add_step(db_session, run, {
            "kind": "model", "name": "model call", "status": "completed",
            "model": "gpt-4o-mini", "prompt_tokens": 999,
            "completion_tokens": 999, "cost_usd": 9.99,
        })
        fresh = await run_store.get_run(db_session, str(run["id"]))
        assert fresh["total_tokens"] == 0
        assert fresh["cost_usd"] == 0.0
        assert run_store.ledger_usage(db_session, str(run["id"]))["total_tokens"] == 0

    async def test_run_totals_follow_the_ledger_not_the_step(
        self, db_session, test_workspace, test_user
    ):
        """When a ledger row and a step disagree, the run reports the
        ledger: the step's 999 tokens never leak into the totals."""
        ws_id = test_workspace["id"]
        agent = await _make_agent(db_session, ws_id, test_user)
        run = await run_store.create_run(db_session, agent, "hi")
        expected_cost = calculate_cost("gpt-4o-mini", 100, 50)
        mcp_service._record_call(
            db_session, ws_id, agent["id"], None, LLMProvider.OPENAI,
            "gpt-4o-mini", None, [{"role": "user", "content": "hi"}],
            0.7, None, "hello", "stop", 100, 50, expected_cost, 90,
            False, None, False, trace_id=str(run["id"]),
        )
        await run_store.add_step(db_session, run, {
            "kind": "model", "name": "model call", "status": "completed",
            "model": "gpt-4o-mini", "prompt_tokens": 999,
            "completion_tokens": 999, "cost_usd": 9.99,
        })
        fresh = await run_store.get_run(db_session, str(run["id"]))
        assert fresh["total_tokens"] == 150
        assert fresh["prompt_tokens"] == 100
        assert fresh["completion_tokens"] == 50
        assert fresh["cost_usd"] == pytest.approx(expected_cost)

    async def test_child_totals_come_from_the_child_ledger(
        self, db_session, test_workspace, test_user
    ):
        """Parent child totals are recomputed from the children's
        ledger rows, not accumulated from child row fields."""
        ws_id = test_workspace["id"]
        agent = await _make_agent(db_session, ws_id, test_user)
        parent = await run_store.create_run(db_session, agent, "hi")
        child = await run_store.create_run(db_session, agent, "hi")
        expected_cost = calculate_cost("gpt-4o-mini", 100, 50)
        mcp_service._record_call(
            db_session, ws_id, agent["id"], None, LLMProvider.OPENAI,
            "gpt-4o-mini", None, [{"role": "user", "content": "hi"}],
            0.7, None, "hello", "stop", 100, 50, expected_cost, 90,
            False, None, False, trace_id=str(child["id"]),
        )
        run_store.refresh_run_usage(db_session, child)
        parent["child_run_ids"] = [str(child["id"])]
        run_store.refresh_child_usage(db_session, parent)
        fresh = await run_store.get_run(db_session, str(parent["id"]))
        assert fresh["child_tokens"] == 150
        assert fresh["child_cost_usd"] == pytest.approx(expected_cost)
        assert fresh["total_tokens"] == 0
        assert fresh["cost_usd"] == 0.0


# ─── 4. Enforcement happens exactly once per model call ─────────


class TestReservationRunsOnce:
    async def test_two_turn_run_reserves_twice_not_four_times(
        self, db_session, test_workspace, test_user, monkeypatch
    ):
        """One reservation per gateway call: the loop no longer
        reserves, so two model turns mean two reservations."""
        ws_id = test_workspace["id"]
        await _setup_openai(
            db_session, monkeypatch,
            script=[("not json", 100, 50), ('{"answer": "done"}', 100, 50)],
        )
        agent = await _make_agent(db_session, ws_id, test_user, schema=True)

        calls = {"n": 0}
        original = guardrails.check_reservation

        def counting(*args, **kwargs):
            calls["n"] += 1
            return original(*args, **kwargs)

        monkeypatch.setattr(guardrails, "check_reservation", counting)
        result = await agent_runtime.run_agent(db_session, agent, "hi", user_id=test_user["id"])
        assert result["status"] == "completed", result
        assert calls["n"] == 2, calls

    async def test_standalone_call_reserves_once(
        self, db_session, test_workspace, test_user, monkeypatch
    ):
        """A standalone gateway call reserves exactly once too."""
        ws_id = test_workspace["id"]
        await _setup_openai(db_session, monkeypatch, script=[("answer", 100, 50)])
        calls = {"n": 0}
        original = guardrails.check_reservation

        def counting(*args, **kwargs):
            calls["n"] += 1
            return original(*args, **kwargs)

        monkeypatch.setattr(guardrails, "check_reservation", counting)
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
        assert calls["n"] == 1, calls
