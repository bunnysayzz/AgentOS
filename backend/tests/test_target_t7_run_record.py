"""T7 interconnection tests: agent_runs is the only run record.

A chat run, a workflow agent-node run, a team member run and an eval
case run each write exactly one ``agent_runs`` row and zero
``agent_executions`` rows, and the legacy execution read path serves
the same data from the run row.
"""

import json
from datetime import datetime, timezone

import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB
from app.models.agent import AgentStatus
from app.models.mcp import LLMProvider
from app.models.workflow import WorkflowStatus
from app.schemas.agent import AgentCreate
from app.schemas.mcp import ChatCompletionResponse
from app.schemas.workflow import WorkflowCreate
from app.services import (
    agent_runtime,
    agent_service,
    eval_service,
    execution_graph_service,
    run_store,
    workflow_service,
)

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


def _transport_fake(content="answer", prompt=10, completion=5):
    """Fake provider HTTP call, so the real gateway writes real ledger rows."""

    async def fake_call(api_key, messages, model, temperature, max_tokens, base_url="https://api.openai.com/v1", **kwargs):
        return {
            "choices": [{"message": {"role": "assistant", "content": f"{content} from {model}"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        }

    return fake_call


@pytest.fixture
async def setup(client: AsyncClient, auth_headers: dict, db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    ws = await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="T7 WS", description="target T7 tests"),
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

    agent = await make_agent("T7 Agent", "You are a test agent.")
    supervisor = await make_agent("Coordinator", "You coordinate the team.")
    researcher = await make_agent("Researcher", "You research topics.")
    return {"ws": ws, "agent": agent, "supervisor": supervisor, "researcher": researcher}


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


def _assert_no_legacy_rows(db_session):
    assert db_session.query("agent_executions") == []


def _assert_one_run_row(db_session, run_id):
    rows = [r for r in db_session.query(run_store.RUNS) if str(r.get("id")) == str(run_id)]
    assert len(rows) == 1, f"expected exactly one run row for {run_id}, got {len(rows)}"
    return rows[0]


class TestT7OneRunRow:
    async def test_chat_run_writes_one_run_row(self, client, auth_headers, setup, db_session, monkeypatch):
        _install_gateway(monkeypatch, [], [_plain_response("Hello from fake LLM")])
        resp = await client.post(
            f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['agent']['id']}/runs",
            json={"input": "Hi there", "mode": "sync"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed"
        run = _assert_one_run_row(db_session, body["run_id"])
        assert run["total_tokens"] == 15
        assert run["cost_usd"] == pytest.approx(0.0001)
        _assert_no_legacy_rows(db_session)

        # The legacy read path serves the same run under the same id.
        execution = await agent_service.get_execution_by_id(db_session, body["run_id"])
        assert execution is not None
        assert execution["id"] == body["run_id"]
        assert execution["status"] == "completed"
        assert execution["output_data"]["response"] == "Hello from fake LLM"
        assert execution["total_tokens"] == 15
        assert execution["cost_usd"] == pytest.approx(0.0001)

    async def test_legacy_execute_path_writes_one_run_row(self, client, auth_headers, setup, db_session, monkeypatch):
        from app.services import execution_engine

        async def fake_plain(db, request, **kwargs):
            resp = _plain_response("Hello from fake LLM")
            record_ledger_row(db, request, resp, kwargs)
            return resp

        monkeypatch.setattr(execution_engine.mcp_service, "route_chat_completion", fake_plain)
        execution = await agent_service.create_execution(db_session, setup["agent"]["id"], None)
        execution = await agent_service.start_execution(db_session, execution)
        await execution_engine.run_agent_execution(db_session, execution["id"])

        done = await agent_service.get_execution_by_id(db_session, execution["id"])
        assert done["status"] == "completed"
        assert done["output_data"]["response"] == "Hello from fake LLM"
        assert done["total_tokens"] == 15
        assert done["cost_usd"] == pytest.approx(0.0001)
        # The execution id is the run id: one row, not two.
        assert done["run_id"] == execution["id"]
        _assert_one_run_row(db_session, execution["id"])
        _assert_no_legacy_rows(db_session)

        nodes = await execution_graph_service.list_execution_nodes(db_session, execution["id"])
        assert len(nodes) == 1
        assert nodes[0]["status"] == "completed"

    async def test_workflow_agent_node_writes_one_run_row(self, setup, db_session, monkeypatch):
        from app.services.execution_engine import run_workflow_execution

        _install_gateway(monkeypatch, [], [_plain_response("Node answer")])
        wf = await workflow_service.create_workflow(
            db_session, setup["ws"]["id"],
            WorkflowCreate(name="T7 Flow", dag_definition={
                "nodes": [{"id": "step", "type": "agent", "name": "Step", "config": {"agent_id": str(setup["agent"]["id"])}}],
                "edges": [],
            }),
        )
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)
        execution = await workflow_service.create_execution(db_session, wf, input_data={"input": "go"})
        execution = await workflow_service.start_execution(db_session, execution)
        await run_workflow_execution(db_session, execution["id"])
        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == "completed", done

        run = await run_store.get_run_by_execution(db_session, done["id"])
        assert run is not None
        assert run["output"] == "Node answer"
        _assert_one_run_row(db_session, run["id"])
        _assert_no_legacy_rows(db_session)

    async def test_team_member_runs_are_run_rows(self, client, auth_headers, setup, db_session, monkeypatch):
        team_resp = await client.post(
            f"/api/v1/workspaces/{setup['ws']['id']}/teams",
            json={
                "name": "T7 Team",
                "supervisor_agent_id": setup["supervisor"]["id"],
                "members": [{"agent_id": setup["researcher"]["id"], "role": "researcher"}],
            },
            headers=auth_headers,
        )
        assert team_resp.status_code == 201, team_resp.text
        team = team_resp.json()
        _install_gateway(
            monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[{
                    "id": "call-1", "type": "function",
                    "function": {"name": "delegate_to_researcher", "arguments": json.dumps({"task": "Research fusion"})},
                }]),
                _raw_response(content="Brief done."),
            ],
            plain_script=[_plain_response("Fusion facts.")],
        )
        resp = await client.post(
            f"/api/v1/workspaces/{setup['ws']['id']}/teams/{team['id']}/runs",
            json={"input": "Write a brief on fusion."},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        assert len(body["child_runs"]) == 1

        parent = _assert_one_run_row(db_session, body["run_id"])
        child_id = body["child_runs"][0]["run_id"]
        child = _assert_one_run_row(db_session, child_id)
        assert child["parent_run_id"] == body["run_id"]
        assert child["team_id"] == team["id"]
        assert parent["child_run_ids"] == [child_id]
        _assert_no_legacy_rows(db_session)

        # The legacy list/get path serves the parent run, children included.
        execution = await agent_service.get_execution_by_id(db_session, body["run_id"])
        assert execution["status"] == "completed"
        assert execution["child_run_ids"] == [child_id]
        listed, total = await agent_service.list_agent_executions(
            db_session, setup["supervisor"]["id"]
        )
        assert total >= 1
        assert body["run_id"] in [r["id"] for r in listed]


class TestT7EvalOnRuns:
    async def test_eval_case_run_links_to_eval_run_and_tags_ledger(self, client, auth_headers, setup, db_session, monkeypatch):
        from app.models.mcp import LLMProvider
        from app.schemas.mcp import ProviderConfigCreate
        from app.services import mcp_service, provider_service

        await provider_service.upsert_provider_config(
            db_session,
            ProviderConfigCreate(provider=LLMProvider.GROQ, api_key="fake-key", base_url="https://api.groq.com/openai/v1"),
        )
        monkeypatch.setattr(mcp_service, "_call_openai_compatible", _transport_fake(content="The refund window is 30 days."))
        suite = eval_service.create_eval_suite(
            db_session, setup["ws"]["id"], "T7 Suite",
            test_cases=[{"id": "case-1", "input": "Refund policy question", "expected_output": "30 days", "criteria": "Mentions the refund window"}],
        )
        eval_run = eval_service.create_eval_run(
            db_session, setup["ws"]["id"], suite["id"], agent_id=setup["agent"]["id"]
        )
        done = await eval_service.execute_eval_run(db_session, eval_run["id"])
        assert done["status"] == "completed"
        assert done["summary"]["total"] == 1
        result = done["results"][0]
        assert result["actual_output"] == "The refund window is 30 days. from llama-3.3-70b-versatile"
        assert result["passed"] is True
        assert result["agent_run_id"], "eval result must carry its case run id"

        case_run = _assert_one_run_row(db_session, result["agent_run_id"])
        assert case_run["parent_run_id"] == eval_run["id"]
        assert case_run["eval_run_id"] == eval_run["id"]
        _assert_no_legacy_rows(db_session)

        # The case run's ledger rows carry the eval id, so eval spend
        # separates from user spend.
        calls = await mcp_service.get_recent_calls(db_session, limit=100, execution_id=result["agent_run_id"])
        assert calls, "case run must have ledger rows under its own id"
        assert all(c.get("eval_run_id") == eval_run["id"] for c in calls)
        judge_calls = [c for c in db_session.query(mcp_service.LLM_CALLS) if c.get("eval_run_id") == eval_run["id"]]
        assert len(judge_calls) >= len(calls), "judge calls are tagged too"


class TestT7SameRowEverywhere:
    async def test_dashboard_telemetry_trace_agree_for_one_run(self, client, auth_headers, setup, db_session, monkeypatch):
        from app.services import telemetry_service

        _install_gateway(monkeypatch, [], [_plain_response("Hello from fake LLM")])
        resp = await client.post(
            f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['agent']['id']}/runs",
            json={"input": "Hi there", "mode": "sync"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        run_id = resp.json()["run_id"]

        # Dashboard read: the run list for the workspace.
        listed, _total = await run_store.list_runs(db_session, workspace_id=setup["ws"]["id"])
        listed_row = next(r for r in listed if str(r["id"]) == run_id)
        assert listed_row["total_tokens"] == 15
        assert listed_row["cost_usd"] == pytest.approx(0.0001)

        # Telemetry read: the one event for this run.
        events, _ = await telemetry_service.list_events(
            db_session, workspace_id=setup["ws"]["id"], execution_id=run_id, limit=10
        )
        assert len(events) == 1
        assert events[0]["cost_usd"] == pytest.approx(listed_row["cost_usd"])
        assert events[0]["attributes"]["run_id"] == run_id
        assert events[0]["attributes"]["prompt_tokens"] == 10
        assert events[0]["attributes"]["completion_tokens"] == 5

        # Trace read: the same row, same totals.
        trace = await execution_graph_service.get_execution_trace(db_session, run_id)
        assert trace is not None
        assert trace["execution"]["total_tokens"] == listed_row["total_tokens"]
        assert trace["execution"]["total_cost_usd"] == pytest.approx(listed_row["cost_usd"])
        assert trace["totals"]["run_tokens"] == 15
        assert trace["totals"]["run_cost_usd"] == pytest.approx(0.0001)
        _assert_no_legacy_rows(db_session)
