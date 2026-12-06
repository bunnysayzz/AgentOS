"""T10: workflow tool approval gate, parent link, and finish totals.

Proves the three engine links end to end on the real paths: a
destructive tool node parks the execution at awaiting_approval and
the approve endpoint resumes it; a read-only tool in the same
workflow runs without parking; agent nodes link their runs back to
the workflow execution by parent_run_id; and the finished execution
row carries totals summed from the child runs' ledger usage.
"""

import json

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
    run_store,
    tool_service,
    workflow_service,
)
from tests.gateway_fake import record_ledger_row


def _plain_response(content, prompt=10, completion=5, cost=0.0001):
    from datetime import datetime, timezone

    from app.models.mcp import LLMProvider
    from app.schemas.mcp import ChatCompletionResponse

    return ChatCompletionResponse(
        id="chatcmpl-fake",
        model="llama-3.3-70b-versatile",
        provider=LLMProvider.GROQ,
        choices=[{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        usage={"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        cost_usd=cost,
        created=datetime.now(timezone.utc),
    )


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="T10 WS", description="workflow approval/totals tests"),
        owner=test_user,
    )


@pytest.fixture
async def plain_agent(db_session: FirestoreDB, ws: dict):
    created = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name="Plain Agent",
            description="test agent with no tools",
            system_prompt="You are a test agent.",
            model_provider="groq",
            model_name="llama-3.3-70b-versatile",
            temperature=0.2,
            max_tokens=256,
        ),
    )
    created["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, created["id"], created)
    return created


def _tool_schema():
    return {
        "type": "object",
        "properties": {"msg": {"type": "string"}},
        "required": ["msg"],
    }


@pytest.fixture
async def submit_tool(db_session: FirestoreDB, ws: dict):
    """A destructive HTTP tool: POST changes state outside the platform."""
    return await tool_service.create_tool(
        db_session,
        ToolCreate(
            name="Submit Tool",
            slug="submit-tool",
            description="Submits a message.",
            tool_type=ToolType.CUSTOM,
            source="https://example.test/api",
            parameters={"method": "POST", "url_template": "/submit/{msg}"},
            schema_definition=_tool_schema(),
            auth_type=ToolAuthType.NONE,
            is_public=False,
        ),
        workspace_id=ws["id"],
    )


@pytest.fixture
async def echo_tool(db_session: FirestoreDB, ws: dict):
    """A read-only HTTP tool: GET only reads."""
    return await tool_service.create_tool(
        db_session,
        ToolCreate(
            name="Echo Tool",
            slug="echo-tool",
            description="Echoes a message.",
            tool_type=ToolType.CUSTOM,
            source="https://example.test/api",
            parameters={"method": "GET", "url_template": "/echo/{msg}"},
            schema_definition=_tool_schema(),
            auth_type=ToolAuthType.NONE,
            is_public=False,
        ),
        workspace_id=ws["id"],
    )


@pytest.fixture
def http_calls(monkeypatch):
    """Fake httpx client that records every tool HTTP call, never dials out."""
    calls: list[dict] = []

    class FakeResp:
        status_code = 200

        def json(self):
            return {"echo": "ok"}

    class FakeClient:
        def __init__(self, timeout=60):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def request(self, method, url, json=None, headers=None, params=None):
            calls.append({"method": method, "url": url, "json": json, "params": params})
            return FakeResp()

    monkeypatch.setattr("httpx.AsyncClient", FakeClient)
    monkeypatch.setattr(
        "app.services.execution_engine.check_url_allowed", lambda url: url
    )
    return calls


@pytest.fixture
def recording_gateway(monkeypatch):
    """Plain gateway that also writes the ledger row, like the real one."""

    async def fake(db, request, **kwargs):
        resp = _plain_response("hello")
        record_ledger_row(db, request, resp, kwargs)
        return resp

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake)


