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
from app.core.enums import (
    AgentStatus,
    NodeStatus,
    ToolAuthType,
    ToolType,
    WorkflowExecutionStatus,
    WorkflowStatus,
)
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
from tests.gateway_fake import record_ledger_row

# ─── Scripted gateway ─────────────────────────────────────────


def _plain_response(content, prompt=10, completion=5, cost=0.0001):
    from datetime import datetime, timezone

    from app.core.enums import LLMProvider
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
        # Save-time rejection now: the gate never reaches the walker,
        # so the run cannot fail halfway through the loop's iterations.
        fake_plain('["a"]')
        with pytest.raises(workflow_service.InvalidDAGError, match="not supported inside"):
            await _make_workflow(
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
                resp = _raw_response(tool_calls=[_tool_call("calculator", {"expression": "2+3"})])
            else:
                resp = _raw_response(content="The total is 5.")
            record_ledger_row(db, request, resp, kwargs)
            return resp

        async def fake_plain(db, request, **kwargs):
            resp = _plain_response("noted")
            record_ledger_row(db, request, resp, kwargs)
            return resp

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

        from app.core.enums import LLMProvider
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


# ─── C4: new engine nodes ─────────────────────────────────────
# Switch, merge, orchestrator, guardrail, transform, wait, deliver,
# plus router mode and tool-level approval on agent nodes.


def _transform_node(nid, name, items, drop_others=True):
    return {
        "id": nid,
        "type": "transform",
        "name": name,
        "config": {
            "fields": [{"key": "items", "value": items}],
            "drop_others": drop_others,
        },
    }


def _marker_transform(nid, name, marker):
    return {
        "id": nid,
        "type": "transform",
        "name": name,
        "config": {
            "fields": [{"key": "branch", "value": marker}],
            "drop_others": True,
        },
    }


def _switch_dag():
    return {
        "nodes": [
            {
                "id": "sw",
                "type": "switch",
                "name": "Size switch",
                "config": {
                    "cases": [
                        {"label": "big", "expression": {"operator": "equals", "left": "{{input.size}}", "right": "big"}},
                        {"label": "medium", "expression": {"operator": "equals", "left": "{{input.size}}", "right": "medium"}},
                        {"label": "small", "expression": {"operator": "equals", "left": "{{input.size}}", "right": "small"}},
                    ],
                },
            },
            _marker_transform("t-big", "Big branch", "big"),
            _marker_transform("t-medium", "Medium branch", "medium"),
            _marker_transform("t-small", "Small branch", "small"),
            _marker_transform("t-default", "Default branch", "default"),
        ],
        "edges": [
            {"source": "trigger", "target": "sw"},
            {"source": "sw", "target": "t-big", "label": "big"},
            {"source": "sw", "target": "t-medium", "label": "medium"},
            {"source": "sw", "target": "t-small", "label": "small"},
            {"source": "sw", "target": "t-default", "label": "default"},
        ],
    }


class TestSwitchNodes:
    @pytest.mark.parametrize(
        "size,expected",
        [("big", "Big branch"), ("medium", "Medium branch"), ("small", "Small branch"), ("huge", "Default branch")],
    )
    async def test_routes_to_matching_case(self, db_session, ws, size, expected):
        wf = await _make_workflow(db_session, ws, "Switch", _switch_dag())
        execution = await _run(db_session, wf, input_data={"size": size})
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = (execution.get("output_data") or {}).get("results") or {}
        assert results["sw"]["label"] == ("default" if size == "huge" else size)
        nodes = await _nodes(db_session, execution["id"])
        assert nodes[expected]["status"] == NodeStatus.COMPLETED.value
        assert nodes[expected]["output_data"]["branch"] == (
            "default" if size == "huge" else size
        )
        for name in ("Big branch", "Medium branch", "Small branch", "Default branch"):
            if name != expected:
                assert nodes[name]["status"] == NodeStatus.SKIPPED.value

    def test_no_cases_fails_validation(self):
        errors = workflow_service.validate_dag(
            {
                "nodes": [{"id": "sw", "type": "switch", "name": "S", "config": {"cases": []}}],
                "edges": [],
            }
        )
        assert any("at least one case" in e for e in errors)

    def test_duplicate_case_labels_fail_validation(self):
        errors = workflow_service.validate_dag(
            {
                "nodes": [
                    {
                        "id": "sw",
                        "type": "switch",
                        "name": "S",
                        "config": {
                            "cases": [
                                {"label": "a", "expression": "true"},
                                {"label": "a", "expression": "false"},
                            ]
                        },
                    }
                ],
                "edges": [],
            }
        )
        assert any("labels must be unique" in e for e in errors)

    def test_label_from_non_switch_fails_validation(self):
        errors = workflow_service.validate_dag(
            {
                "nodes": [
                    {"id": "t1", "type": "transform", "name": "T", "config": {"fields": [{"key": "a", "value": 1}]}},
                    {"id": "t2", "type": "transform", "name": "U", "config": {"fields": [{"key": "a", "value": 1}]}},
                ],
                "edges": [{"source": "t1", "target": "t2", "label": "big"}],
            }
        )
        assert any("label only makes sense from a switch node" in e for e in errors)


class TestMergeNodes:
    def _dag(self, mode, wait_for_all=True, join_key=None):
        config = {"mode": mode, "wait_for_all": wait_for_all}
        if join_key:
            config["join_key"] = join_key
        return {
            "nodes": [
                _transform_node("b1", "Branch one", ["a", "b"]),
                _transform_node("b2", "Branch two", ["1", "2"]),
                {"id": "m", "type": "merge", "name": "Merge", "config": config},
            ],
            "edges": [
                {"source": "trigger", "target": "b1"},
                {"source": "trigger", "target": "b2"},
                {"source": "b1", "target": "m"},
                {"source": "b2", "target": "m"},
            ],
        }

    async def test_append_stacks_items(self, db_session, ws):
        wf = await _make_workflow(db_session, ws, "Merge append", self._dag("append"))
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = (execution.get("output_data") or {}).get("results") or {}
        assert results["m"]["items"] == ["a", "b", "1", "2"]
        assert results["m"]["count"] == 4

    async def test_zip_combines_by_position(self, db_session, ws):
        wf = await _make_workflow(db_session, ws, "Merge zip", self._dag("zip"))
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = (execution.get("output_data") or {}).get("results") or {}
        assert results["m"]["items"] == [["a", "1"], ["b", "2"]]

    async def test_join_matches_on_field(self, db_session, ws):
        dag = {
            "nodes": [
                _transform_node("b1", "Branch one", [{"id": 1, "v": "a"}, {"id": 2, "v": "b"}]),
                _transform_node("b2", "Branch two", [{"id": 2, "v": "two"}, {"id": 1, "v": "one"}]),
                {"id": "m", "type": "merge", "name": "Merge", "config": {"mode": "join", "join_key": "id"}},
            ],
            "edges": [
                {"source": "trigger", "target": "b1"},
                {"source": "trigger", "target": "b2"},
                {"source": "b1", "target": "m"},
                {"source": "b2", "target": "m"},
            ],
        }
        wf = await _make_workflow(db_session, ws, "Merge join", dag)
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = (execution.get("output_data") or {}).get("results") or {}
        joined = results["m"]["items"]
        assert len(joined) == 2
        assert {row["id"] for row in joined} == {1, 2}
        assert joined[0]["left"]["v"] == "a"
        assert joined[0]["right"]["v"] == "one"

    def _branch_dag(self, wait_for_all):
        return {
            "nodes": [
                {
                    "id": "c",
                    "type": "condition",
                    "name": "Flag?",
                    "config": {"expression": {"operator": "equals", "left": "{{input.flag}}", "right": "yes"}},
                },
                _transform_node("b1", "Branch one", ["a"]),
                _transform_node("b2", "Branch two", ["1"]),
                {"id": "m", "type": "merge", "name": "Merge", "config": {"mode": "append", "wait_for_all": wait_for_all}},
            ],
            "edges": [
                {"source": "trigger", "target": "c"},
                {"source": "trigger", "target": "b1"},
                {"source": "c", "target": "b2", "condition": "true"},
                {"source": "b1", "target": "m"},
                {"source": "b2", "target": "m"},
            ],
        }

    async def test_wait_for_all_true_runs_on_resolved_branches(self, db_session, ws):
        # A skipped branch counts as arrived empty: the merge waits
        # until every branch has resolved, then merges what arrived
        # instead of never firing.
        wf = await _make_workflow(db_session, ws, "Merge wait", self._branch_dag(True))
        execution = await _run(db_session, wf, input_data={"flag": "no"})
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = (execution.get("output_data") or {}).get("results") or {}
        assert results["m"]["items"] == ["a"]

    async def test_wait_for_all_false_runs_on_first_branch(self, db_session, ws):
        wf = await _make_workflow(db_session, ws, "Merge nowait", self._branch_dag(False))
        execution = await _run(db_session, wf, input_data={"flag": "no"})
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = (execution.get("output_data") or {}).get("results") or {}
        assert results["m"]["items"] == ["a"]


class TestRouterMode:
    def _dag(self, edge_labels):
        edges = [{"source": "trigger", "target": "a1"}]
        for label in edge_labels:
            edges.append({"source": "a1", "target": f"t-{label}", "label": label})
        return {
            "nodes": [
                {
                    "id": "a1",
                    "type": "agent",
                    "name": "Router",
                    "config": {
                        "prompt": "a customer asks for a refund",
                        "router": True,
                        "scenarios": ["refund", "upgrade", "other"],
                    },
                },
                *[_marker_transform(f"t-{label}", f"{label.title()} branch", label) for label in edge_labels],
            ],
            "edges": edges,
        }

    async def test_router_follows_scenario_edge(self, db_session, ws, plain_agent, fake_plain):
        fake_plain("refund")
        wf = await _make_workflow(
            db_session, ws, "Router",
            {
                "nodes": [
                    {
                        "id": "a1",
                        "type": "agent",
                        "name": "Router",
                        "config": {
                            "agent_id": plain_agent["id"],
                            "prompt": "a customer asks for a refund",
                            "router": True,
                            "scenarios": ["refund", "upgrade", "other"],
                        },
                    },
                    _marker_transform("t-refund", "Refund branch", "refund"),
                    _marker_transform("t-upgrade", "Upgrade branch", "upgrade"),
                    _marker_transform("t-other", "Other branch", "other"),
                ],
                "edges": [
                    {"source": "trigger", "target": "a1"},
                    {"source": "a1", "target": "t-refund", "label": "refund"},
                    {"source": "a1", "target": "t-upgrade", "label": "upgrade"},
                    {"source": "a1", "target": "t-other", "label": "other"},
                ],
            },
        )
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = (execution.get("output_data") or {}).get("results") or {}
        assert results["a1"]["router_label"] == "refund"
        nodes = await _nodes(db_session, execution["id"])
        assert nodes["Refund branch"]["status"] == NodeStatus.COMPLETED.value
        assert nodes["Upgrade branch"]["status"] == NodeStatus.SKIPPED.value
        assert nodes["Other branch"]["status"] == NodeStatus.SKIPPED.value

    async def test_router_label_with_no_edge_fails(self, db_session, ws, plain_agent, fake_plain):
        fake_plain("refund")
        wf = await _make_workflow(
            db_session, ws, "Router no edge",
            {
                "nodes": [
                    {
                        "id": "a1",
                        "type": "agent",
                        "name": "Router",
                        "config": {
                            "agent_id": plain_agent["id"],
                            "prompt": "a customer asks for a refund",
                            "router": True,
                            "scenarios": ["refund", "upgrade", "other"],
                        },
                    },
                    _marker_transform("t-upgrade", "Upgrade branch", "upgrade"),
                ],
                "edges": [
                    {"source": "trigger", "target": "a1"},
                    {"source": "a1", "target": "t-upgrade", "label": "upgrade"},
                ],
            },
        )
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.FAILED.value
        assert "refund" in (execution.get("error_message") or "")

    async def test_router_reply_matching_no_scenario_fails(self, db_session, ws, plain_agent, fake_plain):
        fake_plain("gibberish and nothing else")
        wf = await _make_workflow(
            db_session, ws, "Router gibberish",
            {
                "nodes": [
                    {
                        "id": "a1",
                        "type": "agent",
                        "name": "Router",
                        "config": {
                            "agent_id": plain_agent["id"],
                            "prompt": "a customer asks for a refund",
                            "router": True,
                            "scenarios": ["refund", "upgrade", "other"],
                        },
                    },
                    _marker_transform("t-refund", "Refund branch", "refund"),
                ],
                "edges": [
                    {"source": "trigger", "target": "a1"},
                    {"source": "a1", "target": "t-refund", "label": "refund"},
                ],
            },
        )
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.FAILED.value
        assert "matches no scenario" in (execution.get("error_message") or "")


def _approval_script(monkeypatch):
    """Gateway: ask for the calculator until the run has tool history,
    then answer. Stateless per run, so a fresh re-run re-asks."""

    async def fake_raw(db, request, **kwargs):
        messages = request.messages or []
        has_tool_history = any(
            getattr(m, "role", "") == "tool" or bool(getattr(m, "tool_calls", None))
            for m in messages
        )
        if has_tool_history:
            return _raw_response("The answer is 4.")
        return _raw_response(
            "", tool_calls=[_tool_call("calculator", {"expression": "2+2"})]
        )

    async def fake_plain(db, request, **kwargs):
        return _plain_response("The answer is 4.")

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)
    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)


