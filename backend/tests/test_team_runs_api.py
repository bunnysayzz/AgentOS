"""Tests for the team runs API modes and dynamic team config.

Covers: POST .../teams/{id}/runs in background mode (202 + run_id,
completes with a linked trace), stream mode (SSE events ending in
RunCompleted), trigger_source recorded on team and child runs, and the
dynamic fix: renaming a member agent renames its delegate tool at run
time with no team edit.
"""

import asyncio
import json
from datetime import datetime, timezone

import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB
from app.core.enums import AgentStatus, LLMProvider, ToolAuthType, ToolType
from app.schemas.agent import AgentCreate
from app.schemas.mcp import ChatCompletionResponse
from app.schemas.tool import ToolCreate
from app.services import agent_runtime, agent_service, run_store, tool_service
from tests.gateway_fake import record_ledger_row


def _raw_response(content="", tool_calls=None, prompt=10, completion=5, cost=0.0001):
    return {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "message": {"role": "assistant", "content": content, "tool_calls": tool_calls or []},
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        "cost_usd": cost,
    }


def _plain_response(content, prompt=10, completion=5, cost=0.0001):
    return ChatCompletionResponse(
        id="chatcmpl-fake",
        model="llama-3.3-70b-versatile",
        provider=LLMProvider.GROQ,
        choices=[{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        usage={"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        cost_usd=cost,
        created=datetime.now(timezone.utc),
    )


def _delegate(tool_name, task):
    return {
        "id": f"call-{tool_name}", "type": "function",
        "function": {"name": tool_name, "arguments": json.dumps({"task": task})},
    }


@pytest.fixture
async def setup(client: AsyncClient, auth_headers: dict, db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    ws = await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Team Runs WS", description="team runs api tests"),
        owner=test_user,
    )

    async def make_agent(name, prompt):
        agent = await agent_service.create_agent(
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
        agent["status"] = AgentStatus.ACTIVE.value
        db_session.set(agent_service.AGENTS, agent["id"], agent)
        return agent

    supervisor = await make_agent("Coordinator", "You coordinate the team.")
    researcher = await make_agent("Researcher", "You research topics.")
    writer = await make_agent("Writer", "You write short briefs.")
    return {"ws": ws, "supervisor": supervisor, "researcher": researcher, "writer": writer}


def _teams_url(setup):
    return f"/api/v1/workspaces/{setup['ws']['id']}/teams"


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


def _install_gateway(monkeypatch, raw_script, plain_script):
    raw_calls = {"n": 0}
    plain_calls = {"n": 0}

    async def fake_raw(db, request, **kwargs):
        raw_calls["n"] += 1
        assert raw_calls["n"] <= len(raw_script), f"unexpected raw call {raw_calls['n']}"
        resp = raw_script[raw_calls["n"] - 1]
        record_ledger_row(db, request, resp, kwargs)
        return resp

    async def fake_plain(db, request, **kwargs):
        plain_calls["n"] += 1
        assert plain_calls["n"] <= len(plain_script), f"unexpected plain call {plain_calls['n']}"
        resp = plain_script[plain_calls["n"] - 1]
        record_ledger_row(db, request, resp, kwargs)
        return resp

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)
    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)


async def _wait_for_team_run(client, auth_headers, setup, team_id, run_id, timeout=10.0):
    deadline = asyncio.get_event_loop().time() + timeout
    while True:
        resp = await client.get(
            f"{_teams_url(setup)}/{team_id}/runs/{run_id}", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        if body.get("status") in ("completed", "failed", "cancelled"):
            return body
        if asyncio.get_event_loop().time() >= deadline:
            return body
        await asyncio.sleep(0.05)


class TestTeamRunModes:
    async def test_background_returns_202_and_completes(
        self, client, auth_headers, setup, monkeypatch
    ):
        team = await _create_team(client, auth_headers, setup)
        _install_gateway(
            monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_delegate("delegate_to_researcher", "Research fusion.")]),
                _raw_response(content="Brief done."),
            ],
            plain_script=[_plain_response("Fusion is hot.")],
        )
        resp = await client.post(
            f"{_teams_url(setup)}/{team['id']}/runs",
            json={"input": "Brief on fusion.", "mode": "background", "trigger_source": "api"},
            headers=auth_headers,
        )
        assert resp.status_code == 202, resp.text
        body = resp.json()
        assert body["status"] == "pending"
        assert body["run_id"]
        trace = await _wait_for_team_run(client, auth_headers, setup, team["id"], body["run_id"])
        assert trace["status"] == "completed", trace
        assert trace["output"] == "Brief done."
        assert trace["trigger_source"] == "api"
        assert len(trace["child_runs"]) == 1
        assert trace["child_runs"][0]["agent_name"] == "Researcher"
        assert trace["child_runs"][0]["trigger_source"] == "api"
        assert trace["child_runs"][0]["usage"]["total_tokens"] > 0

    async def test_stream_mode_emits_sse_and_completes(
        self, client, auth_headers, setup, monkeypatch
    ):
        team = await _create_team(client, auth_headers, setup)
        _install_gateway(
            monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_delegate("delegate_to_writer", "Write it.")]),
                _raw_response(content="Written."),
            ],
            plain_script=[_plain_response("Draft text.")],
        )
        async with client.stream(
            "POST",
            f"{_teams_url(setup)}/{team['id']}/runs",
            json={"input": "Write a note.", "mode": "stream"},
            headers=auth_headers,
        ) as resp:
            assert resp.status_code == 200, resp.text
            text = await resp.aread()
        body = text.decode()
        assert "event: RunStarted" in body
        assert "event: RunCompleted" in body
        assert "ToolCallCompleted" in body

    async def test_stream_reattach_replays_trace(
        self, client, auth_headers, setup, monkeypatch
    ):
        team = await _create_team(client, auth_headers, setup)
        _install_gateway(
            monkeypatch,
            raw_script=[_raw_response(content="Done, no delegation.")],
            plain_script=[],
        )
        resp = await client.post(
            f"{_teams_url(setup)}/{team['id']}/runs",
            json={"input": "Just answer.", "mode": "sync"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        run_id = resp.json()["run_id"]
        async with client.stream(
            "GET",
            f"{_teams_url(setup)}/{team['id']}/runs/{run_id}/stream",
            headers=auth_headers,
        ) as stream_resp:
            assert stream_resp.status_code == 200, stream_resp.text
            text = await stream_resp.aread()
        body = text.decode()
        assert "event: RunStarted" in body
        assert "event: RunCompleted" in body
        assert "Done, no delegation." in body

    async def test_sync_still_works_and_records_manual_by_default(
        self, client, auth_headers, setup, monkeypatch
    ):
        team = await _create_team(client, auth_headers, setup)
        _install_gateway(
            monkeypatch,
            raw_script=[_raw_response(content="Sync answer.")],
            plain_script=[],
        )
        resp = await client.post(
            f"{_teams_url(setup)}/{team['id']}/runs",
            json={"input": "Answer.", "mode": "sync"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "completed"
        trace = await client.get(
            f"{_teams_url(setup)}/{team['id']}/runs/{resp.json()['run_id']}",
            headers=auth_headers,
        )
        assert trace.json()["trigger_source"] == "manual"


async def _paused_team_run(db_session, setup, team):
    """A parent run parked at an approval gate, as the runtime leaves
    it: status awaiting_approval, a pending tool call, and a checkpoint
    holding the message list to resume from."""
    # The parked call is on the calculator, so the supervisor has it
    # bound: without the binding the resume treats the pending call as
    # an unknown tool (the reject decision is never applied) and the
    # resumed model call takes the plain path the gateway script below
    # does not cover, so the run fails instead of completing.
    calculator = await tool_service.create_tool(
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
        ),
        workspace_id=setup["ws"]["id"],
    )
    supervisor = dict(setup["supervisor"])
    supervisor["tool_ids"] = [calculator["id"]]
    db_session.set(agent_service.AGENTS, supervisor["id"], supervisor)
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


class TestTeamRunContinue:
    async def test_continue_without_decision_is_400(self, client, auth_headers, setup, db_session):
        team = await _create_team(client, auth_headers, setup)
        run = await _paused_team_run(db_session, setup, team)
        resp = await client.post(
            f"{_teams_url(setup)}/{team['id']}/runs/{run['id']}/continue",
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "approval decision" in resp.text

    async def test_continue_with_reject_resumes_and_completes(
        self, client, auth_headers, setup, db_session, monkeypatch
    ):
        team = await _create_team(client, auth_headers, setup)
        run = await _paused_team_run(db_session, setup, team)
        _install_gateway(
            monkeypatch,
            raw_script=[_raw_response(content="Resumed and done.")],
            plain_script=[],
        )
        resp = await client.post(
            f"{_teams_url(setup)}/{team['id']}/runs/{run['id']}/continue",
            json={"decision": "reject"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        assert body["output"] == "Resumed and done."

    async def test_continue_unknown_run_is_404(self, client, auth_headers, setup):
        team = await _create_team(client, auth_headers, setup)
        resp = await client.post(
            f"{_teams_url(setup)}/{team['id']}/runs/00000000-0000-0000-0000-000000000000/continue",
            json={"decision": "approve"},
            headers=auth_headers,
        )
        assert resp.status_code == 404, resp.text


class TestTeamDynamicConfig:
    async def test_renamed_member_agent_renames_delegate_tool_at_run_time(
        self, client, auth_headers, setup, db_session, monkeypatch
    ):
        team = await _create_team(client, auth_headers, setup)
        # Rename the researcher: the stored team row still says
        # delegate_to_researcher, but the run must use the new name.
        researcher = dict(setup["researcher"])
        researcher["name"] = "Deep Researcher"
        db_session.set(agent_service.AGENTS, researcher["id"], researcher)
        _install_gateway(
            monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_delegate("delegate_to_deep_researcher", "Research fusion.")]),
                _raw_response(content="Brief done."),
            ],
            plain_script=[_plain_response("Fusion is hot.")],
        )
        resp = await client.post(
            f"{_teams_url(setup)}/{team['id']}/runs",
            json={"input": "Brief on fusion.", "mode": "sync"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        assert body["child_runs"][0]["agent_name"] == "Deep Researcher"
        trace = await client.get(
            f"{_teams_url(setup)}/{team['id']}/runs/{body['run_id']}",
            headers=auth_headers,
        )
        handoffs = [s for s in trace.json()["steps"] if s["kind"] == "handoff"]
        assert handoffs and handoffs[0]["tool_name"] == "delegate_to_deep_researcher"
