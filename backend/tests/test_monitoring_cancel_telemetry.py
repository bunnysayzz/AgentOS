"""Tests for run cancel / pause / telemetry lifecycle (monitoring-1).

Covers: cancel on a parked run ends it at once (M-P1-1), team and
orchestrator cancel routes plus Playground Stop's server cancel
(M-P1-2, backend half), stream disconnect finishes a run as cancelled
(M-P1-3), the reaper fans telemetry and webhooks out (M-P1-4), parked
runs get telemetry events and OTel spans (M-P1-5, spans in
test_target_t21_otel), the team envelope reports parked honestly and
orchestrator members are not retried fresh when parked (M-P1-6),
distinct webhook events for paused/cancelled runs (M-P1-7), and
workflow pause/cancel fan-out plus child-run cancel (M-P1-8).
"""

import asyncio
import json
from contextlib import suppress
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient

from app.core.collections import DELIVERIES, EVENTS, WORKFLOW_EXECUTIONS, WORKFLOWS
from app.core.db import FirestoreDB
from app.core.enums import AgentStatus, ToolAuthType, ToolType
from app.main import _reap_orphaned_executions
from app.schemas.agent import AgentCreate
from app.schemas.tool import ToolCreate
from app.services import (
    agent_runtime,
    agent_service,
    orchestrator_runner,
    outbound_webhooks,
    run_store,
    supervisor_service,
    tool_service,
)

HOOK_URL = "https://hooks.example.com/events"


def _raw_response(content="", tool_calls=None, prompt=10, completion=5, cost=0.0001):
    return {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "message": {"role": "assistant", "content": content, "tool_calls": tool_calls or []},
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        "cost_usd": cost,
    }


def _tool_call(name, args, call_id="call-1"):
    return {
        "id": call_id, "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


def _event_names_for_run(db_session, run_id):
    return [
        e.get("event_name")
        for e in db_session.query(EVENTS)
        if (e.get("attributes") or {}).get("run_id") == str(run_id)
    ]


def _fake_http_client(calls: list, fail: bool = False, status: int = 200):
    """Stand-in for httpx.AsyncClient that records deliveries."""

    class FakeResponse:
        def __init__(self, status_code: int):
            self.status_code = status_code
            self.text = "ok"

    class FakeClient:
        def __init__(self, timeout=10, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, content=None, headers=None, extensions=None):
            calls.append({"url": url, "json": json, "content": content, "headers": headers or {}})
            if fail:
                raise ConnectionError("hook is down")
            return FakeResponse(status)

    return FakeClient


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Monitoring WS", description="monitoring tests"),
        owner=test_user,
    )


@pytest.fixture
async def calculator(db_session: FirestoreDB, ws: dict):
    return await tool_service.create_tool(
        db_session,
        ToolCreate(
            name="Calculator",
            slug="calculator",
            description="Evaluate an arithmetic expression.",
            tool_type=ToolType.BUILTIN,
            source="builtin",
            schema_definition={
                "type": "object",
                "properties": {"expression": {"type": "string"}},
                "required": ["expression"],
            },
            auth_type=ToolAuthType.NONE,
            is_public=False,
        ),
        workspace_id=ws["id"],
    )


@pytest.fixture
async def agent(db_session: FirestoreDB, ws: dict, calculator: dict):
    created = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name="Monitoring Agent",
            description="test agent",
            system_prompt="You are a test agent. Use the calculator for math.",
            model_provider="groq",
            model_name="llama-3.3-70b-versatile",
            temperature=0.2,
            max_tokens=256,
            tool_ids=[calculator["id"]],
        ),
    )
    created["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, created["id"], created)
    return created


@pytest.fixture
async def api_setup(client: AsyncClient, auth_headers: dict, db_session: FirestoreDB, test_user: dict, ws: dict, agent: dict, calculator: dict):
    return {"ws": ws, "agent": agent, "calculator": calculator}


def _runs_url(setup):
    return f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['agent']['id']}/runs"


async def _parked_run(db_session, agent, status="awaiting_approval"):
    """A run parked at an approval gate, as the runtime leaves it."""
    run = await run_store.create_run(db_session, agent, "hello")
    run["status"] = status
    if status == "awaiting_approval":
        run["pending_approval"] = {
            "tool": "calculator",
            "tool_call_id": "call-1",
            "args": {"expression": "1+1"},
            "remaining_calls": [],
            "requested_at": "2026-12-08T00:00:00Z",
            "reason": "write tool needs approval",
        }
    run_store.checkpoint_run(db_session, run, [{"role": "user", "content": "hello"}])
    run_store.save_run(db_session, run)
    return run