async def _make_workflow(db_session, ws, name, dag):
    created = await workflow_service.create_workflow(
        db_session, ws["id"], WorkflowCreate(name=name, dag_definition=dag)
    )
    created["status"] = WorkflowStatus.ACTIVE.value
    db_session.set(workflow_service.WORKFLOWS, created["id"], created)
    return created


async def _start(db_session, workflow, input_data=None):
    from app.services.execution_engine import run_workflow_execution

    execution = await workflow_service.create_execution(
        db_session, workflow, input_data=input_data or {"input": "go"}
    )
    execution = await workflow_service.start_execution(db_session, execution)
    await run_workflow_execution(db_session, execution["id"])
    return await workflow_service.get_execution(db_session, execution["id"])


async def _resume(db_session, execution_id):
    from app.services.execution_engine import run_workflow_execution

    await run_workflow_execution(db_session, execution_id)
    return await workflow_service.get_execution(db_session, execution_id)


def _tool_dag(submit_id, echo_id, submit_config_extra=None):
    submit_config = {"tool_id": submit_id, "input": {"msg": "hello"}}
    if submit_config_extra:
        submit_config.update(submit_config_extra)
    return {
        "nodes": [
            {"id": "submit", "type": "tool", "name": "Submit Tool", "config": submit_config},
            {"id": "echo", "type": "tool", "name": "Echo Tool", "config": {"tool_id": echo_id, "input": {"msg": "hi"}}},
        ],
        "edges": [{"source": "submit", "target": "echo"}],
    }


