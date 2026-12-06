"""Phase 6b: per-node retry and error policy (audit gap G14).

A failed node used to fail the whole run, always. Nodes can now retry
(config.retry: max_attempts, backoff_ms, backoff_factor) and decide what
a final failure means (config.on_error: stop, continue, or
continue_with_default with config.default_output).

Uses the in-memory FakeFirestore + scripted gateway / stubbed HTTP
client, so no real LLM or HTTP call is made.
"""

import pytest

from app.core.db import FirestoreDB
from app.models.agent import AgentStatus
from app.models.execution_graph import NodeStatus
from app.models.tool import ToolAuthType, ToolType
from app.models.workflow import WorkflowExecutionStatus, WorkflowStatus
from app.schemas.agent import AgentCreate
from app.schemas.tool import ToolCreate
from app.schemas.workflow import WorkflowCreate
from app.services import (
    agent_runtime,
    agent_service,
    execution_graph_service,
    tool_service,
    workflow_service,
)
from tests.test_phase6_workflow_nodes import _make_workflow, _plain_response, _run


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Phase6b WS", description="node retry tests"),
        owner=test_user,
    )


@pytest.fixture
async def plain_agent(db_session: FirestoreDB, ws: dict):
    created = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name="Retry Agent",
            system_prompt="You are a test agent.",
            model_provider="groq",
            model_name="llama-3.3-70b-versatile",
        ),
    )
    created["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, created["id"], created)
    return created


@pytest.fixture
async def echo_tool(db_session: FirestoreDB, ws: dict):
    return await tool_service.create_tool(
        db_session,
        ToolCreate(
            name="Echo Tool",
            slug="echo-tool",
            description="echoes params",
            tool_type=ToolType.CUSTOM,
            source="https://example.test/api",
            parameters={"method": "GET", "url_template": "/echo/{msg}"},
            auth_type=ToolAuthType.NONE,
            is_public=False,
        ),
        workspace_id=ws["id"],
    )


@pytest.fixture
def fake_plain(monkeypatch):
    async def fake(db, request, **kwargs):
        return _plain_response("agent done")

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake)


def _flaky_http(monkeypatch, failures_before_success):
    """Stub httpx so the tool endpoint fails N times, then answers 200."""
    calls = {"n": 0}

    class FakeResp:
        def __init__(self, status_code):
            self.status_code = status_code

        def json(self):
            if self.status_code >= 400:
                return {"error": "boom"}
            return {"echo": "ok"}

    class FakeClient:
        def __init__(self, timeout=60):
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def request(self, *a, **kw):
            calls["n"] += 1
            if calls["n"] <= failures_before_success:
                return FakeResp(500)
            return FakeResp(200)

    monkeypatch.setattr("httpx.AsyncClient", FakeClient)
    monkeypatch.setattr(
        "app.services.execution_engine.check_url_allowed", lambda url: url
    )
    return calls


def _tool_node(node_id, name, extra_config=None):
    config = {"input": {"msg": "hi"}}
    if extra_config:
        config.update(extra_config)
    return {"id": node_id, "type": "tool", "name": name, "config": config}