# ─── Stream disconnect + parked telemetry (M-P1-3, M-P1-5) ───────


class TestStreamDisconnect:
    async def test_disconnect_finishes_run_as_cancelled(self, db_session, agent, monkeypatch):
        """A client that goes away mid-stream leaves a cancelled run,
        not a "running" row for the reaper to wrongly fail later."""

        async def slow_raw(db, request, **kwargs):
            await asyncio.sleep(30)
            return _raw_response(content="never")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", slow_raw)

        events = []

        async def consume():
            async for event in agent_runtime.run_agent_stream(db_session, agent, "Hi"):
                events.append(event)

        task = asyncio.create_task(consume())
        try:
            for _ in range(100):
                if any(e.get("type") == "run_started" for e in events):
                    break
                await asyncio.sleep(0.05)
            assert any(e.get("type") == "run_started" for e in events), "run never started"
            run_id = next(e["run_id"] for e in events if e.get("type") == "run_started")
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

        run = await run_store.get_run(db_session, run_id)
        assert run["status"] == "cancelled"
        assert "disconnected" in (run.get("error_message") or "").lower()
        assert "agent_run_cancelled" in _event_names_for_run(db_session, run_id)


class TestParkedTelemetry:
    async def test_pause_records_telemetry_event(self, db_session, agent, monkeypatch):
        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                return _raw_response(tool_calls=[_tool_call("calculator", {"expression": "2+2"})])
            return _raw_response(content="Done, it is 4.")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        events = []
        async for event in agent_runtime.run_agent_stream(db_session, agent, "What is 2+2?"):
            events.append(event)
            if event["type"] == "tool_call_completed":
                run = await run_store.get_run(db_session, event["run_id"])
                run["pause_requested"] = True
                run_store.save_run(db_session, run)

        assert events[-1]["type"] == "run_paused"
        assert "agent_run_paused" in _event_names_for_run(db_session, events[0]["run_id"])

    async def test_cancel_flag_records_telemetry_event(self, db_session, agent, monkeypatch):
        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                return _raw_response(tool_calls=[_tool_call("calculator", {"expression": "2+2"})])
            return _raw_response(content="Done, it is 4.")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        events = []
        async for event in agent_runtime.run_agent_stream(db_session, agent, "What is 2+2?"):
            events.append(event)
            if event["type"] == "tool_call_completed":
                run = await run_store.get_run(db_session, event["run_id"])
                run["cancel_requested"] = True
                run_store.save_run(db_session, run)

        assert events[-1]["type"] == "run_failed"
        assert events[-1]["status"] == "cancelled"
        assert "agent_run_cancelled" in _event_names_for_run(db_session, events[0]["run_id"])

    async def test_approval_park_records_telemetry_event(self, db_session, agent, monkeypatch):
        agent["config"] = {"guardrails": {"approval_mode": "all"}}
        db_session.set(agent_service.AGENTS, agent["id"], agent)

        async def fake_raw(db, request, **kwargs):
            return _raw_response(tool_calls=[_tool_call("calculator", {"expression": "2+2"})])

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        result = await agent_runtime.run_agent(db_session, agent, "What is 2+2?")
        assert result["status"] == "awaiting_approval"
        run = await run_store.get_run(db_session, result["run_id"])
        assert run["status"] == "awaiting_approval"
        assert "agent_run_awaiting_approval" in _event_names_for_run(db_session, result["run_id"])


# ─── Cancel endpoints (M-P1-1, M-P1-2) ───────────────────────────