class TestToolApprovalGate:
    async def test_destructive_tool_parks_then_resumes(
        self, db_session, ws, submit_tool, echo_tool, http_calls
    ):
        wf = await _make_workflow(
            db_session, ws, "T10 park", _tool_dag(submit_tool["id"], echo_tool["id"])
        )
        execution = await _start(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.AWAITING_APPROVAL.value
        # Nothing reached the outside world while parked.
        assert http_calls == []
        pending = (execution.get("snapshot") or {}).get("pending_tool") or {}
        assert pending.get("node_id") == "submit"
        assert pending.get("args") == {"msg": "hello"}
        assert pending.get("reason")
        nodes = await execution_graph_service.list_execution_nodes(db_session, execution["id"])
        parked = [n for n in nodes if n.get("node_name") == "Submit Tool"]
        assert len(parked) == 1
        assert parked[0]["status"] == NodeStatus.AWAITING_INPUT.value
        assert (parked[0].get("output_data") or {}).get("pending_approval", {}).get("tool") == "submit-tool"

        execution = await workflow_service.approve_execution(
            db_session, execution, decision={"decision": "approve"}
        )
        execution = await _resume(db_session, execution["id"])
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        # The POST ran exactly once, with the parked arguments, and the
        # read-only GET after it ran without ever parking.
        posts = [c for c in http_calls if c["method"] == "POST"]
        gets = [c for c in http_calls if c["method"] == "GET"]
        assert len(posts) == 1
        assert posts[0]["json"] == {"msg": "hello"}
        assert posts[0]["url"] == "https://example.test/api/submit/hello"
        assert len(gets) == 1
        results = (execution.get("output_data") or {}).get("results") or {}
        assert results["submit"]["status_code"] == 200
        assert results["echo"]["status_code"] == 200

    async def test_readonly_tool_runs_without_parking(
        self, db_session, ws, echo_tool, http_calls
    ):
        wf = await _make_workflow(
            db_session,
            ws,
            "T10 readonly",
            {
                "nodes": [
                    {"id": "echo", "type": "tool", "name": "Echo Tool",
                     "config": {"tool_id": echo_tool["id"], "input": {"msg": "hi"}}},
                ],
                "edges": [],
            },
        )
        execution = await _start(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert len(http_calls) == 1
        assert http_calls[0]["method"] == "GET"

    async def test_node_approval_list_parks_readonly_tool(
        self, db_session, ws, echo_tool, http_calls
    ):
        # The node-level approval list is the same lever agent nodes
        # carry: a listed tool parks even when it is read-only.
        wf = await _make_workflow(
            db_session,
            ws,
            "T10 listed",
            {
                "nodes": [
                    {"id": "echo", "type": "tool", "name": "Echo Tool",
                     "config": {
                         "tool_id": echo_tool["id"],
                         "input": {"msg": "hi"},
                         "tools_requiring_approval": [echo_tool["id"]],
                     }},
                ],
                "edges": [],
            },
        )
        execution = await _start(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.AWAITING_APPROVAL.value
        assert http_calls == []
        execution = await workflow_service.approve_execution(
            db_session, execution, decision={"decision": "approve"}
        )
        execution = await _resume(db_session, execution["id"])
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert len(http_calls) == 1

    async def test_reject_fails_node_and_records_rejection(
        self, db_session, ws, submit_tool, echo_tool, http_calls
    ):
        wf = await _make_workflow(
            db_session, ws, "T10 reject", _tool_dag(submit_tool["id"], echo_tool["id"])
        )
        execution = await _start(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.AWAITING_APPROVAL.value
        execution = await workflow_service.approve_execution(
            db_session, execution, decision={"decision": "reject", "note": "not now"}
        )
        execution = await _resume(db_session, execution["id"])
        assert execution["status"] == WorkflowExecutionStatus.FAILED.value
        assert "rejected by approver" in (execution.get("error_message") or "")
        rejected = (execution.get("snapshot") or {}).get("rejected_tool_approval") or {}
        assert rejected.get("node_id") == "submit"
        assert rejected.get("note") == "not now"
        # The rejected call never ran, and the workflow did not
        # silently complete past it.
        assert http_calls == []


class TestParentLinkAndTotals:
    async def test_agent_nodes_link_parent_and_totals(
        self, db_session, ws, plain_agent, recording_gateway
    ):
        wf = await _make_workflow(
            db_session,
            ws,
            "T10 totals",
            {
                "nodes": [
                    {"id": "a1", "type": "agent", "name": "First",
                     "config": {"agent_id": plain_agent["id"], "prompt": "hi"}},
                    {"id": "a2", "type": "agent", "name": "Second",
                     "config": {"agent_id": plain_agent["id"], "prompt": "hi again"}},
                ],
                "edges": [{"source": "a1", "target": "a2"}],
            },
        )
        execution = await _start(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        children, total = await run_store.list_runs(
            db_session, parent_run_id=str(execution["id"])
        )
        assert total == 2
        assert all(str(c.get("parent_run_id")) == str(execution["id"]) for c in children)
        child_tokens = 0
        child_cost = 0.0
        for child in children:
            usage = run_store.ledger_usage(db_session, str(child["id"]))
            child_tokens += usage["total_tokens"]
            child_cost += usage["cost_usd"]
        assert child_tokens == 30
        assert child_cost == pytest.approx(0.0002)
        assert execution["total_tokens"] == child_tokens
        assert execution["total_cost_usd"] == pytest.approx(child_cost)

    async def test_cancelled_workflow_carries_totals(
        self, db_session, ws, plain_agent, recording_gateway
    ):
        wf = await _make_workflow(
            db_session,
            ws,
            "T10 cancel",
            {
                "nodes": [
                    {"id": "a1", "type": "agent", "name": "First",
                     "config": {"agent_id": plain_agent["id"], "prompt": "hi"}},
                ],
                "edges": [],
            },
        )
        execution = await workflow_service.create_execution(
            db_session, wf, input_data={"input": "go"}
        )
        execution = await workflow_service.start_execution(db_session, execution)
        execution = await workflow_service.cancel_execution(db_session, execution)
        assert execution["status"] == WorkflowExecutionStatus.CANCELLED.value
        assert execution["total_tokens"] == 0
        assert execution["total_cost_usd"] == pytest.approx(0.0)