class TestToolRetry:
    async def test_tool_retries_then_succeeds(
        self, db_session, ws, echo_tool, monkeypatch
    ):
        calls = _flaky_http(monkeypatch, failures_before_success=2)
        wf = await _make_workflow(
            db_session,
            ws,
            "Flaky Tool Flow",
            {
                "nodes": [
                    _tool_node("t1", "Echo Tool", {"tool_id": echo_tool["id"], "retry": {"max_attempts": 3, "backoff_ms": 0}})
                ],
                "edges": [],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert calls["n"] == 3
        assert done["output_data"]["results"]["t1"]["data"] == {"echo": "ok"}
        assert done["output_data"]["results"]["t1"]["attempts"] == 3

        rows = await execution_graph_service.list_execution_nodes(db_session, done["id"])
        tool_rows = [r for r in rows if r["node_type"] == "tool_call"]
        assert len(tool_rows) == 3
        assert sorted(r["status"] for r in tool_rows) == [
            NodeStatus.COMPLETED.value,
            NodeStatus.FAILED.value,
            NodeStatus.FAILED.value,
        ]

    async def test_tool_retry_exhaustion_fails_run(
        self, db_session, ws, echo_tool, monkeypatch
    ):
        calls = _flaky_http(monkeypatch, failures_before_success=99)
        wf = await _make_workflow(
            db_session,
            ws,
            "Always Failing Tool Flow",
            {
                "nodes": [
                    _tool_node("t1", "Echo Tool", {"tool_id": echo_tool["id"], "retry": {"max_attempts": 2, "backoff_ms": 0}})
                ],
                "edges": [],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.FAILED.value
        assert "500" in (done["error_message"] or "")
        assert calls["n"] == 2

    async def test_tool_without_retry_fails_on_first_error(
        self, db_session, ws, echo_tool, monkeypatch
    ):
        calls = _flaky_http(monkeypatch, failures_before_success=99)
        wf = await _make_workflow(
            db_session,
            ws,
            "No Retry Tool Flow",
            {"nodes": [_tool_node("t1", "Echo Tool", {"tool_id": echo_tool["id"]})], "edges": []},
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.FAILED.value
        assert calls["n"] == 1


class TestOnErrorPolicy:
    async def test_on_error_continue_keeps_run_going(
        self, db_session, ws, echo_tool, plain_agent, monkeypatch, fake_plain
    ):
        _flaky_http(monkeypatch, failures_before_success=99)
        wf = await _make_workflow(
            db_session,
            ws,
            "Continue Flow",
            {
                "nodes": [
                    _tool_node("t1", "Echo Tool", {"tool_id": echo_tool["id"], "on_error": "continue"}),
                    {"id": "a1", "type": "agent", "name": "Retry Agent"},
                ],
                "edges": [{"source": "t1", "target": "a1"}],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = done["output_data"]["results"]
        assert results["t1"]["continued"] is True
        assert "500" in results["t1"]["error"]
        assert results["a1"]["response"] == "agent done"

        rows = await execution_graph_service.list_execution_nodes(db_session, done["id"])
        tool_row = next(r for r in rows if r["node_type"] == "tool_call")
        assert tool_row["status"] == NodeStatus.FAILED.value

    async def test_on_error_continue_with_default(
        self, db_session, ws, echo_tool, plain_agent, monkeypatch, fake_plain
    ):
        _flaky_http(monkeypatch, failures_before_success=99)
        wf = await _make_workflow(
            db_session,
            ws,
            "Default Flow",
            {
                "nodes": [
                    _tool_node(
                        "t1",
                        "Echo Tool",
                        {
                            "tool_id": echo_tool["id"],
                            "on_error": "continue_with_default",
                            "default_output": {"data": {"value": 42}},
                        },
                    ),
                    {
                        "id": "a1",
                        "type": "agent",
                        "name": "Retry Agent",
                        "config": {"prompt": "The value is {{t1.data.value}}"},
                    },
                ],
                "edges": [{"source": "t1", "target": "a1"}],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = done["output_data"]["results"]
        assert results["t1"]["data"] == {"value": 42}
        assert results["t1"]["continued"] is True

    async def test_failed_condition_with_continue_takes_false_branch(
        self, db_session, ws, plain_agent, fake_plain
    ):
        # Save-time validation refuses a bogus operator, so the broken
        # expression is introduced after creation, the way a bad edit or
        # an older DAG would carry it.
        wf = await _make_workflow(
            db_session,
            ws,
            "Broken Condition Flow",
            {
                "nodes": [
                    {
                        "id": "c1",
                        "type": "condition",
                        "name": "Broken?",
                        "config": {
                            "expression": {"left": "x", "operator": "equals", "right": "x"},
                            "on_error": "continue",
                        },
                    },
                    {"id": "yes", "type": "agent", "name": "Retry Agent"},
                    {"id": "no", "type": "agent", "name": "Retry Agent"},
                ],
                "edges": [
                    {"source": "c1", "target": "yes", "condition": "true"},
                    {"source": "c1", "target": "no", "condition": "false"},
                ],
            },
        )
        wf["dag_definition"]["nodes"][0]["config"]["expression"]["operator"] = "bogus"
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = done["output_data"]["results"]
        assert results["c1"]["continued"] is True
        assert results["yes"] == {"skipped": True}
        assert results["no"]["response"] == "agent done"


class TestAgentRetry:
    async def test_agent_node_retries_after_gateway_failure(
        self, db_session, ws, plain_agent, monkeypatch
    ):
        calls = {"n": 0}

        async def flaky_gateway(db, request, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("LLM provider exploded")
            return _plain_response("recovered")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", flaky_gateway)
        wf = await _make_workflow(
            db_session,
            ws,
            "Flaky Agent Flow",
            {
                "nodes": [
                    {
                        "id": "a1",
                        "type": "agent",
                        "name": "Retry Agent",
                        "config": {"retry": {"max_attempts": 2, "backoff_ms": 0}},
                    }
                ],
                "edges": [],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert calls["n"] == 2
        assert done["output_data"]["results"]["a1"]["response"] == "recovered"
        assert done["output_data"]["results"]["a1"]["attempts"] == 2


class TestRetryInsideLoop:
    async def test_body_node_retry_applies_per_iteration(
        self, db_session, ws, plain_agent, monkeypatch
    ):
        calls = {"n": 0}

        async def flaky_gateway(db, request, **kwargs):
            calls["n"] += 1
            # First call (the list node) succeeds; the body node fails
            # once, then succeeds on its retry.
            if calls["n"] == 2:
                raise RuntimeError("transient failure")
            if calls["n"] == 1:
                return _plain_response('["a"]')
            return _plain_response("processed")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", flaky_gateway)
        wf = await _make_workflow(
            db_session,
            ws,
            "Loop Retry Flow",
            {
                "nodes": [
                    {"id": "list", "type": "agent", "name": "Retry Agent"},
                    {
                        "id": "each",
                        "type": "loop",
                        "name": "For each",
                        "config": {
                            "items": "{{list.response}}",
                            "nodes": [
                                {
                                    "id": "process",
                                    "type": "agent",
                                    "name": "Retry Agent",
                                    "config": {"retry": {"max_attempts": 2, "backoff_ms": 0}},
                                }
                            ],
                            "edges": [],
                        },
                    },
                ],
                "edges": [{"source": "list", "target": "each"}],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert done["output_data"]["results"]["each"]["count"] == 1
        assert calls["n"] == 3


class TestRetryValidation:
    def test_validate_dag_rejects_bad_retry_policy(self):
        errors = workflow_service.validate_dag(
            {
                "nodes": [
                    {"id": "a", "type": "agent", "name": "A", "config": {"retry": {"max_attempts": 0}}},
                    {"id": "b", "type": "agent", "name": "B", "config": {"retry": {"max_attempts": 6}}},
                    {"id": "c", "type": "agent", "name": "C", "config": {"retry": {"backoff_ms": -1}}},
                    {"id": "d", "type": "agent", "name": "D", "config": {"on_error": "explode"}},
                    {"id": "e", "type": "agent", "name": "E", "config": {"on_error": "continue_with_default"}},
                ],
                "edges": [],
            }
        )
        assert sum("max_attempts" in e for e in errors) == 2
        assert any("backoff_ms" in e for e in errors)
        assert any("on_error must be stop, continue" in e for e in errors)
        assert any("continue_with_default needs a default_output" in e for e in errors)

    def test_validate_dag_accepts_good_retry_policy(self):
        errors = workflow_service.validate_dag(
            {
                "nodes": [
                    {
                        "id": "a",
                        "type": "agent",
                        "name": "A",
                        "config": {
                            "retry": {"max_attempts": 3, "backoff_ms": 1000, "backoff_factor": 2},
                            "on_error": "continue_with_default",
                            "default_output": {"data": {"value": 1}},
                        },
                    }
                ],
                "edges": [],
            }
        )
        assert errors == []