class TestCancelEndpoints:
    async def test_cancel_parked_agent_run_ends_it(self, client, auth_headers, api_setup, db_session):
        run = await _parked_run(db_session, api_setup["agent"])
        resp = await client.post(
            f"{_runs_url(api_setup)}/{run['id']}/cancel", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "cancelled"
        stored = await run_store.get_run(db_session, str(run["id"]))
        assert stored["status"] == "cancelled"
        assert "agent_run_cancelled" in _event_names_for_run(db_session, run["id"])

    async def test_cancel_paused_agent_run_ends_it(self, client, auth_headers, api_setup, db_session):
        run = await _parked_run(db_session, api_setup["agent"], status="paused")
        resp = await client.post(
            f"{_runs_url(api_setup)}/{run['id']}/cancel", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "cancelled"

    async def test_cancel_finished_agent_run_is_400(self, client, auth_headers, api_setup, db_session):
        run = await run_store.create_run(db_session, api_setup["agent"], "hello")
        run_store.finish_run(db_session, run, "completed", output="done")
        resp = await client.post(
            f"{_runs_url(api_setup)}/{run['id']}/cancel", headers=auth_headers
        )
        assert resp.status_code == 400, resp.text
        assert "already completed" in resp.text


# ─── Team + orchestrator cancel (M-P1-2) ─────────────────────────


@pytest.fixture
async def team_setup(db_session: FirestoreDB, ws: dict):
    async def make_agent(name, prompt):
        created = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(
                name=name,
                description=f"test agent {name}",
                system_prompt=prompt,
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
                temperature=0.2,
                max_tokens=256,
            ),
        )
        created["status"] = AgentStatus.ACTIVE.value
        db_session.set(agent_service.AGENTS, created["id"], created)
        return created

    supervisor = await make_agent("Coordinator", "You coordinate the team.")
    researcher = await make_agent("Researcher", "You research topics.")
    writer = await make_agent("Writer", "You write short briefs.")
    return {"ws": ws, "supervisor": supervisor, "researcher": researcher, "writer": writer}


def _teams_url(setup):
    return f"/api/v1/workspaces/{setup['ws']['id']}/teams"


def _orchestrators_url(setup):
    return f"/api/v1/workspaces/{setup['ws']['id']}/orchestrators"


async def _create_team(client, auth_headers, setup):
    resp = await client.post(
        _teams_url(setup),
        json={
            "name": "Brief Team",
            "supervisor_agent_id": setup["supervisor"]["id"],
            "members": [
                {"agent_id": setup["researcher"]["id"], "role": "researcher"},
                {"agent_id": setup["writer"]["id"], "role": "writer"},
            ],
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_orchestrator(client, auth_headers, setup, strategy="sequential", with_supervisor=True):
    body = {
        "name": "Fusion Flow",
        "strategy": strategy,
        "members": [
            {"agent_id": setup["researcher"]["id"], "role": "researcher"},
            {"agent_id": setup["writer"]["id"], "role": "writer"},
        ],
    }
    if with_supervisor:
        body["supervisor_agent_id"] = setup["supervisor"]["id"]
    resp = await client.post(_orchestrators_url(setup), json=body, headers=auth_headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _parked_team_run(db_session, setup, team):
    run = await run_store.create_run(
        db_session, setup["supervisor"], "Brief on fusion.",
        team_id=team["id"],
    )
    run["status"] = "awaiting_approval"
    run["pending_approval"] = {
        "tool": "calculator",
        "tool_call_id": "call-1",
        "args": {"expression": "1+1"},
        "remaining_calls": [],
        "requested_at": "2026-12-08T00:00:00Z",
        "reason": "write tool needs approval",
    }
    run_store.checkpoint_run(db_session, run, [
        {"role": "user", "content": "Brief on fusion."},
        {"role": "assistant", "content": "", "tool_calls": [{
            "id": "call-1", "type": "function",
            "function": {"name": "calculator", "arguments": json.dumps({"expression": "1+1"})},
        }]},
    ])
    run_store.save_run(db_session, run)
    return run


async def _parked_orchestrator_run(db_session, setup, orch):
    run = await run_store.create_run(
        db_session, setup["supervisor"], "Brief on fusion.",
        orchestrator_id=orch["id"],
    )
    run["status"] = "awaiting_approval"
    run["pending_approval"] = {
        "tool": "calculator",
        "tool_call_id": "call-1",
        "args": {"expression": "1+1"},
        "remaining_calls": [],
        "requested_at": "2026-12-08T00:00:00Z",
        "reason": "write tool needs approval",
    }
    run_store.checkpoint_run(db_session, run, [
        {"role": "user", "content": "Brief on fusion."},
        {"role": "assistant", "content": "", "tool_calls": [{
            "id": "call-1", "type": "function",
            "function": {"name": "calculator", "arguments": json.dumps({"expression": "1+1"})},
        }]},
    ])
    run_store.save_run(db_session, run)
    return run


class TestTeamOrchestratorCancel:
    async def test_cancel_team_parked_run(self, client, auth_headers, team_setup, db_session):
        team = await _create_team(client, auth_headers, team_setup)
        run = await _parked_team_run(db_session, team_setup, team)
        resp = await client.post(
            f"{_teams_url(team_setup)}/{team['id']}/runs/{run['id']}/cancel",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "cancelled"
        stored = await run_store.get_run(db_session, str(run["id"]))
        assert stored["status"] == "cancelled"

    async def test_cancel_team_unknown_run_is_404(self, client, auth_headers, team_setup):
        team = await _create_team(client, auth_headers, team_setup)
        resp = await client.post(
            f"{_teams_url(team_setup)}/{team['id']}/runs/00000000-0000-0000-0000-000000000000/cancel",
            headers=auth_headers,
        )
        assert resp.status_code == 404, resp.text

    async def test_cancel_team_finished_run_is_400(self, client, auth_headers, team_setup, db_session):
        team = await _create_team(client, auth_headers, team_setup)
        run = await run_store.create_run(
            db_session, team_setup["supervisor"], "Brief on fusion.",
            team_id=team["id"],
        )
        run_store.finish_run(db_session, run, "completed", output="done")
        resp = await client.post(
            f"{_teams_url(team_setup)}/{team['id']}/runs/{run['id']}/cancel",
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text

    async def test_cancel_orchestrator_parked_run(self, client, auth_headers, team_setup, db_session):
        orch = await _create_orchestrator(client, auth_headers, team_setup, strategy="sequential")
        run = await _parked_orchestrator_run(db_session, team_setup, orch)
        resp = await client.post(
            f"{_orchestrators_url(team_setup)}/{orch['id']}/runs/{run['id']}/cancel",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "cancelled"
        stored = await run_store.get_run(db_session, str(run["id"]))
        assert stored["status"] == "cancelled"

    async def test_cancel_orchestrator_unknown_run_is_404(self, client, auth_headers, team_setup):
        orch = await _create_orchestrator(client, auth_headers, team_setup, strategy="sequential")
        resp = await client.post(
            f"{_orchestrators_url(team_setup)}/{orch['id']}/runs/00000000-0000-0000-0000-000000000000/cancel",
            headers=auth_headers,
        )
        assert resp.status_code == 404, resp.text


# ─── Webhook events for parked runs (M-P1-7) ─────────────────────


class TestRunWebhooks:
    async def test_cancelled_run_webhook_is_run_cancelled(
        self, client, auth_headers, api_setup, db_session, monkeypatch
    ):
        outbound_webhooks.create_subscription(
            db_session, api_setup["ws"]["id"], HOOK_URL, ["run.cancelled"],
        )
        calls = []
        monkeypatch.setattr("httpx.AsyncClient", _fake_http_client(calls))

        run = await _parked_run(db_session, api_setup["agent"])
        resp = await client.post(
            f"{_runs_url(api_setup)}/{run['id']}/cancel", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        deliveries = db_session.query(DELIVERIES)
        assert any(d.get("event") == "run.cancelled" for d in deliveries)
        assert any(
            (d.get("payload") or {}).get("run_id") == str(run["id"]) for d in deliveries
        )

    async def test_stream_pause_notifies_run_paused(
        self, client, auth_headers, api_setup, db_session, monkeypatch
    ):
        outbound_webhooks.create_subscription(
            db_session, api_setup["ws"]["id"], HOOK_URL, ["run.paused"],
        )
        calls = []
        monkeypatch.setattr("httpx.AsyncClient", _fake_http_client(calls))

        seen = {"n": 0}

        async def fake_raw(db, request, **kwargs):
            seen["n"] += 1
            if seen["n"] == 1:
                run = kwargs.get("run")
                if run is not None:
                    run["pause_requested"] = True
                    run_store.save_run(db, run)
                return _raw_response(tool_calls=[_tool_call("calculator", {"expression": "2+2"})])
            return _raw_response(content="Done.")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        resp = await client.post(
            _runs_url(api_setup),
            json={"input": "What is 2+2?", "mode": "stream"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert "event: RunPaused" in resp.text
        deliveries = db_session.query(DELIVERIES)
        assert any(d.get("event") == "run.paused" for d in deliveries)

    async def test_notify_maps_status_to_event(self):
        assert outbound_webhooks.run_event_for_status("completed") == "run.completed"
        assert outbound_webhooks.run_event_for_status("failed") == "run.failed"
        assert outbound_webhooks.run_event_for_status("cancelled") == "run.cancelled"
        assert outbound_webhooks.run_event_for_status("paused") == "run.paused"
        assert outbound_webhooks.run_event_for_status("awaiting_approval") == "run.paused"
        assert outbound_webhooks.run_event_for_status("bogus") == "run.failed"


# ─── Workflow pause / cancel (M-P1-8) ────────────────────────────


async def _create_workflow(client, headers, ws_id):
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/workflows/", json={"name": "Test Workflow"}, headers=headers
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _running_execution(client, headers, ws_id, wf_id):
    await client.patch(
        f"/api/v1/workspaces/{ws_id}/workflows/{wf_id}",
        json={"status": "active"},
        headers=headers,
    )
    eid = (
        await client.post(
            f"/api/v1/workspaces/{ws_id}/workflows/{wf_id}/execute",
            json={},
            headers=headers,
        )
    ).json()["id"]
    base = f"/api/v1/workspaces/{ws_id}/workflows/{wf_id}/executions/{eid}"
    r = await client.post(f"{base}/start?auto_run=false", headers=headers)
    assert r.status_code == 200 and r.json()["status"] == "running", r.text
    return eid, base


class TestWorkflowPauseCancel:
    async def test_pause_emits_telemetry_and_webhook(
        self, client, auth_headers, ws, db_session, monkeypatch
    ):
        outbound_webhooks.create_subscription(
            db_session, ws["id"], HOOK_URL, ["run.paused"],
        )
        calls = []
        monkeypatch.setattr("httpx.AsyncClient", _fake_http_client(calls))

        wf = await _create_workflow(client, auth_headers, ws["id"])
        eid, base = await _running_execution(client, auth_headers, ws["id"], wf["id"])
        r = await client.post(f"{base}/pause", headers=auth_headers)
        assert r.status_code == 200 and r.json()["status"] == "paused", r.text

        events = [
            e for e in db_session.query(EVENTS)
            if e.get("execution_id") == eid
        ]
        assert any(e.get("event_name") == "workflow_execution_paused" for e in events)
        deliveries = db_session.query(DELIVERIES)
        assert any(d.get("event") == "run.paused" for d in deliveries)

    async def test_cancel_cancels_child_runs_and_emits(
        self, client, auth_headers, ws, db_session, agent, monkeypatch
    ):
        outbound_webhooks.create_subscription(
            db_session, ws["id"], HOOK_URL, ["run.cancelled"],
        )
        calls = []
        monkeypatch.setattr("httpx.AsyncClient", _fake_http_client(calls))

        wf = await _create_workflow(client, auth_headers, ws["id"])
        eid, base = await _running_execution(client, auth_headers, ws["id"], wf["id"])

        parked_child = await run_store.create_run(
            db_session, agent, "child task", parent_run_id=eid,
        )
        parked_child["status"] = "awaiting_approval"
        parked_child["pending_approval"] = {
            "tool": "calculator", "tool_call_id": "call-1",
            "args": {"expression": "1+1"}, "remaining_calls": [],
            "requested_at": "2026-12-08T00:00:00Z", "reason": "write tool needs approval",
        }
        run_store.save_run(db_session, parked_child)
        running_child = await run_store.create_run(
            db_session, agent, "child task", parent_run_id=eid,
        )
        running_child["status"] = "running"
        run_store.save_run(db_session, running_child)

        r = await client.post(f"{base}/cancel", headers=auth_headers)
        assert r.status_code == 200 and r.json()["status"] == "cancelled", r.text
        assert r.json()["total_tokens"] == 0
        assert r.json()["total_cost_usd"] == 0.0

        parked = await run_store.get_run(db_session, str(parked_child["id"]))
        assert parked["status"] == "cancelled"
        running = await run_store.get_run(db_session, str(running_child["id"]))
        assert running.get("cancel_requested") is True

        events = [
            e for e in db_session.query(EVENTS)
            if e.get("execution_id") == eid
        ]
        assert any(e.get("event_name") == "workflow_execution_cancelled" for e in events)
        deliveries = db_session.query(DELIVERIES)
        assert any(d.get("event") == "run.cancelled" for d in deliveries)


# ─── Reaper fan-out (M-P1-4) ─────────────────────────────────────


def _iso(minutes_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


class TestReaperFanOut:
    async def test_reaped_run_gets_telemetry_and_webhook(
        self, db_session, ws, agent, monkeypatch
    ):
        outbound_webhooks.create_subscription(
            db_session, ws["id"], HOOK_URL, ["run.failed"],
        )
        calls = []
        monkeypatch.setattr("httpx.AsyncClient", _fake_http_client(calls))

        stale = {
            "id": "exec-stale-mon",
            "agent_id": agent["id"],
            "agent_name": agent.get("name"),
            "workspace_id": ws["id"],
            "status": "running",
            "created_at": _iso(120),
            "started_at": _iso(30),
        }
        db_session.set(run_store.RUNS, stale["id"], stale)

        await _reap_orphaned_executions(db_session)

        reaped = db_session.get(run_store.RUNS, "exec-stale-mon")
        assert reaped["status"] == "failed"
        assert "agent_run_failed" in _event_names_for_run(db_session, "exec-stale-mon")
        deliveries = db_session.query(DELIVERIES)
        assert any(d.get("event") == "run.failed" for d in deliveries)

    async def test_reaped_workflow_gets_totals_telemetry_webhook(
        self, db_session, ws, monkeypatch
    ):
        outbound_webhooks.create_subscription(
            db_session, ws["id"], HOOK_URL, ["run.failed"],
        )
        calls = []
        monkeypatch.setattr("httpx.AsyncClient", _fake_http_client(calls))

        # Non-resumable orphan: the workflow row and the run snapshot
        # are both gone, so the reaper fails it (a resumable row is
        # requeued on the durable queue instead, covered in
        # test_run_queue.py) and the fan-out below must still happen.
        db_session.set(WORKFLOW_EXECUTIONS, "wf-exec-stale", {
            "id": "wf-exec-stale",
            "workflow_id": "wf-gone",
            "run_definition": {"workspace_id": ws["id"]},
            "status": "running",
            "created_at": _iso(120),
            "started_at": _iso(30),
        })

        await _reap_orphaned_executions(db_session)

        row = db_session.get(WORKFLOW_EXECUTIONS, "wf-exec-stale")
        assert row["status"] == "failed"
        assert row.get("total_tokens") == 0
        assert row.get("total_cost_usd") == 0.0
        events = [
            e for e in db_session.query(EVENTS)
            if e.get("execution_id") == "wf-exec-stale"
        ]
        assert any(e.get("event_name") == "workflow_execution_failed" for e in events)
        deliveries = db_session.query(DELIVERIES)
        assert any(d.get("event") == "run.failed" for d in deliveries)


# ─── Team envelope + orchestrator parked members (M-P1-6) ────────


class TestSupervisorEnvelope:
    async def test_team_envelope_reports_paused_honestly(
        self, client, auth_headers, team_setup, db_session, monkeypatch
    ):
        team = await _create_team(client, auth_headers, team_setup)

        async def fake_run_agent(db, supervisor, input_text, **kwargs):
            run = kwargs.get("existing_run") or {}
            return {
                "run_id": str(run.get("id") or "x"),
                "session_id": run.get("session_id"),
                "status": "paused",
                "output": None,
                "error": None,
                "tool_calls": [],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cost_usd": 0.0},
            }

        monkeypatch.setattr(agent_runtime, "run_agent", fake_run_agent)
        result = await supervisor_service.run_team(db_session, team, "Brief on fusion.")
        assert result["status"] == "paused"
        assert result["error"] is None


class TestOrchestratorParkedMember:
    async def test_sequential_stops_on_parked_member(self, db_session, agent, monkeypatch):
        run = await run_store.create_run(db_session, agent, "go")
        members = [
            {"agent_id": "agent-a", "agent_name": "A", "role": "first", "agent": agent},
            {"agent_id": "agent-b", "agent_name": "B", "role": "second", "agent": agent},
        ]
        calls = {"n": 0}

        async def fake_run_member(db, parent, orch, member, member_input, user_id, budget_overrides, trigger_source):
            calls["n"] += 1
            return {
                "run_id": f"child-{calls['n']}",
                "agent_id": member["agent_id"],
                "agent_name": member["agent_name"],
                "status": "awaiting_approval",
                "output": None,
                "error": None,
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cost_usd": 0.0},
                "role": member["role"],
            }

        monkeypatch.setattr(orchestrator_runner, "_run_member", fake_run_member)
        orch = {"id": "orch-1", "max_retries_per_member": 1}
        out, err, children, attempts, parked, _resume = await orchestrator_runner._run_sequential(
            db_session, run, orch, None, members, "go", None, None, None,
        )
        assert parked == "awaiting_approval"
        assert err is None
        assert attempts == 1
        assert len(children) == 1

    async def test_parallel_parks_on_parked_member(self, db_session, agent, monkeypatch):
        run = await run_store.create_run(db_session, agent, "go")
        members = [
            {"agent_id": "agent-a", "agent_name": "A", "role": "first", "agent": agent},
            {"agent_id": "agent-b", "agent_name": "B", "role": "second", "agent": agent},
        ]

        async def fake_run_member(db, parent, orch, member, member_input, user_id, budget_overrides, trigger_source):
            if member["agent_name"] == "A":
                return {
                    "run_id": "child-a", "agent_id": member["agent_id"],
                    "agent_name": "A", "status": "completed", "output": "A done",
                    "error": None,
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cost_usd": 0.0},
                    "role": member["role"],
                }
            return {
                "run_id": "child-b", "agent_id": member["agent_id"],
                "agent_name": "B", "status": "paused", "output": None,
                "error": None,
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cost_usd": 0.0},
                "role": member["role"],
            }

        monkeypatch.setattr(orchestrator_runner, "_run_member", fake_run_member)
        orch = {"id": "orch-1", "max_retries_per_member": 1}
        out, err, children, attempts, parked, _resume = await orchestrator_runner._run_parallel(
            db_session, run, orch, None, members, "go", None, None, None,
        )
        assert parked == "paused"
        assert len(children) == 2


# ─── GraphQL continue guard ───────────────────────────────────────


async def _gql(client: AsyncClient, query: str, headers: dict | None = None):
    resp = await client.post("/graphql", json={"query": query}, headers=headers or {})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _code(body: dict) -> str:
    assert body.get("errors"), body
    return body["errors"][0]["extensions"]["code"]


class TestGraphQLContinueGuard:
    async def test_continue_awaiting_approval_without_decision_is_bad_input(
        self, client, auth_headers, db_session, test_workspace
    ):
        from app.services import agent_service as _agent_service

        agent = await _create_agent_rest(client, auth_headers, test_workspace["id"])
        agent_row = await _agent_service.get_agent_by_id(db_session, agent["id"])
        run = await run_store.create_run(db_session, agent_row, "hello")
        run["status"] = "awaiting_approval"
        run["pending_approval"] = {
            "tool": "calculator", "tool_call_id": "call-1",
            "args": {"expression": "1+1"}, "remaining_calls": [],
            "requested_at": "2026-12-08T00:00:00Z", "reason": "write tool needs approval",
        }
        run_store.save_run(db_session, run)
        body = await _gql(
            client,
            f"""mutation {{
              continueRun(workspaceId: "{test_workspace['id']}", id: "{run['id']}",
                input: {{}}) {{
                runId status error
              }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_cancel_parked_run_via_graphql(
        self, client, auth_headers, db_session, test_workspace
    ):
        from app.services import agent_service as _agent_service

        agent = await _create_agent_rest(client, auth_headers, test_workspace["id"])
        agent_row = await _agent_service.get_agent_by_id(db_session, agent["id"])
        run = await run_store.create_run(db_session, agent_row, "hello")
        run["status"] = "awaiting_approval"
        run["pending_approval"] = {
            "tool": "calculator", "tool_call_id": "call-1",
            "args": {"expression": "1+1"}, "remaining_calls": [],
            "requested_at": "2026-12-08T00:00:00Z", "reason": "write tool needs approval",
        }
        run_store.save_run(db_session, run)
        body = await _gql(
            client,
            f"""mutation {{
              cancelRun(workspaceId: "{test_workspace['id']}", id: "{run['id']}") {{
                id status
              }}
            }}""",
            auth_headers,
        )
        assert "errors" not in body, body
        data = body["data"]
        assert data["cancelRun"]["status"] == "CANCELLED"


async def _create_agent_rest(client, headers, ws_id, name="Mut Agent"):
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/agents/",
        json={"name": name, "model_name": "gpt-4o"},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()
