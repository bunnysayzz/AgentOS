"""Tests for orchestrators (supervisor / sequential / parallel).

Uses the FastAPI test client with the fake Firestore + scripted MCP
gateway, so no real LLM call is made. The gateway script is consumed
in call order: supervisor raw calls (tools bound) interleave with
member plain calls (no tools), exactly as the runs go.

An Orchestrator is NOT a renamed Team: a Team refuses sequential and
parallel, an Orchestrator runs all three for real. These tests prove
each strategy end to end, including the cross-feature links: the
second sequential member's input contains the first member's output,
Telemetry totals equal the trace total_usage, and the Dashboard run
count includes the orchestrator run.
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
from app.services.mcp_service import MCPError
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
        WorkspaceCreate(name="Orchestrator WS", description="orchestrator tests"),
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


def _orchestrators_url(setup):
    return f"/api/v1/workspaces/{setup['ws']['id']}/orchestrators"


async def _create_orchestrator(client, auth_headers, setup, strategy="supervisor", with_supervisor=True, members=None):
    body = {
        "name": "Fusion Flow",
        "description": "research then write",
        "strategy": strategy,
        "members": members if members is not None else [
            {"agent_id": setup["researcher"]["id"], "role": "researcher"},
            {"agent_id": setup["writer"]["id"], "role": "writer"},
        ],
    }
    if with_supervisor:
        body["supervisor_agent_id"] = setup["supervisor"]["id"]
    resp = await client.post(_orchestrators_url(setup), json=body, headers=auth_headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _install_gateway(monkeypatch, raw_script, plain_script, recorded=None):
    """Scripted gateway: raw calls pop from raw_script, plain from plain_script.

    When ``recorded`` is given, every plain request is appended to it
    first, so a test can assert what a member was actually asked.
    A script entry that is an exception is raised instead of
    returned, so a test can make a member fail with a genuine error
    (a failed model call) rather than a scripted error reply.
    """
    raw_calls = {"n": 0}
    plain_calls = {"n": 0}

    async def fake_raw(db, request, **kwargs):
        raw_calls["n"] += 1
        assert raw_calls["n"] <= len(raw_script), f"unexpected raw call {raw_calls['n']}"
        resp = raw_script[raw_calls["n"] - 1]
        if isinstance(resp, BaseException):
            raise resp
        record_ledger_row(db, request, resp, kwargs)
        return resp

    async def fake_plain(db, request, **kwargs):
        if recorded is not None:
            recorded.append(request)
        plain_calls["n"] += 1
        assert plain_calls["n"] <= len(plain_script), f"unexpected plain call {plain_calls['n']}"
        resp = plain_script[plain_calls["n"] - 1]
        if isinstance(resp, BaseException):
            raise resp
        record_ledger_row(db, request, resp, kwargs)
        return resp

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)
    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)


def _install_role_gateway(monkeypatch, responses_by_role, recorded=None, synthesis_response=None):
    """Order-proof gateway: replies by the role in the member task.

    ``responses_by_role`` maps a role substring (e.g. "researcher") to
    a list of plain responses, consumed in order per role. Use it for
    parallel runs, where the gateway call order between members is not
    something a test should depend on. ``synthesis_response`` answers
    the supervisor synthesis call, which carries no role.
    """
    counts: dict[str, int] = {}

    async def fake_raw(db, request, **kwargs):
        raise AssertionError("unexpected raw call: this run needs no tool-bound call")

    async def fake_plain(db, request, **kwargs):
        if recorded is not None:
            recorded.append(request)
        text = " ".join((m.content or "") for m in request.messages)
        if synthesis_response is not None and "Synthesize these member results" in text:
            record_ledger_row(db, request, synthesis_response, kwargs)
            return synthesis_response
        for role, script in responses_by_role.items():
            if f"role: {role}" in text:
                n = counts.get(role, 0)
                assert n < len(script), f"unexpected plain call for role {role}"
                counts[role] = n + 1
                record_ledger_row(db, request, script[n], kwargs)
                return script[n]
        raise AssertionError(f"no scripted response for request: {text[:200]}")

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)
    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)


def _request_text(request) -> str:
    return " ".join((m.content or "") for m in request.messages)


async def _fake_tool_loader(db, agent):
    """One dummy tool, so the agent takes the raw (tool-bound) gateway path."""
    return [{
        "id": "dummy-tool",
        "slug": "dummy_tool",
        "name": "Dummy Tool",
        "description": "test tool",
        "schema_definition": {},
    }]


async def _make_member(db_session, ws_id, name):
    """Create an active member agent, mirroring the setup fixture."""
    agent = await agent_service.create_agent(
        db_session,
        ws_id,
        AgentCreate(
            name=name,
            description=f"test agent {name}",
            system_prompt=f"You are {name}.",
            model_provider="groq",
            model_name="llama-3.3-70b-versatile",
            temperature=0.2,
            max_tokens=256,
        ),
    )
    agent["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, agent["id"], agent)
    return agent


class TestOrchestratorValidation:
    async def test_create_happy_path_per_strategy(self, client, auth_headers, setup):
        for strategy, with_supervisor in (
            ("supervisor", True),
            ("sequential", False),
            ("parallel", False),
        ):
            orch = await _create_orchestrator(
                client, auth_headers, setup, strategy=strategy, with_supervisor=with_supervisor
            )
            assert orch["name"] == "Fusion Flow"
            assert orch["strategy"] == strategy
            assert orch["max_handoffs"] == 10
            assert orch["members"][0]["tool_name"] == "delegate_to_researcher"
            assert orch["members"][1]["tool_name"] == "delegate_to_writer"
            if with_supervisor:
                assert orch["supervisor_agent_id"] == setup["supervisor"]["id"]
            else:
                assert orch["supervisor_agent_id"] is None

    async def test_bad_strategy_refused(self, client, auth_headers, setup):
        resp = await client.post(
            _orchestrators_url(setup),
            json={
                "name": "Swarm Flow",
                "strategy": "swarm",
                "supervisor_agent_id": setup["supervisor"]["id"],
                "members": [{"agent_id": setup["researcher"]["id"], "role": "researcher"}],
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "not supported" in resp.text

    async def test_supervisor_strategy_without_supervisor_refused(self, client, auth_headers, setup):
        resp = await client.post(
            _orchestrators_url(setup),
            json={
                "name": "Headless Flow",
                "strategy": "supervisor",
                "members": [{"agent_id": setup["researcher"]["id"], "role": "researcher"}],
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "needs a supervisor agent" in resp.text

    async def test_supervisor_cannot_be_its_own_member(self, client, auth_headers, setup):
        resp = await client.post(
            _orchestrators_url(setup),
            json={
                "name": "Loop Flow",
                "strategy": "supervisor",
                "supervisor_agent_id": setup["supervisor"]["id"],
                "members": [{"agent_id": setup["supervisor"]["id"], "role": "researcher"}],
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "cannot also be a member" in resp.text

    async def test_unknown_member_agent_refused(self, client, auth_headers, setup):
        resp = await client.post(
            _orchestrators_url(setup),
            json={
                "name": "Ghost Flow",
                "strategy": "sequential",
                "members": [{"agent_id": "00000000-0000-0000-0000-000000000000", "role": "researcher"}],
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "not found in this workspace" in resp.text

    async def test_duplicate_member_refused(self, client, auth_headers, setup):
        resp = await client.post(
            _orchestrators_url(setup),
            json={
                "name": "Twice Flow",
                "strategy": "parallel",
                "members": [
                    {"agent_id": setup["researcher"]["id"], "role": "researcher"},
                    {"agent_id": setup["researcher"]["id"], "role": "writer"},
                ],
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "listed twice" in resp.text

    async def test_member_order_stored(self, client, auth_headers, setup):
        orch = await _create_orchestrator(
            client, auth_headers, setup, strategy="sequential", with_supervisor=False,
            members=[
                {"agent_id": setup["writer"]["id"], "role": "writer"},
                {"agent_id": setup["researcher"]["id"], "role": "researcher"},
            ],
        )
        assert orch["members"][0]["agent_id"] == setup["writer"]["id"]
        assert orch["members"][0]["order"] == 0
        assert orch["members"][1]["agent_id"] == setup["researcher"]["id"]
        assert orch["members"][1]["order"] == 1

    async def test_list_get_update_delete(self, client, auth_headers, setup):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="parallel", with_supervisor=False)
        listed = await client.get(_orchestrators_url(setup), headers=auth_headers)
        assert listed.status_code == 200, listed.text
        assert listed.json()["total"] == 1
        got = await client.get(f"{_orchestrators_url(setup)}/{orch['id']}", headers=auth_headers)
        assert got.status_code == 200, got.text
        assert got.json()["id"] == orch["id"]
        updated = await client.patch(
            f"{_orchestrators_url(setup)}/{orch['id']}",
            json={"strategy": "sequential", "name": "Renamed Flow"},
            headers=auth_headers,
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["strategy"] == "sequential"
        assert updated.json()["name"] == "Renamed Flow"
        bad = await client.patch(
            f"{_orchestrators_url(setup)}/{orch['id']}",
            json={"strategy": "swarm"},
            headers=auth_headers,
        )
        assert bad.status_code == 400, bad.text
        deleted = await client.delete(f"{_orchestrators_url(setup)}/{orch['id']}", headers=auth_headers)
        assert deleted.status_code == 200, deleted.text
        gone = await client.get(f"{_orchestrators_url(setup)}/{orch['id']}", headers=auth_headers)
        assert gone.status_code == 404, gone.text

    async def test_orchestrator_in_other_workspace_is_404(self, client, auth_headers, setup, db_session, test_user):
        from app.schemas.workspace import WorkspaceCreate
        from app.services import workspace_service

        other = await workspace_service.create_workspace(
            db_session,
            WorkspaceCreate(name="Other WS", description="other"),
            owner=test_user,
        )
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="sequential", with_supervisor=False)
        resp = await client.get(
            f"/api/v1/workspaces/{other['id']}/orchestrators/{orch['id']}", headers=auth_headers
        )
        assert resp.status_code == 404, resp.text


class TestSupervisorStrategy:
    async def test_supervisor_delegates_to_both_members_and_synthesizes(
        self, client, auth_headers, setup, monkeypatch
    ):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="supervisor")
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
            f"{_orchestrators_url(setup)}/{orch['id']}/runs",
            json={"input": "Write a short brief on fusion energy milestones."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        assert body["strategy"] == "supervisor"
        assert "ITER" in (body["output"] or "")
        assert body["orchestrator_id"] == orch["id"]
        assert body["handoffs"] == 2
        assert len(body["child_runs"]) == 2
        researcher_run, writer_run = body["child_runs"]
        assert researcher_run["agent_name"] == "Researcher"
        assert researcher_run["usage"]["total_tokens"] == 15
        assert writer_run["agent_name"] == "Writer"
        assert body["usage"]["total_tokens"] == 45
        assert body["total_usage"]["total_tokens"] == 75
        assert body["total_usage"]["cost_usd"] == pytest.approx(0.0005)

        trace = await client.get(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs/{body['run_id']}", headers=auth_headers
        )
        assert trace.status_code == 200, trace.text
        trace_body = trace.json()
        assert trace_body["status"] == "completed"
        assert trace_body["orchestrator_id"] == orch["id"]
        assert trace_body["child_run_ids"] == [researcher_run["run_id"], writer_run["run_id"]]
        assert trace_body["child_tokens"] == 30
        assert trace_body["child_cost_usd"] == pytest.approx(0.0002)
        assert [c["run_id"] for c in trace_body["child_runs"]] == trace_body["child_run_ids"]
        assert [s["kind"] for s in trace_body["steps"]] == [
            # T6: one loop, so each delegation leaves both the
            # handler's handoff step and the loop's tool step.
            "model", "handoff", "tool", "model", "handoff", "tool", "model",
        ]
        assert trace_body["child_runs"][0]["parent_run_id"] == body["run_id"]

    async def test_supervisor_failing_member_fails_its_task_not_the_run(
        self, client, auth_headers, setup, monkeypatch
    ):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="supervisor")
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
            f"{_orchestrators_url(setup)}/{orch['id']}/runs",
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


class TestSequentialStrategy:
    async def test_sequential_runs_in_order_second_member_sees_first_output(
        self, client, auth_headers, setup, monkeypatch
    ):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="sequential", with_supervisor=False)
        recorded: list = []
        _install_gateway(
            monkeypatch,
            raw_script=[],
            plain_script=[
                _plain_response("Fusion facts: ITER first plasma planned for the 2030s."),
                _plain_response("Draft: fusion energy is making steady progress."),
            ],
            recorded=recorded,
        )
        resp = await client.post(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs",
            json={"input": "Research fusion energy, then write a short brief."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        assert body["strategy"] == "sequential"
        assert body["output"] == "Draft: fusion energy is making steady progress."
        assert [c["agent_name"] for c in body["child_runs"]] == ["Researcher", "Writer"]
        assert body["total_usage"]["total_tokens"] == 30

        # The link, proven on what the gateway actually received: the
        # writer's input contains the researcher's output, and the
        # researcher's input contains only the original request.
        assert len(recorded) == 2
        assert "ITER first plasma" not in _request_text(recorded[0])
        assert "ITER first plasma" in _request_text(recorded[1])
        assert "Research fusion energy" in _request_text(recorded[1])

    async def test_sequential_with_supervisor_synthesizes(
        self, client, auth_headers, setup, monkeypatch
    ):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="sequential", with_supervisor=True)
        _install_gateway(
            monkeypatch,
            raw_script=[],
            plain_script=[
                _plain_response("Fusion facts: ITER first plasma planned for the 2030s."),
                _plain_response("Draft: fusion energy is making steady progress."),
                _plain_response("Synthesized brief: ITER first plasma is planned for the 2030s."),
            ],
        )
        resp = await client.post(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs",
            json={"input": "Research fusion energy, then write a short brief."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        assert body["output"] == "Synthesized brief: ITER first plasma is planned for the 2030s."
        assert [c["agent_name"] for c in body["child_runs"]] == ["Researcher", "Writer", "Coordinator"]
        assert body["child_runs"][2]["role"] == "supervisor"
        assert body["total_usage"]["total_tokens"] == 45

    async def test_sequential_failed_member_retried_then_succeeds(
        self, client, auth_headers, setup, monkeypatch
    ):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="sequential", with_supervisor=False)
        _install_gateway(
            monkeypatch,
            raw_script=[],
            plain_script=[
                # A genuine member failure (the model call itself
                # blew up), not a provider outage: only that kind
                # is worth one retry.
                RuntimeError("model blew up"),
                _plain_response("Fusion facts: ITER first plasma planned for the 2030s."),
                _plain_response("Draft: fusion energy is making steady progress."),
            ],
        )
        resp = await client.post(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs",
            json={"input": "Research fusion energy, then write a short brief."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        # The retry is a second child run for the same member.
        assert [c["status"] for c in body["child_runs"]] == ["failed", "completed", "completed"]
        assert [c["agent_name"] for c in body["child_runs"]] == ["Researcher", "Researcher", "Writer"]

    async def test_sequential_failed_member_note_passed_downstream(
        self, client, auth_headers, setup, monkeypatch
    ):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="sequential", with_supervisor=False)
        recorded: list = []
        _install_gateway(
            monkeypatch,
            raw_script=[],
            plain_script=[
                _plain_response("\u26a0\ufe0f All providers unavailable for this request."),
                _plain_response("Draft from general knowledge only."),
            ],
            recorded=recorded,
        )
        resp = await client.post(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs",
            json={"input": "Research fusion energy, then write a short brief."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        assert body["output"] == "Draft from general knowledge only."
        # The researcher failed once and was not retried: a provider
        # outage is not a retryable failure. The writer still ran.
        assert [c["status"] for c in body["child_runs"]] == ["failed", "completed"]
        # The writer was told the research failed, and still ran.
        assert "failed" in _request_text(recorded[1]).lower()
        assert "Research fusion energy" in _request_text(recorded[1])


class TestParallelStrategy:
    async def test_parallel_runs_all_members_and_joins(
        self, client, auth_headers, setup, monkeypatch
    ):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="parallel", with_supervisor=False)
        _install_role_gateway(monkeypatch, {
            "researcher": [_plain_response("Fusion facts: ITER first plasma planned for the 2030s.")],
            "writer": [_plain_response("Draft: fusion energy is making steady progress.")],
        })
        resp = await client.post(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs",
            json={"input": "Give me fusion energy facts and a short draft."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        assert body["strategy"] == "parallel"
        assert "## Researcher" in (body["output"] or "")
        assert "## Writer" in (body["output"] or "")
        assert "ITER first plasma" in (body["output"] or "")
        assert "making steady progress" in (body["output"] or "")
        assert len(body["child_runs"]) == 2
        assert body["total_usage"]["total_tokens"] == 30
        assert body["total_usage"]["cost_usd"] == pytest.approx(0.0002)

    async def test_parallel_with_supervisor_synthesizes(
        self, client, auth_headers, setup, monkeypatch
    ):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="parallel", with_supervisor=True)
        _install_role_gateway(monkeypatch, {
            "researcher": [_plain_response("Fusion facts: ITER first plasma planned for the 2030s.")],
            "writer": [_plain_response("Draft: fusion energy is making steady progress.")],
        }, synthesis_response=_plain_response(
            "Synthesized brief: ITER first plasma is planned for the 2030s."
        ))
        resp = await client.post(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs",
            json={"input": "Give me fusion energy facts and a short draft."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        assert body["output"] == "Synthesized brief: ITER first plasma is planned for the 2030s."
        assert [c["agent_name"] for c in body["child_runs"]] == ["Researcher", "Writer", "Coordinator"]
        assert body["child_runs"][2]["role"] == "supervisor"
        assert body["total_usage"]["total_tokens"] == 45

    async def test_parallel_failed_member_synthesizes_from_the_rest(
        self, client, auth_headers, setup, monkeypatch
    ):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="parallel", with_supervisor=True)
        _install_role_gateway(monkeypatch, {
            # The researcher fails once (a provider outage is not
            # retried), the writer succeeds, and the synthesis runs
            # on what is left.
            "researcher": [
                _plain_response("\u26a0\ufe0f All providers unavailable for this request."),
            ],
            "writer": [_plain_response("Draft: fusion energy is making steady progress.")],
        }, synthesis_response=_plain_response(
            "Brief from the writer only: fusion energy is making steady progress."
        ))
        resp = await client.post(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs",
            json={"input": "Give me fusion energy facts and a short draft."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        assert "writer only" in (body["output"] or "")
        # First pass in member order, then the synthesis.
        assert [c["status"] for c in body["child_runs"]] == [
            "failed", "completed", "completed",
        ]
        assert [c["agent_name"] for c in body["child_runs"]] == [
            "Researcher", "Writer", "Coordinator",
        ]


class TestNumbersAgree:
    async def test_telemetry_and_dashboard_agree_with_trace(
        self, client, auth_headers, setup, monkeypatch, db_session
    ):
        from app.services import telemetry_service

        orch = await _create_orchestrator(client, auth_headers, setup, strategy="parallel", with_supervisor=False)
        _install_role_gateway(monkeypatch, {
            "researcher": [_plain_response("Fusion facts: ITER first plasma planned for the 2030s.")],
            "writer": [_plain_response("Draft: fusion energy is making steady progress.")],
        })
        resp = await client.post(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs",
            json={"input": "Give me fusion energy facts and a short draft."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        run_id = body["run_id"]
        child_ids = [c["run_id"] for c in body["child_runs"]]

        trace = await client.get(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs/{run_id}", headers=auth_headers
        )
        assert trace.status_code == 200, trace.text
        trace_body = trace.json()
        trace_total = trace_body["usage"]["total_tokens"] + trace_body["child_tokens"]
        trace_cost = round(trace_body["usage"]["cost_usd"] + trace_body["child_cost_usd"], 6)
        assert trace_total == body["total_usage"]["total_tokens"]
        assert trace_cost == pytest.approx(body["total_usage"]["cost_usd"])

        # One telemetry event per run in the trace (1 parent + N child),
        # and their costs sum to the trace total.
        events, _ = await telemetry_service.list_events(
            db_session, str(setup["ws"]["id"]), event_type="execution"
        )
        ours = [e for e in events if str(e.get("execution_id") or "") in {run_id, *child_ids}]
        assert len(ours) == 1 + len(child_ids), ours
        # The parent event already includes its members' spend
        # (includes_child_spend), so a plain sum counts the children
        # twice. The dashboard sums with the same dedup rule; the
        # test must too.
        assert telemetry_service._deduped_event_cost(ours) == pytest.approx(trace_cost)

        # The Dashboard run count includes the orchestrator run rows.
        stats = await client.get(
            f"/api/v1/dashboard/stats?workspace_id={setup['ws']['id']}", headers=auth_headers
        )
        assert stats.status_code == 200, stats.text
        assert stats.json()["workspace"]["run_count"] == 1 + len(child_ids)


class TestMemberNamesStayLive:
    async def test_rename_refreshes_member_name_on_list(
        self, client, auth_headers, setup
    ):
        """A renamed member agent shows its new name in the list: the
        stored agent_name snapshot is refreshed on read."""
        orch = await _create_orchestrator(client, auth_headers, setup)
        resp = await client.patch(
            f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['researcher']['id']}",
            json={"name": "Deep Researcher"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        resp = await client.get(_orchestrators_url(setup), headers=auth_headers)
        assert resp.status_code == 200, resp.text
        rows = resp.json()["orchestrators"]
        assert len(rows) == 1
        names = [m["agent_name"] for m in rows[0]["members"]]
        assert "Deep Researcher" in names
        assert "Researcher" not in names

    async def test_delete_keeps_member_as_deleted_placeholder(
        self, client, auth_headers, setup
    ):
        """Deleting a member agent keeps it in the member list as a
        deleted placeholder: the card keeps showing its stored name,
        and the stored strategy is untouched."""
        orch = await _create_orchestrator(client, auth_headers, setup)
        resp = await client.delete(
            f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['writer']['id']}",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        resp = await client.get(_orchestrators_url(setup), headers=auth_headers)
        assert resp.status_code == 200, resp.text
        rows = resp.json()["orchestrators"]
        assert len(rows) == 1
        assert rows[0]["strategy"] == "supervisor"
        members = rows[0]["members"]
        assert [m["agent_id"] for m in members] == [
            setup["researcher"]["id"],
            setup["writer"]["id"],
        ]
        writer = next(m for m in members if m["agent_id"] == setup["writer"]["id"])
        assert writer["agent_name"] == "Writer"
        assert writer["deleted"] is True
        researcher = next(m for m in members if m["agent_id"] == setup["researcher"]["id"])
        assert researcher.get("deleted") is not True

    async def test_delete_keeps_supervisor_slot_and_strategy(
        self, client, auth_headers, setup
    ):
        """Deleting the supervisor agent keeps its id and stored name
        on the card, flagged deleted, and the strategy stays
        supervisor: deleting members never rewrites the strategy."""
        orch = await _create_orchestrator(client, auth_headers, setup)
        resp = await client.delete(
            f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['supervisor']['id']}",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        resp = await client.get(_orchestrators_url(setup), headers=auth_headers)
        assert resp.status_code == 200, resp.text
        rows = resp.json()["orchestrators"]
        assert len(rows) == 1
        assert rows[0]["strategy"] == "supervisor"
        assert rows[0]["supervisor_agent_id"] == setup["supervisor"]["id"]
        assert rows[0]["supervisor_agent_name"] == "Coordinator"
        assert rows[0]["supervisor_deleted"] is True
        assert len(rows[0]["members"]) == 2


class TestRetryOnlyOnGenuineFailure:
    """A provider outage is not a member failure: the member never
    ran, and an immediate retry hits the same dead gateway. Each
    member is delegated exactly once per run in that case (7 members,
    7 handoffs, not 14); only a genuine failure is retried."""

    async def test_sequential_provider_outage_delegates_each_member_once(
        self, client, auth_headers, setup, monkeypatch
    ):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="sequential", with_supervisor=False)
        _install_gateway(
            monkeypatch,
            raw_script=[],
            plain_script=[
                _plain_response("\u26a0\ufe0f All providers unavailable for this request."),
                _plain_response("\u26a0\ufe0f All providers unavailable for this request."),
            ],
        )
        resp = await client.post(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs",
            json={"input": "Research fusion energy, then write a short brief."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "failed", body
        assert body["error"].startswith("all members failed; first failure:"), body
        assert body["handoffs"] == 2, body
        assert [c["agent_name"] for c in body["child_runs"]] == ["Researcher", "Writer"]
        assert [c["status"] for c in body["child_runs"]] == ["failed", "failed"]

    async def test_parallel_provider_outage_delegates_each_member_once(
        self, client, auth_headers, setup, monkeypatch
    ):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="parallel", with_supervisor=False)
        _install_role_gateway(monkeypatch, {
            "researcher": [_plain_response("\u26a0\ufe0f All providers unavailable for this request.")],
            "writer": [_plain_response("\u26a0\ufe0f All providers unavailable for this request.")],
        })
        resp = await client.post(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs",
            json={"input": "Give me fusion energy facts and a short draft."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "failed", body
        assert body["error"].startswith("all members failed; first failure:"), body
        assert body["handoffs"] == 2, body
        assert len(body["child_runs"]) == 2
        assert {c["agent_name"] for c in body["child_runs"]} == {"Researcher", "Writer"}
        assert {c["status"] for c in body["child_runs"]} == {"failed"}

    async def test_sequential_raw_path_outage_delegates_each_member_once(
        self, client, auth_headers, setup, monkeypatch, db_session
    ):
        """The raw path (agents with tools bound) raises the outage as
        a plain MCPError, not the synthetic reply: the same outage,
        and the same no-retry rule. A 7-member squad hit by the
        outage delegates each member once (7 child runs), never
        twice: run 8aea457c had 12, the 5 tool-bound members retried
        and the 2 tool-free ones did not."""
        members = [setup["researcher"], setup["writer"]]
        for name in ("Analyst", "Keeper", "Drafter", "Reviewer", "Runner"):
            members.append(await _make_member(db_session, setup["ws"]["id"], name))
        orch = await _create_orchestrator(
            client, auth_headers, setup, strategy="sequential", with_supervisor=False,
            members=[{"agent_id": m["id"], "role": m["name"].lower()} for m in members],
        )
        monkeypatch.setattr(agent_runtime, "load_agent_tools", _fake_tool_loader)
        _install_gateway(
            monkeypatch,
            raw_script=[
                MCPError(
                    "AgentRouter is having server issues (HTTP 502). Try again shortly.",
                    status_code=503,
                )
                for _ in range(14)
            ],
            plain_script=[],
        )
        resp = await client.post(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs",
            json={"input": "Research the competitive landscape for AI agent control planes and draft a launch brief."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "failed", body
        assert body["error"].startswith("all members failed; first failure:"), body
        assert body["handoffs"] == 7, body
        assert len(body["child_runs"]) == 7, body
        assert {c["status"] for c in body["child_runs"]} == {"failed"}
        assert all(
            "is having server issues (HTTP 502)" in (c.get("error") or "")
            for c in body["child_runs"]
        )

    async def test_sequential_genuine_failure_still_retries_once(
        self, client, auth_headers, setup, monkeypatch
    ):
        """A genuine member failure is still retried once: only the
        outage shapes skip the retry."""
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="sequential", with_supervisor=False)
        monkeypatch.setattr(agent_runtime, "load_agent_tools", _fake_tool_loader)
        _install_gateway(
            monkeypatch,
            raw_script=[
                MCPError("model call failed: transient glitch"),
                _raw_response("Research done."),
                _raw_response("Draft done."),
            ],
            plain_script=[],
        )
        resp = await client.post(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs",
            json={"input": "Research fusion energy, then write a short brief."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        assert body["handoffs"] == 3, body
        assert len(body["child_runs"]) == 3, body
        assert [c["agent_name"] for c in body["child_runs"]] == ["Researcher", "Researcher", "Writer"]
        assert [c["status"] for c in body["child_runs"]] == ["failed", "completed", "completed"]


class TestUpdateDropsDeletedAgents:
    """An edit flow sends the stored member list back: agents deleted
    since the last edit are dropped instead of refusing the update,
    and the strategy is never rewritten for a deleted supervisor."""

    async def test_update_drops_deleted_member(self, client, auth_headers, setup):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="supervisor")
        resp = await client.delete(
            f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['writer']['id']}",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        stored = await client.get(f"{_orchestrators_url(setup)}/{orch['id']}", headers=auth_headers)
        assert stored.status_code == 200, stored.text
        updated = await client.patch(
            f"{_orchestrators_url(setup)}/{orch['id']}",
            json={"members": stored.json()["members"]},
            headers=auth_headers,
        )
        assert updated.status_code == 200, updated.text
        body = updated.json()
        assert [m["agent_id"] for m in body["members"]] == [setup["researcher"]["id"]]
        assert body["strategy"] == "supervisor"
        assert body["supervisor_agent_id"] == setup["supervisor"]["id"]
        assert body["supervisor_deleted"] is False

    async def test_update_drops_deleted_supervisor_keeps_strategy(self, client, auth_headers, setup):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="supervisor")
        resp = await client.delete(
            f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['supervisor']['id']}",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        stored = await client.get(f"{_orchestrators_url(setup)}/{orch['id']}", headers=auth_headers)
        assert stored.status_code == 200, stored.text
        updated = await client.patch(
            f"{_orchestrators_url(setup)}/{orch['id']}",
            json={"members": stored.json()["members"]},
            headers=auth_headers,
        )
        assert updated.status_code == 200, updated.text
        body = updated.json()
        assert body["strategy"] == "supervisor"
        assert body["supervisor_agent_id"] is None
        assert body["supervisor_deleted"] is True
        assert len(body["members"]) == 2

    async def test_supervisor_run_without_supervisor_fails_clearly(
        self, client, auth_headers, setup
    ):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="supervisor")
        resp = await client.delete(
            f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['supervisor']['id']}",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        stored = await client.get(f"{_orchestrators_url(setup)}/{orch['id']}", headers=auth_headers)
        assert stored.status_code == 200, stored.text
        updated = await client.patch(
            f"{_orchestrators_url(setup)}/{orch['id']}",
            json={"members": stored.json()["members"]},
            headers=auth_headers,
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["supervisor_agent_id"] is None
        run = await client.post(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs",
            json={"input": "Write a short brief on fusion energy."},
            headers=auth_headers,
        )
        assert run.status_code == 400, run.text
        assert run.json()["detail"] == "supervisor deleted, rebind a supervisor"