def _approval_dag(agent_id, tool_id):
    return {
        "nodes": [
            {
                "id": "a1",
                "type": "agent",
                "name": "Calc agent",
                "config": {
                    "agent_id": agent_id,
                    "prompt": "what is 2+2?",
                    "tools_requiring_approval": [tool_id],
                },
            },
            _marker_transform("done", "Done", "done"),
        ],
        "edges": [
            {"source": "trigger", "target": "a1"},
            {"source": "a1", "target": "done"},
        ],
    }


class TestToolLevelApproval:
    async def test_approve_runs_tool_once_with_exact_params(
        self, db_session, ws, agent, calculator, monkeypatch
    ):
        _approval_script(monkeypatch)
        wf = await _make_workflow(
            db_session, ws, "Approval", _approval_dag(agent["id"], calculator["id"])
        )
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.AWAITING_APPROVAL.value
        parked_run_id = (execution.get("snapshot") or {}).get("pending_agent_run_id")
        assert parked_run_id
        parked_run = await run_store.get_run(db_session, parked_run_id)
        pending = parked_run.get("pending_approval") or {}
        assert pending.get("tool") == "calculator"
        assert pending.get("args") == {"expression": "2+2"}

        execution = await workflow_service.approve_execution(
            db_session, execution, decision={"decision": "approve"}
        )
        from app.services.execution_engine import run_workflow_execution

        await run_workflow_execution(db_session, execution["id"])
        execution = await workflow_service.get_execution(db_session, execution["id"])
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = (execution.get("output_data") or {}).get("results") or {}
        assert results["a1"]["response"] == "The answer is 4."
        steps = await run_store.list_steps(db_session, parked_run_id)
        tool_steps = [s for s in steps if s.get("kind") == "tool" and s.get("tool_name") == "calculator"]
        assert len(tool_steps) == 1
        assert tool_steps[0].get("tool_args") == {"expression": "2+2"}
        assert tool_steps[0].get("status") == "completed"

    async def test_deny_feeds_denial_back_to_agent(
        self, db_session, ws, agent, calculator, monkeypatch
    ):
        _approval_script(monkeypatch)
        wf = await _make_workflow(
            db_session, ws, "Approval deny", _approval_dag(agent["id"], calculator["id"])
        )
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.AWAITING_APPROVAL.value
        parked_run_id = (execution.get("snapshot") or {}).get("pending_agent_run_id")
        execution = await workflow_service.approve_execution(
            db_session, execution,
            decision={"decision": "reject", "note": "not now"},
        )
        from app.services.execution_engine import run_workflow_execution

        await run_workflow_execution(db_session, execution["id"])
        execution = await workflow_service.get_execution(db_session, execution["id"])
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = (execution.get("output_data") or {}).get("results") or {}
        assert "4." in (results["a1"].get("response") or "")
        steps = await run_store.list_steps(db_session, parked_run_id)
        tool_steps = [
            s for s in steps
            if s.get("kind") == "tool" and s.get("tool_name") == "calculator"
            and s.get("status") == "completed"
        ]
        assert tool_steps == []
        rejected = [s for s in steps if s.get("kind") == "approval" and s.get("status") == "rejected"]
        assert len(rejected) == 1

    async def test_rerun_reasks(self, db_session, ws, agent, calculator, monkeypatch):
        _approval_script(monkeypatch)
        wf = await _make_workflow(
            db_session, ws, "Approval rerun", _approval_dag(agent["id"], calculator["id"])
        )
        first = await _run(db_session, wf)
        assert first["status"] == WorkflowExecutionStatus.AWAITING_APPROVAL.value
        second = await _run(db_session, wf)
        assert second["status"] == WorkflowExecutionStatus.AWAITING_APPROVAL.value
        assert (second.get("snapshot") or {}).get("pending_agent_run_id")
        assert (second.get("snapshot") or {}).get("pending_agent_run_id") != (
            first.get("snapshot") or {}
        ).get("pending_agent_run_id")


