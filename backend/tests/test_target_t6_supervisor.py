"""T6 interconnection tests: supervisor as delegate tools on run_agent_stream.

The supervisor has no model loop of its own anymore: its
``delegate_to_<member>`` tools are virtual tools handed to the one
ReAct loop, and ``run_team`` is a thin wrapper around it. These tests
prove the link: the rows a team run produces are the same parent and
child rows as before, with one loop in the codebase.
"""

import inspect
import json
from datetime import datetime, timezone

import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB
from app.models.agent import AgentStatus
from app.models.mcp import LLMProvider
from app.schemas.agent import AgentCreate
from app.schemas.mcp import ChatCompletionResponse
from app.services import agent_runtime, agent_service, run_store
from tests.gateway_fake import record_ledger_row


def _raw_response(content="", tool_calls=None, prompt=10, completion=5, cost=0.0001):
    return {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "message": {"role": "assistant", "content": content, "tool_calls": tool_calls or []},
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        "cost_usd": cost,
    }


def _plain_response(content, prompt=10, completion=5, cost=0.0001, model="llama-3.3-70b-versatile"):
    return ChatCompletionResponse(
        id="chatcmpl-fake",
        model=model,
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
        WorkspaceCreate(name="T6 WS", description="supervisor T6 tests"),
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
            "description": "research then write",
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


def _install_gateway(monkeypatch, raw_script, plain_script, raw_recorded=None):
    """Scripted gateway: raw calls pop from raw_script, plain from plain_script."""
    raw_calls = {"n": 0}
    plain_calls = {"n": 0}

    async def fake_raw(db, request, **kwargs):
        if raw_recorded is not None:
            raw_recorded.append(request)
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


def _request_text(request) -> str:
    return " ".join((m.content or "") for m in request.messages)


class TestT6SameRowsAsBefore:
    async def test_team_run_produces_same_parent_and_child_rows(
        self, client, auth_headers, setup, db_session, monkeypatch
    ):
        team = await _create_team(client, auth_headers, setup)
        raw_recorded: list = []
        _install_gateway(
            monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_delegate("delegate_to_researcher", "Research fusion energy milestones")]),
                _raw_response(tool_calls=[_delegate("delegate_to_writer", "Write a short brief from the research")]),
                _raw_response(content="Fusion brief: ITER first plasma is planned for the 2030s. Draft done."),
            ],
            plain_script=[
                _plain_response("Fusion facts: ITER first plasma planned for the 2030s."),
                _plain_response("Draft: fusion energy is making steady progress."),
            ],
            raw_recorded=raw_recorded,
        )
        resp = await client.post(
            f"{_teams_url(setup)}/{team['id']}/runs",
            json={"input": "Write a short brief on fusion energy milestones."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        assert body["handoffs"] == 2
        assert len(body["child_runs"]) == 2
        researcher_run, writer_run = body["child_runs"]
        assert researcher_run["agent_name"] == "Researcher"
        assert writer_run["agent_name"] == "Writer"

        # Supervisor usage is supervisor-only; total adds the children.
        assert body["usage"]["total_tokens"] == 45
        assert body["total_usage"]["total_tokens"] == 75
        assert body["total_usage"]["total_tokens"] == (
            body["usage"]["total_tokens"]
            + sum(c["usage"]["total_tokens"] for c in body["child_runs"])
        )
        assert body["total_usage"]["cost_usd"] == pytest.approx(
            body["usage"]["cost_usd"]
            + sum(c["usage"]["cost_usd"] for c in body["child_runs"])
        )

        # The supervisor instructions reach the model as their own
        # system message on the single loop, not folded into the
        # agent's own prompt.
        first_request = raw_recorded[0]
        system_texts = [m.content for m in first_request.messages if m.role == "system"]
        assert any("You are the supervisor of a team" in (t or "") for t in system_texts)

        # Parent row links both children, with summed child totals.
        trace = await client.get(
            f"{_teams_url(setup)}/{team['id']}/runs/{body['run_id']}", headers=auth_headers
        )
        assert trace.status_code == 200, trace.text
        trace_body = trace.json()
        assert trace_body["child_run_ids"] == [researcher_run["run_id"], writer_run["run_id"]]
        assert trace_body["child_tokens"] == 30
        assert trace_body["child_cost_usd"] == pytest.approx(0.0002)
        assert [c["run_id"] for c in trace_body["child_runs"]] == trace_body["child_run_ids"]

        # Each child row links back to the parent and carries the team id,
        # and the parent totals equal the sum of the children.
        children = []
        for child_id in trace_body["child_run_ids"]:
            child = await run_store.get_run(db_session, str(child_id))
            assert child is not None
            assert child["parent_run_id"] == body["run_id"]
            assert child["team_id"] == team["id"]
            children.append(child)
        assert sum(c.get("total_tokens") or 0 for c in children) == trace_body["child_tokens"]
        assert sum(c.get("cost_usd") or 0.0 for c in children) == pytest.approx(
            trace_body["child_cost_usd"]
        )


class TestT6FailingMember:
    async def test_failing_member_retried_once_then_reported_not_run_failed(
        self, client, auth_headers, setup, monkeypatch
    ):
        team = await _create_team(client, auth_headers, setup)
        _install_gateway(
            monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_delegate("delegate_to_researcher", "Research fusion energy")]),
                _raw_response(tool_calls=[_delegate("delegate_to_researcher", "Research fusion energy again")]),
                # Third try: the retry is spent, so the handler returns
                # the retry-exhausted error and no third child runs.
                _raw_response(tool_calls=[_delegate("delegate_to_researcher", "Research fusion energy a third time")]),
                _raw_response(content="Research failed twice, reporting it from general knowledge."),
            ],
            plain_script=[
                _plain_response("\u26a0\ufe0f All providers unavailable for this request."),
                _plain_response("\u26a0\ufe0f All providers unavailable for this request."),
            ],
        )
        resp = await client.post(
            f"{_teams_url(setup)}/{team['id']}/runs",
            json={"input": "Write a short brief on fusion energy."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        assert "reporting it" in (body["output"] or "")
        # One retry, then the guard stops it: two child runs, both failed.
        assert body["handoffs"] == 2
        assert [c["status"] for c in body["child_runs"]] == ["failed", "failed"]
        assert body["child_runs"][0]["agent_name"] == "Researcher"


class TestT6HandoffCap:
    async def test_handoff_cap_error_goes_back_to_the_model(
        self, client, auth_headers, setup, monkeypatch
    ):
        team = await _create_team(client, auth_headers, setup)
        raw_recorded: list = []
        _install_gateway(
            monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_delegate("delegate_to_researcher", "Research part one")]),
                _raw_response(tool_calls=[_delegate("delegate_to_writer", "Write part one")]),
                _raw_response(content="Brief from the one part I got."),
            ],
            plain_script=[
                _plain_response("Part one facts."),
            ],
            raw_recorded=raw_recorded,
        )
        resp = await client.post(
            f"{_teams_url(setup)}/{team['id']}/runs",
            json={"input": "Do a two-part brief.", "max_handoffs": 1},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        assert "one part" in (body["output"] or "")
        assert body["handoffs"] == 1
        assert len(body["child_runs"]) == 1
        # The second delegation never ran, and the supervisor saw the
        # cap error as a tool result before writing its final answer.
        assert len(raw_recorded) == 3
        assert "Handoff cap reached (1)" in _request_text(raw_recorded[2])


class TestT6OneLoop:
    def test_supervisor_module_has_no_own_model_loop(self):
        from app.services import supervisor_service

        source = inspect.getsource(supervisor_service)
        assert "_call_model" not in source
        assert "for _turn in range" not in source
        # The loop lives in agent_runtime, and the supervisor reaches
        # it through run_agent with virtual delegate tools.
        assert "agent_runtime.run_agent" in source
        assert "extra_tools" in source
        assert "async def run_agent_stream" in inspect.getsource(agent_runtime)


class TestT6MaxTurnsFallback:
    async def test_supervisor_out_of_turns_ends_with_stream_fallback(
        self, client, auth_headers, setup, db_session, monkeypatch
    ):
        # T6 drops the old last no-tools synthesis call: a supervisor
        # that burns all its turns ends on the single loop's fallback.
        supervisor = dict(setup["supervisor"])
        supervisor["config"] = {"max_turns": 2}
        db_session.set(agent_service.AGENTS, supervisor["id"], supervisor)
        team = await _create_team(client, auth_headers, setup)
        _install_gateway(
            monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_delegate("delegate_to_researcher", "Research fusion")]),
                _raw_response(tool_calls=[_delegate("delegate_to_writer", "Write the brief")]),
            ],
            plain_script=[
                _plain_response("Fusion facts."),
                _plain_response("Draft done."),
            ],
        )
        resp = await client.post(
            f"{_teams_url(setup)}/{team['id']}/runs",
            json={"input": "Write a short brief on fusion energy."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        assert body["handoffs"] == 2
        assert len(body["child_runs"]) == 2
        assert body["output"] == "(Agent reached the max turns without a final answer)"
