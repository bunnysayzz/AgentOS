"""Monitoring-2 tests: traces link up, costs count once, eval runs visible.

Covers the monitoring-2 PR (M-P1-9..15, M-P2-1/2/6/8/9/10/11/12):
the telemetry event-cost dedupe, the run_id link on telemetry
events, parent totals in telemetry and budget checks, phantom-token
filters, the eval run row, the demo parked-run 409, memory
attribution, workflow child runs, and the dashboard window.
"""

from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient

from app.core.db import stamp
from app.schemas.mcp import ChatCompletionResponse
from app.schemas.telemetry import TelemetryEventCreate
from app.services import (
    agent_runtime,
    budget_service,
    dashboard_service,
    mcp_service,
    memory_service,
    run_store,
    telemetry_service,
    workflow_service,
)
from app.services.guardrails import BudgetExceededError


def _seed_call(db, ws_id, *, trace_id=None, execution_id=None, tokens=50,
               cost=0.01, is_error=False, created_at=None):
    row = stamp({
        "workspace_id": ws_id,
        "agent_id": "agent-1",
        "model_name": "gpt-4o-mini",
        "provider": "openai",
        "prompt_tokens": tokens // 2,
        "completion_tokens": tokens - tokens // 2,
        "total_tokens": tokens,
        "cost_usd": cost,
        "trace_id": trace_id,
        "execution_id": execution_id,
        "is_error": is_error,
    })
    if created_at is not None:
        row["created_at"] = created_at
    db.add(mcp_service.LLM_CALLS, row)
    return row


def _seed_run(db, ws_id, *, run_id=None, status="completed", tokens=0,
              cost=0.0, parent_run_id=None, created_at=None, **extra):
    row = stamp({
        "workspace_id": ws_id,
        "agent_id": "agent-1",
        "agent_name": "Agent One",
        "status": status,
        "total_tokens": tokens,
        "cost_usd": cost,
        "parent_run_id": parent_run_id,
    })
    row.update(extra)
    if run_id is not None:
        row["id"] = run_id
    if created_at is not None:
        row["created_at"] = created_at
    db.add(run_store.RUNS, row)
    return row


# ─── M-P1-10: events list matches attributes.run_id ───────────────────


async def test_list_events_matches_attributes_run_id(db_session, test_workspace):
    """An execution-linked run's events are found by its run id.

    The event's execution_id column carries the workflow execution
    id, not the run id, so filtering the column alone found nothing
    for it and RunInspector's "View in Telemetry" came back empty.
    """
    ws_id = test_workspace["id"]
    await telemetry_service.create_event(
        db_session, ws_id,
        TelemetryEventCreate(
            event_name="agent_execution_completed", event_type="execution",
            severity="info", cost_usd=0.01,
            attributes={"agent_id": "agent-1", "run_id": "run-1"},
        ),
        execution_id="exec-1",
    )

    events, _ = await telemetry_service.list_events(
        db_session, workspace_id=ws_id, execution_id="run-1"
    )
    assert len(events) == 1
    assert events[0]["event_name"] == "agent_execution_completed"

    # The workflow execution id still finds it too.
    events, _ = await telemetry_service.list_events(
        db_session, workspace_id=ws_id, execution_id="exec-1"
    )
    assert len(events) == 1


# ─── M-P1-11: parent telemetry event includes child spend ─────────────


async def test_parent_telemetry_event_includes_child_spend(db_session, test_workspace):
    """An orchestrator parent event no longer shows $0.00 while its
    members spent real money: the event cost is own plus child spend,
    and includes_child_spend marks it so the cost sum can skip the
    children instead of counting the same money twice."""
    ws_id = test_workspace["id"]
    agent = {"id": "agent-1", "name": "Parent", "workspace_id": ws_id}
    run = {
        "id": "parent-1", "execution_id": "exec-1",
        "cost_usd": 0.25, "child_cost_usd": 0.5,
        "total_tokens": 5, "child_tokens": 10,
        "child_run_ids": ["child-1"],
        "step_count": 1, "duration_ms": 100,
    }
    await agent_runtime._record_run_telemetry(
        db_session, run, agent, "completed", None
    )

    events, _ = await telemetry_service.list_events(
        db_session, workspace_id=ws_id, execution_id="parent-1"
    )
    assert len(events) == 1
    event = events[0]
    assert event["cost_usd"] == pytest.approx(0.75)
    assert event["attributes"]["includes_child_spend"] is True
    assert event["attributes"]["child_cost_usd"] == pytest.approx(0.5)
    assert event["attributes"]["child_tokens"] == 10