class TestOrchestratorNode:
    @pytest.fixture
    async def orchestrator(self, db_session, ws):
        from app.services import orchestrator_service

        member = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(
                name="Member Agent",
                description="member",
                system_prompt="You are a member.",
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
                temperature=0.2,
                max_tokens=256,
            ),
        )
        member["status"] = AgentStatus.ACTIVE.value
        db_session.set(agent_service.AGENTS, member["id"], member)
        return await orchestrator_service.create_orchestrator(
            db_session,
            ws["id"],
            "C4 Orchestrator",
            members=[{"agent_id": member["id"], "role": "researcher"}],
            strategy="sequential",
        )

    async def test_orchestrator_returns_output_and_links_children(
        self, db_session, ws, orchestrator, fake_plain
    ):
        fake_plain("member result")
        wf = await _make_workflow(
            db_session, ws, "Orch node",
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
        results = (execution.get("output_data") or {}).get("results") or {}
        assert results["o1"]["status"] == "completed"
        assert results["o1"]["run_id"]
        children, _total = await run_store.list_runs(
            db_session, parent_run_id=str(results["o1"]["run_id"])
        )
        assert len(children) >= 1

    async def test_call_depth_4_refused(self, db_session, ws, orchestrator, fake_plain):
        fake_plain("member result")

        async def _chain_workflow(name, child_id=None, with_orch=False):
            if with_orch:
                nodes = [
                    {
                        "id": "o1",
                        "type": "orchestrator",
                        "name": "Orch",
                        "config": {"orchestrator_id": orchestrator["id"], "input": "research this"},
                    }
                ]
                edges = [{"source": "trigger", "target": "o1"}]
            else:
                nodes = [
                    {
                        "id": "s1",
                        "type": "sub_workflow",
                        "name": "Child",
                        "config": {"workflow_id": child_id},
                    }
                ]
                edges = [{"source": "trigger", "target": "s1"}]
            return await _make_workflow(db_session, ws, name, {"nodes": nodes, "edges": edges})

        d = await _chain_workflow("Chain D", with_orch=True)
        c = await _chain_workflow("Chain C", child_id=d["id"])
        b = await _chain_workflow("Chain B", child_id=c["id"])
        a = await _chain_workflow("Chain A", child_id=b["id"])
        execution = await _run(db_session, a)
        assert execution["status"] == WorkflowExecutionStatus.FAILED.value
        assert "call depth exceeded" in (execution.get("error_message") or "")


def _recording_plain(monkeypatch, cost=0.0001):
    """Plain gateway that also writes the llm_calls ledger row, like the
    real gateway does: the guardrail node reads its spend from there."""
    from app.services import mcp_service

    async def fake(db, request, **kwargs):
        db.add(
            mcp_service.LLM_CALLS,
            {
                "workspace_id": kwargs.get("workspace_id"),
                "agent_id": kwargs.get("agent_id"),
                "execution_id": kwargs.get("execution_id"),
                "provider": "groq",
                "model_name": "llama-3.3-70b-versatile",
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 15,
                "cost_usd": cost,
            },
        )
        return _plain_response("hello", cost=cost)

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake)


