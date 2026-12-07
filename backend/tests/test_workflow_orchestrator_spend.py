"""Workflow orchestrator-node spend must reach the execution totals
and the guardrail cap check (M-P0-2).

The orchestrator parent run used to be created without parent_run_id
and its graph node carried no tokens or cost, so _workflow_finish_totals
summed neither the parent nor its members. The guardrail had the same
hole: it summed llm_calls by execution_id only, but orchestrator and
team node ledger rows carry execution_id equal to the child run id.
The Budget page is ledger-based, so it billed the full spend while the
execution total and the guardrail undercounted.

Uses the in-memory FakeFirestore + a recording scripted gateway, so no
real LLM or HTTP call is made. Every gateway call is 15 tokens at
$0.0001, recorded in the ledger like the real gateway does.
"""

from datetime import datetime, timezone

import pytest

from app.core.db import FirestoreDB
from app.core.enums import (
    AgentStatus,
    LLMProvider,
    NodeStatus,
    WorkflowExecutionStatus,
    WorkflowStatus,
)
from app.schemas.agent import AgentCreate
from app.schemas.mcp import ChatCompletionResponse
from app.schemas.workflow import WorkflowCreate
from app.services import (
    agent_runtime,
    agent_service,
    execution_graph_service,
    mcp_service,
    run_store,
    workflow_service,
)
from tests.gateway_fake import record_ledger_row


def _plain_response(content="hello", prompt=10, completion=5, cost=0.0001):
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
def recording_gateway(monkeypatch):
    """Scripted gateway that records every call in the ledger."""

    async def fake(db, request, **kwargs):
        resp = _plain_response("hello")
        record_ledger_row(db, request, resp, kwargs)
        return resp

    async def fake_raw(db, request, **kwargs):
        # Tool-bound calls (team supervisor with delegate tools) go
        # through the raw gateway; a plain reply with no tool calls.
        resp = {
            "provider": "groq",
            "model": "llama-3.3-70b-versatile",
            "message": {"role": "assistant", "content": "hello", "tool_calls": []},
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "cost_usd": 0.0001,
        }
        record_ledger_row(db, request, resp, kwargs)
        return resp

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake)
    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Orch Spend WS", description="M-P0-2 tests"),
        owner=test_user,
    )