# ─── M-P1-13: one run, one status, live totals ────────────────────────


def test_project_execution_keeps_awaiting_approval_and_live_totals():
    """The legacy execution projection maps awaiting_approval to
    paused and hid tokens/cost until finished, while the Runs list on
    the same AgentDetail tab showed awaiting_approval with live
    totals: one run read as two different runs."""
    projected = run_store.project_execution({
        "id": "run-1", "status": "awaiting_approval",
        "total_tokens": 42, "cost_usd": 0.1,
    })
    assert projected["status"] == "awaiting_approval"
    assert projected["total_tokens"] == 42
    assert projected["cost_usd"] == pytest.approx(0.1)


# ─── M-P1-14: phantom tokens from failed-provider replies ─────────────


def test_ledger_usage_skips_failed_provider_rows(db_session, test_workspace):
    """The simulated "all providers unavailable" reply carries
    estimated tokens for a call that never happened; the ledger sum
    must not count them."""
    ws_id = test_workspace["id"]
    _seed_call(db_session, ws_id, trace_id="run-1", tokens=100, cost=0.0, is_error=True)
    _seed_call(db_session, ws_id, trace_id="run-1", tokens=50, cost=0.01)

    usage = run_store.ledger_usage(db_session, "run-1")
    assert usage["total_tokens"] == 50
    assert usage["cost_usd"] == pytest.approx(0.01)


# ─── M-P1-15: workflow spend counted once in the event-cost sum ───────


def test_deduped_event_cost_counts_each_run_once():
    """A workflow completion event already includes every child run's
    spend, a parent event already includes its members', and a parked
    run that later resumes records a second event: summing every
    event counted all three twice."""
    rows = [
        {"event_name": "workflow_execution_completed", "execution_id": "wf-1",
         "cost_usd": 1.0, "created_at": "2026-12-08T10:00:03Z", "attributes": {}},
        {"event_name": "agent_execution_completed", "execution_id": "wf-1",
         "cost_usd": 0.6, "created_at": "2026-12-08T10:00:01Z",
         "attributes": {"run_id": "r1"}},
        {"event_name": "agent_execution_completed", "execution_id": "wf-1",
         "cost_usd": 0.4, "created_at": "2026-12-08T10:00:02Z",
         "attributes": {"run_id": "r2"}},
        {"event_name": "agent_execution_completed", "execution_id": "p1",
         "cost_usd": 0.3, "created_at": "2026-12-08T10:00:01Z",
         "attributes": {"run_id": "p1", "includes_child_spend": True}},
        {"event_name": "agent_execution_completed", "execution_id": "m1",
         "cost_usd": 0.3, "created_at": "2026-12-08T10:00:01Z",
         "attributes": {"run_id": "m1", "parent_run_id": "p1"}},
        {"event_name": "agent_execution_paused", "execution_id": "r3",
         "cost_usd": 0.1, "created_at": "2026-12-08T10:00:01Z",
         "attributes": {"run_id": "r3"}},
        {"event_name": "agent_execution_completed", "execution_id": "r3",
         "cost_usd": 0.2, "created_at": "2026-12-08T10:00:02Z",
         "attributes": {"run_id": "r3"}},
        {"event_name": "custom_note", "execution_id": None,
         "cost_usd": 0.05, "created_at": "2026-12-08T10:00:01Z",
         "attributes": {}},
    ]
    # Workflow 1.0 + parent 0.3 + resumed run's latest 0.2 + run-less 0.05.
    assert telemetry_service._deduped_event_cost(rows) == pytest.approx(1.55)