class TestGuardrailNode:
    async def test_spend_over_cap_stops_run(self, db_session, ws, plain_agent, monkeypatch):
        _recording_plain(monkeypatch)
        wf = await _make_workflow(
            db_session, ws, "Guardrail cap",
            {
                "nodes": [
                    {
                        "id": "a1",
                        "type": "agent",
                        "name": "Agent",
                        "config": {"agent_id": plain_agent["id"], "prompt": "hi"},
                    },
                    {"id": "g1", "type": "guardrail", "name": "Cap", "config": {"max_cost_usd": 0.00001}},
                ],
                "edges": [
                    {"source": "trigger", "target": "a1"},
                    {"source": "a1", "target": "g1"},
                ],
            },
        )
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.FAILED.value
        assert "exceeds" in (execution.get("error_message") or "")
        nodes = await _nodes(db_session, execution["id"])
        assert nodes["Cap"]["status"] == NodeStatus.FAILED.value

    async def test_under_cap_passes(self, db_session, ws, plain_agent, monkeypatch):
        _recording_plain(monkeypatch)
        wf = await _make_workflow(
            db_session, ws, "Guardrail pass",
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
        results = (execution.get("output_data") or {}).get("results") or {}
        assert results["g1"]["passed"] is True

    async def test_block_on_pii_stops_run(self, db_session, ws):
        wf = await _make_workflow(
            db_session, ws, "Guardrail PII",
            {
                "nodes": [
                    {
                        "id": "g1",
                        "type": "guardrail",
                        "name": "PII",
                        "config": {"block_on_pii": True, "input": "SSN is 123-45-6789"},
                    },
                ],
                "edges": [{"source": "trigger", "target": "g1"}],
            },
        )
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.FAILED.value
        assert "personal data" in (execution.get("error_message") or "")

    def test_bad_caps_fail_validation(self):
        errors = workflow_service.validate_dag(
            {
                "nodes": [
                    {"id": "g1", "type": "guardrail", "name": "G", "config": {"max_cost_usd": 0}},
                    {"id": "g2", "type": "guardrail", "name": "H", "config": {"max_tokens": -5}},
                ],
                "edges": [],
            }
        )
        assert any("max_cost_usd must be greater than 0" in e for e in errors)
        assert any("max_tokens must be greater than 0" in e for e in errors)


class TestTransformNode:
    async def test_fields_set_from_templates(self, db_session, ws):
        wf = await _make_workflow(
            db_session, ws, "Transform",
            {
                "nodes": [
                    {
                        "id": "t1",
                        "type": "transform",
                        "name": "Set",
                        "config": {
                            "fields": [{"key": "greeting", "value": "hello {{input.name}}"}],
                            "drop_others": True,
                        },
                    },
                ],
                "edges": [{"source": "trigger", "target": "t1"}],
            },
        )
        execution = await _run(db_session, wf, input_data={"name": "Azhar"})
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = (execution.get("output_data") or {}).get("results") or {}
        assert results["t1"] == {"greeting": "hello Azhar"}

    async def test_drop_others_false_keeps_input(self, db_session, ws):
        wf = await _make_workflow(
            db_session, ws, "Transform keep",
            {
                "nodes": [
                    _transform_node("b1", "Branch one", ["a"]),
                    {
                        "id": "t1",
                        "type": "transform",
                        "name": "Set",
                        "config": {
                            "fields": [{"key": "extra", "value": "yes"}],
                            "drop_others": False,
                        },
                    },
                ],
                "edges": [
                    {"source": "trigger", "target": "b1"},
                    {"source": "b1", "target": "t1"},
                ],
            },
        )
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = (execution.get("output_data") or {}).get("results") or {}
        assert results["t1"]["items"] == ["a"]
        assert results["t1"]["extra"] == "yes"


class TestWaitNode:
    async def test_one_second_wait_delays_next_node(self, db_session, ws):
        import time as _time

        wf = await _make_workflow(
            db_session, ws, "Wait",
            {
                "nodes": [
                    {"id": "w1", "type": "wait", "name": "Pause", "config": {"seconds": 1}},
                    _marker_transform("done", "Done", "done"),
                ],
                "edges": [
                    {"source": "trigger", "target": "w1"},
                    {"source": "w1", "target": "done"},
                ],
            },
        )
        started = _time.monotonic()
        execution = await _run(db_session, wf)
        elapsed = _time.monotonic() - started
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert elapsed >= 0.9
        nodes = await _nodes(db_session, execution["id"])
        assert nodes["Pause"]["output_data"]["waited_seconds"] == 1


class TestDeliverNode:
    async def test_slack_posts_to_webhook(self, db_session, ws, monkeypatch):
        import httpx as _httpx

        posted = {}

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, **kwargs):
                posted["url"] = url
                posted["json"] = kwargs.get("json")
                posted["content"] = kwargs.get("content")

                class Resp:
                    status_code = 200

                return Resp()

        monkeypatch.setattr(_httpx, "AsyncClient", FakeClient)
        wf = await _make_workflow(
            db_session, ws, "Deliver slack",
            {
                "nodes": [
                    {
                        "id": "d1",
                        "type": "deliver",
                        "name": "Notify",
                        "config": {
                            "channel": "slack",
                            "target": "https://hooks.slack.com/services/T/B/xxx",
                            "message": "run done for {{input.name}}",
                        },
                    },
                ],
                "edges": [{"source": "trigger", "target": "d1"}],
            },
        )
        execution = await _run(db_session, wf, input_data={"name": "Azhar"})
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert posted["url"] == "https://93.184.216.34/services/T/B/xxx"
        assert posted["json"]["text"] == "run done for Azhar"

    def test_email_without_smtp_fails_validation(self):
        errors = workflow_service.validate_dag(
            {
                "nodes": [
                    {
                        "id": "d1",
                        "type": "deliver",
                        "name": "Mail",
                        "config": {"channel": "email", "target": "a@example.com", "message": "hi"},
                    },
                ],
                "edges": [],
            }
        )
        assert any("email configured in Settings" in e for e in errors)

    async def test_artifact_writes_row_with_run_id(self, db_session, ws):
        from app.services import artifact_service

        wf = await _make_workflow(
            db_session, ws, "Deliver artifact",
            {
                "nodes": [
                    {
                        "id": "d1",
                        "type": "deliver",
                        "name": "Save",
                        "config": {"channel": "artifact", "target": "run-output", "message": "hello"},
                    },
                ],
                "edges": [{"source": "trigger", "target": "d1"}],
            },
        )
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = (execution.get("output_data") or {}).get("results") or {}
        artifact_id = results["d1"]["artifact_id"]
        artifact = await artifact_service.get_artifact_by_id(db_session, artifact_id)
        assert artifact is not None
        assert (artifact.get("artifact_metadata") or {}).get("run_id") == str(execution["id"])

    async def test_reply_sets_output(self, db_session, ws):
        wf = await _make_workflow(
            db_session, ws, "Deliver reply",
            {
                "nodes": [
                    {
                        "id": "d1",
                        "type": "deliver",
                        "name": "Reply",
                        "config": {"channel": "reply", "message": "done {{input.name}}"},
                    },
                ],
                "edges": [{"source": "trigger", "target": "d1"}],
            },
        )
        execution = await _run(db_session, wf, input_data={"name": "Azhar"})
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = (execution.get("output_data") or {}).get("results") or {}
        assert results["d1"]["reply"] == "done Azhar"