async def _make_agent(db_session, ws, name):
    created = await agent_service.create_agent(
        db_session,
        ws["id"],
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
    created["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, created["id"], created)
    return created


@pytest.fixture
async def member(db_session, ws):
    return await _make_agent(db_session, ws, "Member Agent")


@pytest.fixture
async def plain_agent(db_session, ws):
    return await _make_agent(db_session, ws, "Plain Agent")


@pytest.fixture
async def orchestrator(db_session, ws, member):
    from app.services import orchestrator_service

    return await orchestrator_service.create_orchestrator(
        db_session,
        ws["id"],
        "Spend Orchestrator",
        members=[{"agent_id": member["id"], "role": "researcher"}],
        strategy="sequential",
    )


@pytest.fixture
async def team(db_session, ws, plain_agent, member):
    from app.services import agent_team_service

    return await agent_team_service.create_team(
        db_session,
        ws["id"],
        "Spend Team",
        supervisor_agent_id=plain_agent["id"],
        members=[{"agent_id": member["id"], "role": "researcher"}],
    )


async def _make_workflow(db_session, ws, name, dag):
    created = await workflow_service.create_workflow(
        db_session, ws["id"], WorkflowCreate(name=name, dag_definition=dag)
    )
    created["status"] = WorkflowStatus.ACTIVE.value
    db_session.set(workflow_service.WORKFLOWS, created["id"], created)
    return created


async def _run(db_session, workflow, input_data=None):
    from app.services.execution_engine import run_workflow_execution

    execution = await workflow_service.create_execution(
        db_session, workflow, input_data=input_data or {"input": "test ticket"}
    )
    execution = await workflow_service.start_execution(db_session, execution)
    await run_workflow_execution(db_session, execution["id"])
    return await workflow_service.get_execution(db_session, execution["id"])


def _ledger_spend(db_session, ws):
    """Full spend in the ledger for this workspace: the Budget page view."""
    rows = db_session.query(mcp_service.LLM_CALLS, "workspace_id", str(ws["id"]))
    return (
        sum(int(r.get("total_tokens") or 0) for r in rows),
        round(sum(float(r.get("cost_usd") or 0.0) for r in rows), 6),
    )


async def _nodes(db_session, execution_id):
    rows = await execution_graph_service.list_execution_nodes(db_session, execution_id)
    return {r["node_name"]: r for r in rows}


class TestOrchestratorSpend:
    async def test_orchestrator_spend_in_execution_totals(
        self, db_session, ws, orchestrator, recording_gateway
    ):
        wf = await _make_workflow(
            db_session, ws, "Orch totals",
            {
                "nodes": [
                    {
                        "id": "o1",
                        "type": "orchestrator",
                        "name": "Orch",
                        "config": {"orchestrator_id": orchestrator["id"], "input": "research this"},
                    },
                ],
                "edges": [{"source": "trigger", "target": "o1"}],
            },
        )
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        tokens, cost = _ledger_spend(db_session, ws)
        assert tokens > 0, "the member run should have spent something"
        # Execution total matches the ledger (what the Budget page bills).
        assert execution["total_tokens"] == tokens
        assert execution["total_cost_usd"] == cost
        # The parent run links to the workflow execution.
        results = (execution.get("output_data") or {}).get("results") or {}
        parent = await run_store.get_run(db_session, str(results["o1"]["run_id"]))
        assert parent is not None
        assert parent.get("parent_run_id") == str(execution["id"])
        # The graph node carries the node spend, parent plus members.
        # It is named after the orchestrator, not the DAG node.
        nodes = await _nodes(db_session, execution["id"])
        gnode = nodes["Spend Orchestrator"]
        assert (gnode.get("prompt_tokens") or 0) + (gnode.get("completion_tokens") or 0) == tokens
        assert (gnode.get("cost_usd") or 0.0) == cost

    async def test_guardrail_counts_orchestrator_spend(
        self, db_session, ws, orchestrator, recording_gateway
    ):
        wf = await _make_workflow(
            db_session, ws, "Orch guardrail",
            {
                "nodes": [
                    {
                        "id": "o1",
                        "type": "orchestrator",
                        "name": "Orch",
                        "config": {"orchestrator_id": orchestrator["id"], "input": "research this"},
                    },
                    {"id": "g1", "type": "guardrail", "name": "Cap", "config": {"max_cost_usd": 0.00001}},
                ],
                "edges": [
                    {"source": "trigger", "target": "o1"},
                    {"source": "o1", "target": "g1"},
                ],
            },
        )
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.FAILED.value
        assert "exceeds" in (execution.get("error_message") or "")
        nodes = await _nodes(db_session, execution["id"])
        assert nodes["Cap"]["status"] == NodeStatus.FAILED.value

    async def test_guardrail_counts_team_spend(
        self, db_session, ws, team, recording_gateway
    ):
        wf = await _make_workflow(
            db_session, ws, "Team guardrail",
            {
                "nodes": [
                    {
                        "id": "t1",
                        "type": "team",
                        "name": "Team",
                        "config": {"team_id": team["id"]},
                    },
                    {"id": "g1", "type": "guardrail", "name": "Cap", "config": {"max_cost_usd": 0.00001}},
                ],
                "edges": [
                    {"source": "trigger", "target": "t1"},
                    {"source": "t1", "target": "g1"},
                ],
            },
        )
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.FAILED.value
        assert "exceeds" in (execution.get("error_message") or "")
        nodes = await _nodes(db_session, execution["id"])
        assert nodes["Cap"]["status"] == NodeStatus.FAILED.value

    async def test_agent_only_workflow_totals_unchanged(
        self, db_session, ws, plain_agent, recording_gateway
    ):
        wf = await _make_workflow(
            db_session, ws, "Agent totals",
            {
                "nodes": [
                    {
                        "id": "a1",
                        "type": "agent",
                        "name": "Agent",
                        "config": {"agent_id": plain_agent["id"], "prompt": "hi"},
                    },
                    {"id": "g1", "type": "guardrail", "name": "Cap", "config": {"max_cost_usd": 1.0}},
                ],
                "edges": [
                    {"source": "trigger", "target": "a1"},
                    {"source": "a1", "target": "g1"},
                ],
            },
        )
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        tokens, cost = _ledger_spend(db_session, ws)
        assert tokens == 15
        assert cost == 0.0001
        assert execution["total_tokens"] == tokens
        assert execution["total_cost_usd"] == cost
        results = (execution.get("output_data") or {}).get("results") or {}
        assert results["g1"]["cost_usd_so_far"] == cost
        assert results["g1"]["tokens_so_far"] == tokens
