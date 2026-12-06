"""Phase 6a: workflow nodes that exist but were marked SKIPPED now run.

Covers condition, loop (iteration), sub-workflow and prompt nodes, plus
agent-node prompt templates (config.prompt was ignored before, so the
demo DAG's per-node prompts never reached the model).

Uses the in-memory FakeFirestore + scripted MCP gateway, so no real LLM
or HTTP call is made. The calculator is a builtin tool, so the agent
tool-call path runs in-process too.
"""

import json

import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB
from app.models.agent import AgentStatus
from app.models.execution_graph import NodeStatus
from app.models.tool import ToolAuthType, ToolType
from app.models.workflow import WorkflowExecutionStatus, WorkflowStatus
from app.schemas.agent import AgentCreate
from app.schemas.prompt import PromptCreate, PromptVersionCreate
from app.schemas.tool import ToolCreate
from app.schemas.workflow import WorkflowCreate
from app.services import (
    agent_runtime,
    agent_service,
    execution_graph_service,
    memory_service,
    prompt_service,
    run_store,
    tool_service,
    workflow_service,
)


# ─── Scripted gateway ─────────────────────────────────────────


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
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


@pytest.fixture
def fake_plain(monkeypatch):
    """Plain (tool-free) gateway answering with a fixed string."""

    def make(content):
        async def fake(db, request, **kwargs):
            return _plain_response(content)

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake)

    return make


# ─── Fixtures ─────────────────────────────────────────────────


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Phase6 WS", description="workflow node tests"),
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
            name="Phase6 Agent",
            description="test agent with calculator",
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


async def _nodes(db_session, execution_id):
    rows = await execution_graph_service.list_execution_nodes(db_session, execution_id)
    return {r["node_name"]: r for r in rows}


# ─── Condition nodes ──────────────────────────────────────────