class TestC4Validation:
    def test_orchestrator_needs_id(self):
        errors = workflow_service.validate_dag(
            {"nodes": [{"id": "o1", "type": "orchestrator", "name": "O", "config": {}}], "edges": []}
        )
        assert any("orchestrator_id" in e for e in errors)

    def test_merge_bad_mode(self):
        errors = workflow_service.validate_dag(
            {"nodes": [{"id": "m", "type": "merge", "name": "M", "config": {"mode": "sideways"}}], "edges": []}
        )
        assert any("merge mode must be append, zip or join" in e for e in errors)

    def test_wait_needs_seconds_or_until(self):
        errors = workflow_service.validate_dag(
            {"nodes": [{"id": "w", "type": "wait", "name": "W", "config": {}}], "edges": []}
        )
        assert any("needs config.seconds or config.until" in e for e in errors)

    def test_deliver_bad_channel(self):
        errors = workflow_service.validate_dag(
            {"nodes": [{"id": "d", "type": "deliver", "name": "D", "config": {"channel": "pigeon"}}], "edges": []}
        )
        assert any("deliver channel must be slack, email, webhook, artifact or reply" in e for e in errors)

    def test_router_needs_scenarios(self):
        errors = workflow_service.validate_dag(
            {
                "nodes": [
                    {"id": "a1", "type": "agent", "name": "R", "config": {"router": True, "scenarios": []}},
                ],
                "edges": [],
            }
        )
        assert any("router mode needs config.scenarios" in e for e in errors)