async def test_workspace_event_cost_uses_deduped_sum(db_session, test_workspace):
    """The lone run-less event still counts as-is: the old test
    asserted telemetry_event_cost_usd == 9.99 for exactly that row."""
    ws_id = test_workspace["id"]
    await telemetry_service.create_event(
        db_session, ws_id,
        TelemetryEventCreate(
            event_name="agent_execution_completed", event_type="execution",
            severity="info", cost_usd=9.99, duration_ms=100,
        ),
        execution_id="exec-wrong-cost",
    )
    stats = await telemetry_service.get_workspace_stats(db_session, ws_id, days=30)
    assert stats["telemetry_event_cost_usd"] == pytest.approx(9.99)


# ─── M-P2-6: Recent Runs windowed to the same days as the cards ───────


async def test_workspace_stats_recent_runs_windowed_to_days(db_session, test_workspace):
    """Recent Runs showed spend the 7-day cards excluded, so the page
    contradicted itself."""
    ws_id = test_workspace["id"]
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    _seed_run(db_session, ws_id, run_id="old-run", tokens=100, cost=0.5, created_at=old)
    fresh = _seed_run(db_session, ws_id, run_id="fresh-run", tokens=10, cost=0.01)

    stats = await dashboard_service._workspace_stats(db_session, ws_id, days=7)
    assert stats is not None
    recent_ids = [r["run_id"] for r in stats["recent_runs"]]
    assert recent_ids == [fresh["id"]]


# ─── M-P2-8: call counts exclude failed provider attempts ─────────────


async def test_dashboard_counts_skip_failed_provider_rows(
    client: AsyncClient, auth_headers: dict, test_workspace, db_session
):
    """Each failed fallback attempt writes one llm_calls row; the
    dashboard call count used to count it as a real call."""
    ws_id = test_workspace["id"]
    _seed_call(db_session, ws_id, tokens=100, cost=0.0, is_error=True)
    _seed_call(db_session, ws_id, tokens=50, cost=0.01)

    resp = await client.get(
        f"/api/v1/dashboard/stats?workspace_id={ws_id}&days=7",
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    ws = resp.json()["workspace"]
    assert ws["call_count"] == 1
    assert ws["total_tokens"] == 50
    assert ws["total_cost_usd"] == pytest.approx(0.01)


# ─── M-P2-12: dateless ledger rows counted in every period forever ────


def test_rows_in_period_excludes_dateless_rows():
    """get_period_costs already dropped rows with no created_at;
    _rows_in_period included them, so the breakdown and the period
    totals disagreed about the same ledger. A dateless row cannot be
    written through db.set (it stamps created_at), so the rows come
    from a stub: legacy rows predate the stamp."""
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=60)).isoformat()
    rows = [
        {"id": "old-1", "workspace_id": "ws-1", "prompt_tokens": 5,
         "completion_tokens": 5, "total_tokens": 10, "cost_usd": 0.001,
         "created_at": old},
        {"id": "in-period-1", "workspace_id": "ws-1", "prompt_tokens": 25,
         "completion_tokens": 25, "total_tokens": 50, "cost_usd": 0.01,
         "created_at": now.isoformat()},
        {"id": "dateless-1", "workspace_id": "ws-1", "prompt_tokens": 500,
         "completion_tokens": 500, "total_tokens": 1000, "cost_usd": 1.0},
    ]

    class _StubDB:
        def query(self, coll, field, value):
            return [r for r in rows if r.get(field) == value]

        def query_since(self, coll, field, value, since_iso, limit=None):
            return [
                r for r in rows
                if r.get(field) == value and (r.get("created_at") or "") >= since_iso
            ]

    db = _StubDB()
    in_period = budget_service._rows_in_period(db, "ws-1", "monthly")
    assert [r["id"] for r in in_period] == ["in-period-1"]

    totals = budget_service.get_period_costs(db, "ws-1", "monthly")
    assert totals["total_calls"] == 1
    assert totals["total_tokens"] == 50
    assert totals["total_cost_usd"] == pytest.approx(0.01)


# ─── M-P2-2: memory consolidation spend is attributed ─────────────────


