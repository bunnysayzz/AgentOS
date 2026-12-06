"""C1: workflow node registry + canvas graph model.

Covers the NODE_TYPES registry (one source of truth for node types), the
GET /workflows/node-types endpoint, and the engine ignoring canvas-only
fields (a DAG with positions and notes executes identically to the same
DAG without them). Uses the in-memory FakeFirestore + scripted MCP
gateway, so no real LLM or HTTP call is made.
"""

import json

import pytest

from app.core.db import FirestoreDB
from app.models.agent import AgentStatus
from app.models.workflow import WorkflowExecutionStatus, WorkflowStatus
from app.schemas.agent import AgentCreate
from app.schemas.workflow import WorkflowCreate
from app.services import (
    agent_runtime,
    agent_service,
    workflow_node_registry,
    workflow_service,
)
from app.services.workflow_node_registry import (
    ALIASES,
    GROUP_ORDER,
    NODE_TYPES,
    canonical_type,
    get_node_type,
    list_node_types,
)


# ─── Registry ─────────────────────────────────────────────


class TestRegistry:
    def test_sixteen_types_unique(self):
        types = [entry["type"] for entry in NODE_TYPES]
        assert len(types) == 16
        assert len(set(types)) == 16

    def test_every_type_has_runner_or_is_note(self):
        for entry in NODE_TYPES:
            if entry["type"] == "note":
                assert entry["engine_runner"] is None
            else:
                assert entry["engine_runner"], entry["type"]

    def test_required_config_subset_of_schema(self):
        for entry in NODE_TYPES:
            props = (entry["config_schema"].get("properties") or {}).keys()
            for key in entry["required_config"]:
                assert key in props, f"{entry['type']}: {key} not in schema"

    def test_available_runners_exist_in_engine(self):
        from app.services import execution_engine

        # C4 types have no runner yet; everything else runs today.
        not_yet = {"orchestrator", "switch", "merge", "transform", "guardrail", "wait", "deliver"}
        for entry in NODE_TYPES:
            if entry["type"] == "note":
                assert entry["available"] is False
                continue
            if entry["type"] in not_yet:
                assert entry["available"] is False, entry["type"]
                assert not hasattr(execution_engine, entry["engine_runner"])
            elif entry["engine_runner"] == "approval_gate":
                # Handled inline in _execute_workflow_node, not a function.
                assert entry["available"] is True
            else:
                assert entry["available"] is True, entry["type"]
                assert callable(getattr(execution_engine, entry["engine_runner"]))

    def test_aliases_resolve_to_canonical(self):
        assert canonical_type("iteration") == "loop"
        assert canonical_type("subworkflow") == "sub_workflow"
        assert canonical_type("workflow") == "sub_workflow"
        assert canonical_type("tool_call") == "tool"
        assert canonical_type("webhook") == "tool"
        assert canonical_type("agent_call") == "agent"
        assert canonical_type("approval_gate") == "approval"
        assert canonical_type("human_input") == "approval"
        assert canonical_type("teleport") is None
        assert canonical_type(None) is None
        assert get_node_type("iteration")["type"] == "loop"
        assert get_node_type("teleport") is None

    def test_list_order_follows_group_order(self):
        groups = [e["group"] for e in list_node_types() if e["group"]]
        order = {g: i for i, g in enumerate(GROUP_ORDER)}
        assert groups == sorted(groups, key=lambda g: order[g])

    def test_is_executable(self):
        assert workflow_node_registry.is_executable("agent") is True
        assert workflow_node_registry.is_executable("note") is False
        assert workflow_node_registry.is_executable("teleport") is False


# ─── Endpoint ─────────────────────────────────────────────


class TestNodeTypesEndpoint:
    async def test_endpoint_matches_registry_exactly(self, client, auth_headers, test_workspace):
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/node-types",
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json() == json.loads(json.dumps(list_node_types()))


# ─── Engine ignores canvas-only fields ────────────────────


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
def fake_plain(monkeypatch):
    def make(content):
        async def fake(db, request, **kwargs):
            return _plain_response(content)

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake)

    return make


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Canvas C1 WS", description="registry tests"),
        owner=test_user,
    )


@pytest.fixture
async def plain_agent(db_session: FirestoreDB, ws: dict):
    created = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name="Canvas Agent",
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


class TestEngineIgnoresCanvasFields:
    async def test_dag_with_positions_executes_identically(
        self, db_session, ws, plain_agent, fake_plain
    ):
        fake_plain("canvas: same answer")
        plain_dag = {
            "nodes": [
                {"id": "n1", "type": "agent", "name": "Canvas Agent",
                 "config": {"agent_id": str(plain_agent["id"])}},
            ],
            "edges": [],
        }
        positioned_dag = {
            "nodes": [
                {"id": "n1", "type": "agent", "name": "Canvas Agent",
                 "position": {"x": 320, "y": 120},
                 "config": {"agent_id": str(plain_agent["id"])}},
            ],
            "edges": [{"source": "trigger", "target": "n1"}],
            "notes": [{"id": "note1", "text": "canvas note", "position": {"x": 640, "y": 40}}],
        }
        wf_plain = await _make_workflow(db_session, ws, "Plain DAG", plain_dag)
        wf_positioned = await _make_workflow(db_session, ws, "Positioned DAG", positioned_dag)
        done_plain = await _run(db_session, wf_plain)
        done_positioned = await _run(db_session, wf_positioned)
        assert done_plain["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert done_positioned["status"] == WorkflowExecutionStatus.COMPLETED.value
        # The outputs match apart from run_id, which is a fresh UUID per run.
        plain_results = dict(done_plain["output_data"]["results"]["n1"])
        positioned_results = dict(done_positioned["output_data"]["results"]["n1"])
        plain_results.pop("run_id", None)
        positioned_results.pop("run_id", None)
        assert plain_results == positioned_results