class TestConditionNodes:
    async def test_true_branch_runs_false_branch_skipped(
        self, db_session, ws, plain_agent, fake_plain
    ):
        fake_plain("billing: customer wants a refund")
        wf = await _make_workflow(
            db_session,
            ws,
            "Condition Flow",
            {
                "nodes": [
                    {"id": "classify", "type": "agent", "name": "Plain Agent"},
                    {
                        "id": "is_billing",
                        "type": "condition",
                        "name": "Is billing?",
                        "config": {
                            "expression": {
                                "left": "{{classify.response}}",
                                "operator": "contains",
                                "right": "billing",
                            }
                        },
                    },
                    {"id": "escalate", "type": "agent", "name": "Escalate", "config": {"agent_id": str(plain_agent["id"])}},
                    {"id": "reply", "type": "agent", "name": "Reply", "config": {"agent_id": str(plain_agent["id"])}},
                ],
                "edges": [
                    {"source": "classify", "target": "is_billing"},
                    {"source": "is_billing", "target": "escalate", "condition": "true"},
                    {"source": "is_billing", "target": "reply", "condition": "false"},
                ],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value

        nodes = await _nodes(db_session, done["id"])
        assert nodes["Is billing?"]["status"] == NodeStatus.COMPLETED.value
        assert nodes["Is billing?"]["output_data"]["result"] is True
        assert nodes["Is billing?"]["output_data"]["left"] == "billing: customer wants a refund"
        # The skipped branch keeps the DAG node name; the ran branch is
        # named after its agent, so branch proof comes from the results.
        assert nodes["Reply"]["status"] == NodeStatus.SKIPPED.value
        assert "response" in done["output_data"]["results"]["escalate"]
        assert done["output_data"]["results"]["reply"] == {"skipped": True}

    async def test_false_branch_runs(self, db_session, ws, plain_agent, fake_plain):
        fake_plain("product: how do I reset my password?")
        wf = await _make_workflow(
            db_session,
            ws,
            "Condition Flow False",
            {
                "nodes": [
                    {"id": "classify", "type": "agent", "name": "Plain Agent"},
                    {
                        "id": "is_billing",
                        "type": "condition",
                        "name": "Is billing?",
                        "config": {
                            "expression": {
                                "left": "{{classify.response}}",
                                "operator": "contains",
                                "right": "billing",
                            }
                        },
                    },
                    {"id": "escalate", "type": "agent", "name": "Escalate", "config": {"agent_id": str(plain_agent["id"])}},
                    {"id": "reply", "type": "agent", "name": "Reply", "config": {"agent_id": str(plain_agent["id"])}},
                ],
                "edges": [
                    {"source": "classify", "target": "is_billing"},
                    {"source": "is_billing", "target": "escalate", "condition": "true"},
                    {"source": "is_billing", "target": "reply", "condition": "false"},
                ],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        nodes = await _nodes(db_session, done["id"])
        assert nodes["Escalate"]["status"] == NodeStatus.SKIPPED.value
        assert done["output_data"]["results"]["escalate"] == {"skipped": True}
        assert "response" in done["output_data"]["results"]["reply"]

    async def test_join_runs_when_one_branch_reaches_it(
        self, db_session, ws, plain_agent, fake_plain
    ):
        fake_plain("billing: refund")
        wf = await _make_workflow(
            db_session,
            ws,
            "Condition Join",
            {
                "nodes": [
                    {"id": "classify", "type": "agent", "name": "Plain Agent"},
                    {
                        "id": "is_billing",
                        "type": "condition",
                        "name": "Is billing?",
                        "config": {
                            "expression": {
                                "left": "{{classify.response}}",
                                "operator": "contains",
                                "right": "billing",
                            }
                        },
                    },
                    {"id": "escalate", "type": "agent", "name": "Escalate", "config": {"agent_id": str(plain_agent["id"])}},
                    {"id": "reply", "type": "agent", "name": "Reply", "config": {"agent_id": str(plain_agent["id"])}},
                    {"id": "join", "type": "agent", "name": "Plain Agent"},
                ],
                "edges": [
                    {"source": "classify", "target": "is_billing"},
                    {"source": "is_billing", "target": "escalate", "condition": "true"},
                    {"source": "is_billing", "target": "reply", "condition": "false"},
                    {"source": "escalate", "target": "join"},
                    {"source": "reply", "target": "join"},
                ],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert "response" in done["output_data"]["results"]["join"]

    async def test_condition_numeric_compare(self, db_session, ws, plain_agent, fake_plain):
        fake_plain("5")
        wf = await _make_workflow(
            db_session,
            ws,
            "Condition Numeric",
            {
                "nodes": [
                    {"id": "score", "type": "agent", "name": "Plain Agent"},
                    {
                        "id": "big",
                        "type": "condition",
                        "name": "Big?",
                        "config": {
                            "expression": {
                                "left": "{{score.response}}",
                                "operator": "greater_than",
                                "right": "3",
                            }
                        },
                    },
                    {"id": "yes", "type": "agent", "name": "Yes", "config": {"agent_id": str(plain_agent["id"])}},
                    {"id": "no", "type": "agent", "name": "No", "config": {"agent_id": str(plain_agent["id"])}},
                ],
                "edges": [
                    {"source": "score", "target": "big"},
                    {"source": "big", "target": "yes", "condition": "true"},
                    {"source": "big", "target": "no", "condition": "false"},
                ],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        nodes = await _nodes(db_session, done["id"])
        assert nodes["Big?"]["output_data"]["result"] is True
        assert nodes["No"]["status"] == NodeStatus.SKIPPED.value
        assert "response" in done["output_data"]["results"]["yes"]
        assert done["output_data"]["results"]["no"] == {"skipped": True}


# ─── Prompt nodes ─────────────────────────────────────────────


class TestPromptNodes:
    async def test_prompt_node_renders_current_version(
        self, db_session, ws, plain_agent, fake_plain
    ):
        fake_plain("billing: refund requested")
        prompt = await prompt_service.create_prompt(
            db_session,
            PromptCreate(
                name="Triage summary",
                slug="triage-summary",
                initial_content="Summarize this outcome: {{classify.response}}",
            ),
            workspace_id=ws["id"],
        )
        wf = await _make_workflow(
            db_session,
            ws,
            "Prompt Flow",
            {
                "nodes": [
                    {"id": "classify", "type": "agent", "name": "Plain Agent"},
                    {
                        "id": "summary",
                        "type": "prompt",
                        "name": "Summary",
                        "config": {"prompt_id": str(prompt["id"])},
                    },
                ],
                "edges": [{"source": "classify", "target": "summary"}],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        output = done["output_data"]["results"]["summary"]
        assert output["text"] == "Summarize this outcome: billing: refund requested"
        assert output["version"] == 1
        assert output["prompt_id"] == str(prompt["id"])

    async def test_prompt_node_follows_new_version_and_page_agrees(
        self, db_session, ws, plain_agent, fake_plain, client: AsyncClient, auth_headers
    ):
        """Interconnection: the version a run uses is the version the
        Prompts page shows. Change the version, run again, both agree."""
        fake_plain("billing: refund requested")
        prompt = await prompt_service.create_prompt(
            db_session,
            PromptCreate(
                name="Triage summary",
                slug="triage-summary-v2",
                initial_content="v1 summary: {{classify.response}}",
            ),
            workspace_id=ws["id"],
        )
        dag = {
            "nodes": [
                {"id": "classify", "type": "agent", "name": "Plain Agent"},
                {
                    "id": "summary",
                    "type": "prompt",
                    "name": "Summary",
                    "config": {"prompt_id": str(prompt["id"])},
                },
            ],
            "edges": [{"source": "classify", "target": "summary"}],
        }
        wf = await _make_workflow(db_session, ws, "Prompt Version Flow", dag)

        first = await _run(db_session, wf)
        assert first["output_data"]["results"]["summary"]["version"] == 1
        assert first["output_data"]["results"]["summary"]["text"].startswith("v1 summary:")

        await prompt_service.create_version(
            db_session,
            prompt,
            PromptVersionCreate(content="v2 summary: {{classify.response}}"),
        )

        # The Prompts page (list endpoint) shows the new version...
        resp = await client.get(
            f"/api/v1/workspaces/{ws['id']}/prompts", headers=auth_headers
        )
        assert resp.status_code == 200
        shown = next(p for p in resp.json() if p["id"] == str(prompt["id"]))
        assert shown["current_version"] == 2

        # ...and the next run uses exactly that version.
        second = await _run(db_session, wf)
        summary = second["output_data"]["results"]["summary"]
        assert summary["version"] == 2
        assert summary["text"] == "v2 summary: billing: refund requested"

        current = await prompt_service.get_current_version(db_session, prompt)
        assert current["content"] == "v2 summary: {{classify.response}}"

    async def test_prompt_node_pinned_version(self, db_session, ws, plain_agent, fake_plain):
        fake_plain("billing: refund requested")
        prompt = await prompt_service.create_prompt(
            db_session,
            PromptCreate(
                name="Pinned summary",
                slug="pinned-summary",
                initial_content="v1 summary: {{classify.response}}",
            ),
            workspace_id=ws["id"],
        )
        await prompt_service.create_version(
            db_session,
            prompt,
            PromptVersionCreate(content="v2 summary: {{classify.response}}"),
        )
        wf = await _make_workflow(
            db_session,
            ws,
            "Pinned Prompt Flow",
            {
                "nodes": [
                    {"id": "classify", "type": "agent", "name": "Plain Agent"},
                    {
                        "id": "summary",
                        "type": "prompt",
                        "name": "Summary",
                        "config": {"prompt_id": str(prompt["id"]), "version": 1},
                    },
                ],
                "edges": [{"source": "classify", "target": "summary"}],
            },
        )
        done = await _run(db_session, wf)
        assert done["output_data"]["results"]["summary"]["version"] == 1
        assert done["output_data"]["results"]["summary"]["text"].startswith("v1 summary:")

    async def test_prompt_node_inline_template(self, db_session, ws, plain_agent, fake_plain):
        fake_plain("billing: refund requested")
        wf = await _make_workflow(
            db_session,
            ws,
            "Inline Prompt Flow",
            {
                "nodes": [
                    {"id": "classify", "type": "agent", "name": "Plain Agent"},
                    {
                        "id": "summary",
                        "type": "prompt",
                        "name": "Summary",
                        "config": {"prompt": "Outcome was: {{classify.response}}"},
                    },
                ],
                "edges": [{"source": "classify", "target": "summary"}],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert done["output_data"]["results"]["summary"]["text"] == "Outcome was: billing: refund requested"

    async def test_prompt_node_missing_prompt_fails_run(self, db_session, ws, plain_agent, fake_plain):
        fake_plain("hi")
        wf = await _make_workflow(
            db_session,
            ws,
            "Broken Prompt Flow",
            {
                "nodes": [
                    {"id": "classify", "type": "agent", "name": "Plain Agent"},
                    {
                        "id": "summary",
                        "type": "prompt",
                        "name": "Summary",
                        "config": {"prompt_id": "00000000-0000-0000-0000-000000000000"},
                    },
                ],
                "edges": [{"source": "classify", "target": "summary"}],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.FAILED.value
        assert "not found" in (done["error_message"] or "")


# ─── Loop nodes ───────────────────────────────────────────────


class TestLoopNodes:
    async def test_loop_iterates_body_per_item(
        self, db_session, ws, plain_agent, fake_plain
    ):
        fake_plain('["alpha", "beta"]')
        wf = await _make_workflow(
            db_session,
            ws,
            "Loop Flow",
            {
                "nodes": [
                    {"id": "list", "type": "agent", "name": "Plain Agent"},
                    {
                        "id": "each",
                        "type": "loop",
                        "name": "For each",
                        "config": {
                            "items": "{{list.response}}",
                            "item_var": "item",
                            "nodes": [
                                {
                                    "id": "process",
                                    "type": "agent",
                                    "name": "Plain Agent",
                                    "config": {"prompt": "Process {{item}}"},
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
        output = done["output_data"]["results"]["each"]
        assert output["count"] == 2
        assert len(output["results"]) == 2
        assert output["results"][0]["process"]["response"] == '["alpha", "beta"]'

        rows = await execution_graph_service.list_execution_nodes(db_session, done["id"])
        loop_node = next(r for r in rows if r["node_type"] == "loop")
        body_nodes = [r for r in rows if r.get("parent_node_id") == loop_node["id"]]
        assert len(body_nodes) == 2
        assert {r["status"] for r in body_nodes} == {NodeStatus.COMPLETED.value}

    async def test_loop_items_cap_enforced(self, db_session, ws, plain_agent, fake_plain):
        fake_plain('["a", "b", "c"]')
        wf = await _make_workflow(
            db_session,
            ws,
            "Loop Cap Flow",
            {
                "nodes": [
                    {"id": "list", "type": "agent", "name": "Plain Agent"},
                    {
                        "id": "each",
                        "type": "loop",
                        "name": "For each",
                        "config": {
                            "items": "{{list.response}}",
                            "max_items": 2,
                            "nodes": [{"id": "process", "type": "agent", "name": "Plain Agent"}],
                            "edges": [],
                        },
                    },
                ],
                "edges": [{"source": "list", "target": "each"}],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.FAILED.value
        assert "max_items cap" in (done["error_message"] or "")

    async def test_approval_gate_inside_loop_body_is_refused(
        self, db_session, ws, plain_agent, fake_plain
    ):
        fake_plain('["a"]')
        wf = await _make_workflow(
            db_session,
            ws,
            "Loop Gate Flow",
            {
                "nodes": [
                    {"id": "list", "type": "agent", "name": "Plain Agent"},
                    {
                        "id": "each",
                        "type": "loop",
                        "name": "For each",
                        "config": {
                            "items": "{{list.response}}",
                            "nodes": [
                                {"id": "gate", "type": "approval_gate", "name": "Check"},
                                {"id": "process", "type": "agent", "name": "Plain Agent"},
                            ],
                            "edges": [{"source": "gate", "target": "process"}],
                        },
                    },
                ],
                "edges": [{"source": "list", "target": "each"}],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.FAILED.value
        assert "not supported inside" in (done["error_message"] or "")


# ─── Sub-workflow nodes ───────────────────────────────────────


class TestSubWorkflowNodes:
    async def test_sub_workflow_runs_as_child_execution(
        self, db_session, ws, plain_agent, fake_plain
    ):
        fake_plain("child did the work")
        child = await _make_workflow(
            db_session,
            ws,
            "Child Flow",
            {
                "nodes": [{"id": "work", "type": "agent", "name": "Plain Agent"}],
                "edges": [],
            },
        )
        parent = await _make_workflow(
            db_session,
            ws,
            "Parent Flow",
            {
                "nodes": [
                    {
                        "id": "run_child",
                        "type": "sub_workflow",
                        "name": "Run child",
                        "config": {"workflow_id": str(child["id"])},
                    }
                ],
                "edges": [],
            },
        )
        done = await _run(db_session, parent)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        output = done["output_data"]["results"]["run_child"]
        child_execution = await workflow_service.get_execution(
            db_session, output["child_execution_id"]
        )
        assert child_execution is not None
        assert child_execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert child_execution["output_data"]["results"]["work"]["response"] == "child did the work"
        assert output["results"]["work"]["response"] == "child did the work"

        nodes = await _nodes(db_session, done["id"])
        assert nodes["Run child"]["status"] == NodeStatus.COMPLETED.value

    async def test_sub_workflow_self_reference_fails(self, db_session, ws, plain_agent, fake_plain):
        fake_plain("hi")
        wf = await _make_workflow(
            db_session,
            ws,
            "Self Flow",
            {
                "nodes": [
                    {
                        "id": "me",
                        "type": "sub_workflow",
                        "name": "Run self",
                        "config": {"workflow_id": "PLACEHOLDER"},
                    }
                ],
                "edges": [],
            },
        )
        wf["dag_definition"]["nodes"][0]["config"]["workflow_id"] = str(wf["id"])
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.FAILED.value
        assert "own workflow" in (done["error_message"] or "")

    async def test_sub_workflow_cycle_fails(self, db_session, ws, plain_agent, fake_plain):
        fake_plain("hi")
        wf_a = await _make_workflow(
            db_session, ws, "Cycle A",
            {"nodes": [{"id": "b", "type": "sub_workflow", "name": "Run B", "config": {"workflow_id": "PLACEHOLDER"}}], "edges": []},
        )
        wf_b = await _make_workflow(
            db_session, ws, "Cycle B",
            {"nodes": [{"id": "a", "type": "sub_workflow", "name": "Run A", "config": {"workflow_id": str(wf_a["id"])}}], "edges": []},
        )
        wf_a["dag_definition"]["nodes"][0]["config"]["workflow_id"] = str(wf_b["id"])
        db_session.set(workflow_service.WORKFLOWS, wf_a["id"], wf_a)
        done = await _run(db_session, wf_a)
        assert done["status"] == WorkflowExecutionStatus.FAILED.value
        assert "cycle" in (done["error_message"] or "").lower()


# ─── Agent node prompt templates ──────────────────────────────


class TestAgentNodePromptTemplate:
    async def test_config_prompt_renders_with_input_and_upstream(
        self, db_session, ws, plain_agent, monkeypatch
    ):
        seen = []

        async def fake(db, request, **kwargs):
            seen.append([m.content for m in request.messages])
            return _plain_response("done")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake)
        wf = await _make_workflow(
            db_session,
            ws,
            "Prompt Template Flow",
            {
                "nodes": [
                    {
                        "id": "a1",
                        "type": "agent",
                        "name": "Plain Agent",
                        "config": {"prompt": "Classify this ticket as {type: billing|product|other}: {{input}}"},
                    },
                    {
                        "id": "a2",
                        "type": "agent",
                        "name": "Plain Agent",
                        "config": {"prompt": "Follow up on: {{a1.response}}"},
                    },
                ],
                "edges": [{"source": "a1", "target": "a2"}],
            },
        )
        done = await _run(db_session, wf, input_data={"input": "my bill is wrong"})
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert len(seen) == 2
        assert seen[0][-1] == "Classify this ticket as {type: billing|product|other}: my bill is wrong"
        assert seen[1][-1] == "Follow up on: done"


# ─── Acceptance shape: agent tool + condition + prompt ────────


class TestAcceptanceWorkflow:
    async def test_agent_tool_condition_prompt_end_to_end(
        self, db_session, ws, agent, monkeypatch
    ):
        """The Phase 6 acceptance workflow: an agent node that calls a
        tool, a condition node branching on its answer, and a prompt node
        that renders the outcome. The trace shows the tool call with
        tokens and cost."""
        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append(request)
            if len(calls) == 1:
                return _raw_response(tool_calls=[_tool_call("calculator", {"expression": "2+3"})])
            return _raw_response(content="The total is 5.")

        async def fake_plain(db, request, **kwargs):
            return _plain_response("noted")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)

        # The plain agent used by the branch nodes.
        plain = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(
                name="Plain Agent",
                system_prompt="You are a test agent.",
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
            ),
        )
        plain["status"] = AgentStatus.ACTIVE.value
        db_session.set(agent_service.AGENTS, plain["id"], plain)

        wf = await _make_workflow(
            db_session,
            ws,
            "Acceptance Flow",
            {
                "nodes": [
                    {"id": "calc", "type": "agent", "name": "Phase6 Agent"},
                    {
                        "id": "is_five",
                        "type": "condition",
                        "name": "Is five?",
                        "config": {
                            "expression": {
                                "left": "{{calc.response}}",
                                "operator": "contains",
                                "right": "5",
                            }
                        },
                    },
                    {"id": "yes", "type": "agent", "name": "Yes", "config": {"agent_id": str(plain["id"])}},
                    {"id": "no", "type": "agent", "name": "No", "config": {"agent_id": str(plain["id"])}},
                    {
                        "id": "summary",
                        "type": "prompt",
                        "name": "Summary",
                        "config": {"prompt": "Outcome: {{calc.response}}"},
                    },
                ],
                "edges": [
                    {"source": "calc", "target": "is_five"},
                    {"source": "is_five", "target": "yes", "condition": "true"},
                    {"source": "is_five", "target": "no", "condition": "false"},
                    {"source": "yes", "target": "summary"},
                    {"source": "no", "target": "summary"},
                ],
            },
        )

        done = await _run(db_session, wf, input_data={"input": "What is 2+3?"})
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = done["output_data"]["results"]
        assert results["calc"]["response"] == "The total is 5."
        assert results["is_five"]["result"] is True
        assert results["yes"]["response"] == "noted"
        assert results["no"] == {"skipped": True}
        assert results["summary"]["text"] == "Outcome: The total is 5."

        # The agent sub-run is linked to this workflow execution, and its
        # trace shows the tool call with tokens and cost.
        from app.services import run_store

        runs = db_session.query(run_store.RUNS, "execution_id", str(done["id"]))
        assert len(runs) >= 1
        run = runs[0]
        assert run["status"] == "completed"
        assert run["prompt_tokens"] == 20
        assert run["completion_tokens"] == 10
        assert run["cost_usd"] == pytest.approx(0.0002)
        steps = await run_store.list_steps(db_session, run["id"])
        tool_steps = [s for s in steps if s["kind"] == "tool"]
        assert len(tool_steps) == 1
        assert tool_steps[0]["tool_name"] == "calculator"
        assert tool_steps[0]["tool_version"] == 1

        nodes = await _nodes(db_session, done["id"])
        assert nodes["No"]["status"] == NodeStatus.SKIPPED.value
        assert "response" in done["output_data"]["results"]["yes"]


# ─── Validation + leftovers ────────────────────────────────────


class TestNodeValidation:
    def test_validate_dag_rejects_bad_node_configs(self):
        errors = workflow_service.validate_dag(
            {
                "nodes": [
                    {"id": "c1", "type": "condition", "name": "C", "config": {"expression": {"left": "x", "operator": "bogus"}}},
                    {"id": "l1", "type": "loop", "name": "L", "config": {}},
                    {"id": "p1", "type": "prompt", "name": "P", "config": {}},
                    {"id": "s1", "type": "sub_workflow", "name": "S", "config": {}},
                ],
                "edges": [],
            }
        )
        assert any("unknown condition operator" in e for e in errors)
        assert any("loop node needs config.items" in e for e in errors)
        assert any("loop node needs a body" in e for e in errors)
        assert any("prompt node needs config.prompt_id" in e for e in errors)
        assert any("sub-workflow node needs config.workflow_id" in e for e in errors)

    def test_validate_dag_rejects_condition_label_from_non_condition(self):
        errors = workflow_service.validate_dag(
            {
                "nodes": [
                    {"id": "a1", "type": "agent", "name": "A"},
                    {"id": "a2", "type": "agent", "name": "B"},
                ],
                "edges": [{"source": "a1", "target": "a2", "condition": "true"}],
            }
        )
        assert any("condition label only makes sense" in e for e in errors)

    async def test_unknown_node_type_fails_at_save(self, db_session, ws):
        # C1: the node registry is the source of truth. A type that is
        # not in the registry fails validation at save time with its
        # name, instead of being saved and skipped at run time.
        with pytest.raises(workflow_service.InvalidDAGError) as excinfo:
            await _make_workflow(
                db_session,
                ws,
                "Unknown Flow",
                {"nodes": [{"id": "m1", "type": "mystery", "name": "Mystery"}], "edges": []},
            )
        assert "mystery" in str(excinfo.value)


# ─── C3: agent node sub-slots ─────────────────────────────────────


class TestAgentSubSlots:
    """C3: an agent node carries its own model, memory, and tool set.

    The slots are config on the agent node, not graph nodes: the engine
    runs one agent node and costs it on one run row.
    """

    def _echo_plain(self, monkeypatch):
        """Plain gateway that answers with the requested model echoed back.

        The fake's model is the model the gateway was asked for, so the
        run row's ``_model`` proves which model the node actually used.
        """
        from datetime import datetime, timezone

        from app.models.mcp import LLMProvider
        from app.schemas.mcp import ChatCompletionResponse

        async def fake(db, request, **kwargs):
            return ChatCompletionResponse(
                id="chatcmpl-fake",
                model=request.model,
                provider=LLMProvider.ANTHROPIC,
                choices=[{"index": 0, "message": {"role": "assistant", "content": "done"}, "finish_reason": "stop"}],
                usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                cost_usd=0.0001,
                created=datetime.now(timezone.utc),
            )

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake)

    async def test_model_override_runs_on_override_model(
        self, db_session, ws, plain_agent, monkeypatch
    ):
        seen = []

        async def capture_plain(db, request, **kwargs):
            seen.append(request)
            return _plain_response("done")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", capture_plain)
        wf = await _make_workflow(
            db_session,
            ws,
            "Override Flow",
            {
                "nodes": [
                    {
                        "id": "a1",
                        "type": "agent",
                        "name": "Plain Agent",
                        "config": {
                            "agent_id": str(plain_agent["id"]),
                            "model_override": {"provider": "anthropic", "model": "claude-sonnet-4-5"},
                        },
                    }
                ],
                "edges": [],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        # The gateway was asked for the override model, not the agent row's.
        assert seen and seen[0].model == "claude-sonnet-4-5"
        # The graph row records the model that actually ran.
        nodes = await _nodes(db_session, done["id"])
        assert nodes["Plain Agent"]["model_name"] == "claude-sonnet-4-5"
        assert nodes["Plain Agent"]["model_provider"] == "anthropic"

    async def test_model_override_recorded_on_run_row(
        self, db_session, ws, plain_agent, monkeypatch
    ):
        self._echo_plain(monkeypatch)
        wf = await _make_workflow(
            db_session,
            ws,
            "Override Row Flow",
            {
                "nodes": [
                    {
                        "id": "a1",
                        "type": "agent",
                        "name": "Plain Agent",
                        "config": {
                            "agent_id": str(plain_agent["id"]),
                            "model_override": {"provider": "anthropic", "model": "claude-sonnet-4-5"},
                        },
                    }
                ],
                "edges": [],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        run = await run_store.get_run_by_execution(db_session, done["id"])
        assert run is not None
        assert run.get("_model") == "claude-sonnet-4-5"
        assert run.get("_provider") == "anthropic"

    async def test_memory_off_stores_no_turn(self, db_session, ws, plain_agent, fake_plain):
        fake_plain("done")
        wf = await _make_workflow(
            db_session,
            ws,
            "Memory Off Flow",
            {
                "nodes": [
                    {
                        "id": "a1",
                        "type": "agent",
                        "name": "Plain Agent",
                        "config": {
                            "agent_id": str(plain_agent["id"]),
                            "memory": {"mode": "off"},
                        },
                    }
                ],
                "edges": [],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        entries = await memory_service.list_session_memory(
            db_session, f"workflow-{done['id']}", agent_id=str(plain_agent["id"])
        )
        assert entries == []

    async def test_memory_mode_off_skips_store_while_session_stores(
        self, db_session, ws, plain_agent, fake_plain
    ):
        """The mode reaches the runtime: off stores nothing, session stores the turn."""
        from app.services.execution_engine import _effective_agent_for_node

        fake_plain("hello back")
        effective_off, _ = _effective_agent_for_node(
            plain_agent, {"memory": {"mode": "off"}}, {}
        )
        result = await agent_runtime.run_agent(
            db_session, effective_off, "hi", session_id="mem-off", user_id="u1"
        )
        assert result["status"] == "completed"
        assert (
            await memory_service.list_session_memory(
                db_session, "mem-off", agent_id=str(plain_agent["id"])
            )
            == []
        )
        effective_on, _ = _effective_agent_for_node(
            plain_agent, {"memory": {"mode": "session"}}, {}
        )
        result = await agent_runtime.run_agent(
            db_session, effective_on, "hi", session_id="mem-on", user_id="u1"
        )
        assert result["status"] == "completed"
        entries = await memory_service.list_session_memory(
            db_session, "mem-on", agent_id=str(plain_agent["id"])
        )
        assert len(entries) == 2
        assert {e["role"] for e in entries} == {"user", "assistant"}

    async def test_empty_tool_override_runs_with_no_tools(
        self, db_session, ws, agent, monkeypatch
    ):
        raw_calls = []

        async def fake_raw(db, request, **kwargs):
            raw_calls.append(request)
            if len(raw_calls) == 1:
                return _raw_response(tool_calls=[_tool_call("calculator", {"expression": "2+3"})])
            return _raw_response(content="The total is 5.")

        async def fake_plain(db, request, **kwargs):
            return _plain_response("done")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)
        wf = await _make_workflow(
            db_session,
            ws,
            "No Tools Flow",
            {
                "nodes": [
                    {
                        "id": "a1",
                        "type": "agent",
                        "name": "Phase6 Agent",
                        "config": {"agent_id": str(agent["id"]), "tool_ids": []},
                    }
                ],
                "edges": [],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        # No tool schemas were built, so the tool path never ran.
        assert raw_calls == []
        steps = await run_store.list_steps(
            db_session, (await run_store.get_run_by_execution(db_session, done["id"]))["id"]
        )
        assert all(s.get("kind") != "tool" for s in steps)

        # Positive control: the same agent without the override does call
        # the calculator, so the empty list is what silenced it.
        wf2 = await _make_workflow(
            db_session,
            ws,
            "Tools Flow",
            {
                "nodes": [
                    {
                        "id": "a1",
                        "type": "agent",
                        "name": "Phase6 Agent",
                        "config": {"agent_id": str(agent["id"])},
                    }
                ],
                "edges": [],
            },
        )
        done2 = await _run(db_session, wf2)
        assert done2["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert len(raw_calls) >= 1

    async def test_deleted_tool_id_in_override_fails_at_save(
        self, db_session, ws, plain_agent
    ):
        with pytest.raises(workflow_service.InvalidDAGError) as excinfo:
            await _make_workflow(
                db_session,
                ws,
                "Bad Tool Flow",
                {
                    "nodes": [
                        {
                            "id": "a1",
                            "type": "agent",
                            "name": "Plain Agent",
                            "config": {
                                "agent_id": str(plain_agent["id"]),
                                "tool_ids": ["missing-tool-id"],
                            },
                        }
                    ],
                    "edges": [],
                },
            )
        assert "missing-tool-id" in str(excinfo.value)

    def test_validate_dag_rejects_bad_subslots(self):
        errors = workflow_service.validate_dag(
            {
                "nodes": [
                    {
                        "id": "a1",
                        "type": "agent",
                        "name": "A",
                        "config": {"model_override": {"provider": "bogus", "model": "x"}},
                    },
                    {
                        "id": "a2",
                        "type": "agent",
                        "name": "B",
                        "config": {"memory": {"mode": "sometimes"}},
                    },
                    {
                        "id": "a3",
                        "type": "agent",
                        "name": "C",
                        "config": {"memory": {"max_turns": 0}},
                    },
                    {
                        "id": "a4",
                        "type": "agent",
                        "name": "D",
                        "config": {"tool_ids": "not-a-list"},
                    },
                ],
                "edges": [],
            }
        )
        assert any("unknown model provider 'bogus'" in e for e in errors)
        assert any("memory.mode must be session, workspace or off" in e for e in errors)
        assert any("memory.max_turns must be between 1 and 50" in e for e in errors)
        assert any("tool_ids must be a list of tool ids" in e for e in errors)
