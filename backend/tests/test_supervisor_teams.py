"""Tests for Phase 5 supervisor teams.

Uses the FastAPI test client with the fake Firestore + scripted MCP
gateway, so no real LLM call is made. The gateway script is consumed
in call order: supervisor raw calls (tools bound) interleave with
member plain calls (no tools), exactly as the supervisor loop runs
them.
"""

import json
from datetime import datetime, timezone

import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB
from app.core.enums import AgentStatus, LLMProvider
from app.schemas.agent import AgentCreate
from app.schemas.mcp import ChatCompletionResponse
from app.services import agent_runtime, agent_service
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
        WorkspaceCreate(name="Teams WS", description="supervisor team tests"),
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


def _install_gateway(monkeypatch, raw_script, plain_script):
    """Scripted gateway: raw calls pop from raw_script, plain from plain_script."""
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


class TestTeamValidation:
    async def test_create_team_happy_path(self, client, auth_headers, setup):
        team = await _create_team(client, auth_headers, setup)
        assert team["name"] == "Brief Team"
        assert team["routing_mode"] == "supervisor"
        assert team["max_handoffs"] == 10
        assert team["members"][0]["tool_name"] == "delegate_to_researcher"
        assert team["members"][1]["tool_name"] == "delegate_to_writer"

    async def test_supervisor_cannot_be_its_own_member(self, client, auth_headers, setup):
        resp = await client.post(
            _teams_url(setup),
            json={
                "name": "Loop Team",
                "supervisor_agent_id": setup["supervisor"]["id"],
                "members": [{"agent_id": setup["supervisor"]["id"], "role": "researcher"}],
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "cannot also be a member" in resp.text

    async def test_parallel_routing_refused(self, client, auth_headers, setup):
        resp = await client.post(
            _teams_url(setup),
            json={
                "name": "Parallel Team",
                "supervisor_agent_id": setup["supervisor"]["id"],
                "members": [{"agent_id": setup["researcher"]["id"], "role": "researcher"}],
                "routing_mode": "parallel",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "not implemented yet" in resp.text

    async def test_unknown_member_agent_refused(self, client, auth_headers, setup):
        resp = await client.post(
            _teams_url(setup),
            json={
                "name": "Ghost Team",
                "supervisor_agent_id": setup["supervisor"]["id"],
                "members": [{"agent_id": "00000000-0000-0000-0000-000000000000", "role": "researcher"}],
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "not found in this workspace" in resp.text

    async def test_member_without_role_refused(self, client, auth_headers, setup):
        resp = await client.post(
            _teams_url(setup),
            json={
                "name": "Roleless Team",
                "supervisor_agent_id": setup["supervisor"]["id"],
                "members": [{"agent_id": setup["researcher"]["id"], "role": "  "}],
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text

    async def test_list_and_get_team(self, client, auth_headers, setup):
        team = await _create_team(client, auth_headers, setup)
        listed = await client.get(_teams_url(setup), headers=auth_headers)
        assert listed.status_code == 200, listed.text
        assert listed.json()["total"] == 1
        got = await client.get(f"{_teams_url(setup)}/{team['id']}", headers=auth_headers)
        assert got.status_code == 200, got.text
        assert got.json()["id"] == team["id"]

    async def test_team_in_other_workspace_is_404(self, client, auth_headers, setup, db_session, test_user):
        from app.schemas.workspace import WorkspaceCreate
        from app.services import workspace_service

        other = await workspace_service.create_workspace(
            db_session,
            WorkspaceCreate(name="Other WS", description="other"),
            owner=test_user,
        )
        team = await _create_team(client, auth_headers, setup)
        resp = await client.get(
            f"/api/v1/workspaces/{other['id']}/teams/{team['id']}", headers=auth_headers
        )
        assert resp.status_code == 404, resp.text


class TestSupervisorRun:
    async def test_supervisor_delegates_to_both_members_and_synthesizes(
        self, client, auth_headers, setup, monkeypatch
    ):
        team = await _create_team(client, auth_headers, setup)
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
        )
        resp = await client.post(
            f"{_teams_url(setup)}/{team['id']}/runs",
            json={"input": "Write a short brief on fusion energy milestones."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        assert "ITER" in (body["output"] or "")
        assert body["handoffs"] == 2
        assert len(body["child_runs"]) == 2
        researcher_run, writer_run = body["child_runs"]
        assert researcher_run["agent_name"] == "Researcher"
        assert researcher_run["status"] == "completed"
        assert researcher_run["usage"]["total_tokens"] == 15
        assert researcher_run["usage"]["cost_usd"] == pytest.approx(0.0001)
        assert writer_run["agent_name"] == "Writer"
        assert writer_run["status"] == "completed"
        # Parent usage is supervisor-only; total includes the children.
        assert body["usage"]["total_tokens"] == 45
        assert body["total_usage"]["total_tokens"] == 75
        assert body["total_usage"]["cost_usd"] == pytest.approx(0.0005)

        # Parent trace links both child run ids with their own costs.
        trace = await client.get(
            f"{_teams_url(setup)}/{team['id']}/runs/{body['run_id']}", headers=auth_headers
        )
        assert trace.status_code == 200, trace.text
        trace_body = trace.json()
        assert trace_body["status"] == "completed"
        assert trace_body["child_run_ids"] == [researcher_run["run_id"], writer_run["run_id"]]
        assert trace_body["child_tokens"] == 30
        assert trace_body["child_cost_usd"] == pytest.approx(0.0002)
        assert [c["run_id"] for c in trace_body["child_runs"]] == trace_body["child_run_ids"]
        assert [s["kind"] for s in trace_body["steps"]] == [
            # T6: one loop, so each delegation leaves both the
            # handler's handoff step and the loop's tool step.
            "model", "handoff", "tool", "model", "handoff", "tool", "model",
        ]
        assert trace_body["steps"][1]["tool_name"] == "delegate_to_researcher"
        assert trace_body["child_runs"][0]["steps"][0]["kind"] == "model"

        # The child rows link back to the parent (checked on the trace
        # above via child_run_ids and the expanded child_runs).
        assert trace_body["child_runs"][0]["parent_run_id"] == body["run_id"]

    async def test_failing_member_fails_its_task_not_the_run(
        self, client, auth_headers, setup, monkeypatch
    ):
        team = await _create_team(client, auth_headers, setup)
        _install_gateway(
            monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_delegate("delegate_to_researcher", "Research fusion energy")]),
                _raw_response(content="Research failed, so here is a brief from general knowledge only."),
            ],
            plain_script=[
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
        assert "Research failed" in (body["output"] or "")
        assert len(body["child_runs"]) == 1
        assert body["child_runs"][0]["status"] == "failed"
        assert body["child_runs"][0]["agent_name"] == "Researcher"

    async def test_supervisor_retries_failed_member_once_then_succeeds(
        self, client, auth_headers, setup, monkeypatch
    ):
        team = await _create_team(client, auth_headers, setup)
        _install_gateway(
            monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_delegate("delegate_to_researcher", "Research fusion energy")]),
                _raw_response(tool_calls=[_delegate("delegate_to_researcher", "Research fusion energy again")]),
                _raw_response(content="Brief done after a retry."),
            ],
            plain_script=[
                _plain_response("\u26a0\ufe0f All providers unavailable for this request."),
                _plain_response("Fusion facts: ITER first plasma planned for the 2030s."),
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
        assert [c["status"] for c in body["child_runs"]] == ["failed", "completed"]

    async def test_supervisor_cannot_return_task_to_finished_member(
        self, client, auth_headers, setup, monkeypatch
    ):
        team = await _create_team(client, auth_headers, setup)
        _install_gateway(
            monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_delegate("delegate_to_researcher", "Research fusion energy")]),
                # Supervisor tries to send the same task back to the
                # researcher that already finished it.
                _raw_response(tool_calls=[_delegate("delegate_to_researcher", "Research it again")]),
                _raw_response(content="Done, using the first research."),
            ],
            plain_script=[
                _plain_response("Fusion facts: ITER first plasma planned for the 2030s."),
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
        # The second delegation never ran: only one child run exists.
        assert body["handoffs"] == 1
        assert len(body["child_runs"]) == 1

    async def test_handoff_cap_stops_delegation(self, client, auth_headers, setup, monkeypatch):
        team = await _create_team(client, auth_headers, setup)
        _install_gateway(
            monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_delegate("delegate_to_researcher", "Research part one")]),
                _raw_response(tool_calls=[_delegate("delegate_to_writer", "Write part one")]),
                _raw_response(content="Brief from the one part I got."),
            ],
            plain_script=[
                _plain_response("Part one facts."),
                _plain_response("Part one draft."),
            ],
        )
        resp = await client.post(
            f"{_teams_url(setup)}/{team['id']}/runs",
            json={"input": "Do a two-part brief.", "max_handoffs": 1},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        # Cap hit on the second delegation attempt: the supervisor gets
        # the cap error as a tool result and then finishes. The run
        # completes with one child, not a ping-pong.
        assert body["handoffs"] == 1
        assert len(body["child_runs"]) == 1


class TestWorkflowTeamNode:
    async def test_workflow_team_node_runs_team_as_one_node(
        self, db_session: FirestoreDB, setup, monkeypatch
    ):
        from app.core.enums import WorkflowStatus
        from app.schemas.workflow import WorkflowCreate

        # Build the team directly through the service (no HTTP client here).
        from app.services import agent_team_service, workflow_service
        from app.services.execution_engine import run_workflow_execution

        team = await agent_team_service.create_team(
            db_session,
            setup["ws"]["id"],
            "Brief Team",
            setup["supervisor"]["id"],
            [
                {"agent_id": setup["researcher"]["id"], "role": "researcher"},
                {"agent_id": setup["writer"]["id"], "role": "writer"},
            ],
        )
        _install_gateway(
            monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_delegate("delegate_to_researcher", "Research fusion")]),
                _raw_response(content="Team brief done."),
            ],
            plain_script=[
                _plain_response("Fusion facts."),
            ],
        )
        wf = await workflow_service.create_workflow(
            db_session,
            setup["ws"]["id"],
            WorkflowCreate(
                name="Team Pipeline",
                description="one team node",
                trigger_type="manual",
                dag_definition={
                    "nodes": [{"id": "t1", "type": "team", "name": "Brief Team"}],
                    "edges": [],
                },
            ),
        )
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)
        execution = await workflow_service.create_execution(
            db_session, wf, input_data={"message": "Write a fusion brief."}
        )
        execution = await workflow_service.start_execution(db_session, execution)
        await run_workflow_execution(db_session, execution["id"])
        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == "completed", done
        results = (done.get("output_data") or {}).get("results") or {}
        assert results["t1"]["response"] == "Team brief done."
        assert results["t1"]["child_runs"][0]["agent_name"] == "Researcher"


class TestTeamMemberNamesStayLive:
    async def test_rename_refreshes_member_name_and_delete_prunes(
        self, client, auth_headers, setup
    ):
        """Same deal as orchestrators: a renamed member shows its new
        name, a deleted member drops out of the list."""
        await _create_team(client, auth_headers, setup)
        resp = await client.patch(
            f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['researcher']['id']}",
            json={"name": "Deep Researcher"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        resp = await client.delete(
            f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['writer']['id']}",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["deleted"] is True
        assert resp.json()["affected_workflows"] == []
        resp = await client.get(_teams_url(setup), headers=auth_headers)
        assert resp.status_code == 200, resp.text
        rows = resp.json()["teams"]
        assert len(rows) == 1
        names = [m["agent_name"] for m in rows[0]["members"]]
        assert names == ["Deep Researcher"]