async def test_memory_consolidation_attributed_to_memory_agent(db_session, monkeypatch):
    """The consolidation call ran with no agent, so its spend landed
    under "unknown" in the by-agent breakdown and in no agent history."""
    from app.services import provider_service

    captured = {}

    async def _fake_route(db, request, workspace_id=None, agent_id=None, **kwargs):
        captured["agent_id"] = agent_id
        return type("Resp", (), {"choices": [{"message": {"content": "summary text"}}]})()

    async def _active_configs(db):
        return [{"is_active": True, "provider": "groq",
                 "default_model": "llama-3.3-70b-versatile"}]

    async def _no_overrides(db, ws_id):
        return []

    monkeypatch.setattr(provider_service, "list_provider_configs", _active_configs)
    monkeypatch.setattr(
        provider_service, "list_workspace_provider_configs", _no_overrides
    )
    monkeypatch.setattr(mcp_service, "route_chat_completion", _fake_route)

    result = await memory_service._summarise_entries(
        db_session,
        [{"role": "user", "content": "remember the refund window is 30 days"}],
        workspace_id="ws-1",
    )
    assert result == "summary text"
    assert captured["agent_id"] == "memory"


# ─── M-P2-1: a parked demo run is a 409, not a 503 ────────────────────


async def test_demo_chat_parked_run_is_409_not_503(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    """A demo agent with an approval-gated tool always failed with
    503 and the parked run had no guest continue path. The run is
    waiting, not broken: 409 says so and how to proceed."""
    from app.api import demo as demo_api
    from app.services import agent_runtime as runtime

    demo_api._chat_hits.clear()
    demo = (await client.get("/api/v1/demo/workspace")).json()
    agent_id = demo["published_agents"][0]["id"]

    async def _parked_run(*args, **kwargs):
        return {"status": "awaiting_approval", "run_id": "run-parked"}

    monkeypatch.setattr(runtime, "run_agent", _parked_run)

    resp = await client.post(
        "/api/v1/demo/chat",
        json={"agent_id": agent_id, "messages": [{"role": "user", "content": "Hello"}]},
        headers={"x-demo-api-key": "test-key"},
    )
    assert resp.status_code == 409, resp.text
    detail = resp.json()["detail"]
    assert "waiting for approval" in detail
    assert "run-parked" in detail


# ─── M-P1-9 + M-P2-10: eval cases link, the eval run has a row ────────


async def _fake_eval_gateway(db, request, workspace_id=None, agent_id=None,
                             execution_id=None, preferred_provider=None, **kwargs):
    """Canned gateway with a run id, like the real gateway returns."""
    from app.core.enums import LLMProvider

    last_user = ""
    for m in request.messages:
        if m.role == "user":
            last_user = m.content or ""
    if "evaluation judge" in last_user:
        content = '{"score": 0.9, "passed": true, "reasoning": "Covers the refund window."}'
    else:
        content = "The refund window is 30 days."
    return ChatCompletionResponse(
        id="chatcmpl-fake",
        model=request.model,
        provider=LLMProvider.GROQ,
        choices=[{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        cost_usd=0.0001,
        created=datetime.now(timezone.utc),
        run_id="run-fake",
    )


async def test_eval_run_has_run_row_and_linked_cases(
    client: AsyncClient, auth_headers: dict, test_workspace, db_session, monkeypatch
):
    """Bare-model eval cases dropped their gateway run id, judge calls
    were unlinkable, and the eval run itself was an eval_runs row
    only: no run row, no telemetry event, nothing in history."""
    monkeypatch.setattr(mcp_service, "route_chat_completion", _fake_eval_gateway)
    ws = test_workspace["id"]

    suite = (await client.post(
        f"/api/v1/workspaces/{ws}/evaluations/suites",
        json={"name": "Quality Suite", "description": "Measures output quality"},
        headers=auth_headers,
    )).json()
    case = await client.post(
        f"/api/v1/workspaces/{ws}/evaluations/suites/{suite['id']}/test-cases",
        json={"input": "Refund policy question", "expected_output": "30 days",
              "criteria": "Mentions the refund window"},
        headers=auth_headers,
    )
    assert case.status_code == 200, case.text
    run = await client.post(
        f"/api/v1/workspaces/{ws}/evaluations/runs",
        json={"suite_id": suite["id"], "model_name": "gpt-4o"},
        headers=auth_headers,
    )
    run_id = run.json()["id"]

    resp = await client.post(
        f"/api/v1/workspaces/{ws}/evaluations/runs/{run_id}/execute",
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    result = resp.json()["results"][0]
    assert result["agent_run_id"] == "run-fake"
    assert result["judge_run_id"] == "run-fake"

    # The eval run itself is a run row now, finished with its summary.
    eval_run_row = await run_store.get_run(db_session, run_id)
    assert eval_run_row is not None
    assert eval_run_row["status"] == "completed"

    # And it recorded a telemetry event, so it shows in telemetry.
    events, _ = await telemetry_service.list_events(
        db_session, workspace_id=ws, execution_id=run_id
    )
    assert any(
        e["event_name"] == "agent_run_completed"
        and (e.get("attributes") or {}).get("run_id") == run_id
        for e in events
    )


# ─── M-P2-9: workflow child runs are listed ───────────────────────────


async def test_list_execution_child_runs(db_session, test_workspace):
    """Child agent runs carry parent_run_id equal to the workflow
    execution id, so they surfaced only inside graph node outputs
    and the trace endpoint, never in a runs list."""
    ws_id = test_workspace["id"]
    exec_id = "exec-wf-1"
    db_session.set(workflow_service.WORKFLOW_EXECUTIONS, exec_id, stamp({
        "id": exec_id, "workflow_id": "wf-1", "workspace_id": ws_id,
        "status": "completed",
    }))
    _seed_run(db_session, ws_id, run_id="child-1", parent_run_id=exec_id,
              tokens=10, cost=0.01)
    _seed_run(db_session, ws_id, run_id="unrelated", tokens=5, cost=0.0)

    children = await workflow_service.list_execution_child_runs(db_session, exec_id)
    assert [c["run_id"] for c in children] == ["child-1"]
    assert children[0]["agent_name"] == "Agent One"
    assert children[0]["total_tokens"] == 10
    assert children[0]["cost_usd"] == pytest.approx(0.01)


# ─── M-P2-11: per-run cost caps bind the parent total ─────────────────


def test_check_budget_counts_child_spend():
    """An orchestrator with N members could spend N times the cap
    while each child stayed under its own."""
    budget = {"max_turns": 10, "max_tokens_total": 1000, "max_cost_usd": 1.0}
    # Own spend is under, own plus child is over.
    with pytest.raises(BudgetExceededError):
        agent_runtime._check_budget(
            budget,
            {"step_count": 0, "total_tokens": 900, "child_tokens": 200,
             "cost_usd": 0.1, "child_cost_usd": 0.1},
            started_mono=0.0,
        )
    with pytest.raises(BudgetExceededError):
        agent_runtime._check_budget(
            budget,
            {"step_count": 0, "total_tokens": 100, "child_tokens": 0,
             "cost_usd": 0.9, "child_cost_usd": 0.2},
            started_mono=0.0,
        )
    # Under on both, no raise.
    agent_runtime._check_budget(
        budget,
        {"step_count": 0, "total_tokens": 900, "child_tokens": 50,
         "cost_usd": 0.1, "child_cost_usd": 0.1},
        started_mono=0.0,
    )


async def test_enforce_reservation_counts_child_spend(db_session, test_workspace, monkeypatch):
    """The gateway reservation read only the single run row's ledger
    spend, so the same N-times-cap hole applied to the next call."""
    from app.services import guardrails

    ws_id = test_workspace["id"]
    _seed_call(db_session, ws_id, trace_id="parent-1", tokens=10, cost=0.01)
    _seed_call(db_session, ws_id, trace_id="child-1", tokens=20, cost=0.02)
    run = {"id": "parent-1", "child_run_ids": ["child-1"]}

    captured = {}
    monkeypatch.setattr(
        guardrails, "check_reservation",
        lambda db, ws, budget, run_cost, model, messages, max_tokens, **kw: captured.setdefault("run_cost", run_cost),
    )

    await mcp_service._enforce_reservation(
        db_session, run, ws_id, {}, "gpt-4o-mini", [], None,
    )
    assert captured["run_cost"] == pytest.approx(0.03)
