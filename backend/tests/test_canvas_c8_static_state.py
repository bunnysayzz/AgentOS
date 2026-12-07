"""Canvas C8: workflow static state, declared flow-state keys, and the
trigger template namespace (plan 6.2).

Covers the validate_dag shape checks for ``state_keys`` and
``write_static``, the ``workflow_static`` store (100-key cap, 4 KB
values), and the engine: a Transform node writes declared state keys
into the run context (``{{state.key}}``), ``write_static`` persists
across runs (``{{static.key}}``), and ``{{trigger.form.name}}`` resolves
on form-triggered runs, including inside an agent prompt.
"""

import json

import pytest

from app.core.db import FirestoreDB
from app.models.agent import AgentStatus
from app.models.workflow import WorkflowExecutionStatus, WorkflowStatus
from app.schemas.agent import AgentCreate
from app.schemas.mcp import ChatCompletionResponse
from app.schemas.workflow import WorkflowCreate
from app.services import (
    agent_runtime,
    agent_service,
    execution_graph_service,
    workflow_service,
)
from app.services.execution_engine import (
    _flatten_template_vars,
    _node_input,
    _render_template,
)


# ─── Fixtures (same shape as test_phase6_workflow_nodes) ─────────


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="C8 WS", description="canvas c8 tests"),
        owner=test_user,
    )


@pytest.fixture
async def plain_agent(db_session: FirestoreDB, ws: dict):
    created = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name="C8 Agent",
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


@pytest.fixture
def capture_gateway(monkeypatch):
    """Scripted gateway that records every chat request's messages."""
    seen: list[list[dict]] = []

    async def fake(db, request, **kwargs):
        from datetime import datetime, timezone

        from app.models.mcp import LLMProvider

        seen.append(
            [
                {"role": m.role, "content": m.content}
                for m in (request.messages or [])
            ]
        )
        return ChatCompletionResponse(
            id="chatcmpl-fake",
            model="llama-3.3-70b-versatile",
            provider=LLMProvider.GROQ,
            choices=[{
                "index": 0,
                "message": {"role": "assistant", "content": "manager"},
                "finish_reason": "stop",
            }],
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            cost_usd=0.0001,
            created=datetime.now(timezone.utc),
        )

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake)
    return seen


async def _make_workflow(db_session, ws, name, dag, trigger_type=None):
    created = await workflow_service.create_workflow(
        db_session,
        ws["id"],
        WorkflowCreate(name=name, dag_definition=dag, trigger_type=trigger_type),
    )
    created["status"] = WorkflowStatus.ACTIVE.value
    db_session.set(workflow_service.WORKFLOWS, created["id"], created)
    return created


async def _run(db_session, workflow, input_data=None, trigger_source=None):
    from app.services.execution_engine import run_workflow_execution

    execution = await workflow_service.create_execution(
        db_session,
        workflow,
        input_data=input_data if input_data is not None else {"input": "test"},
        trigger_source=trigger_source,
    )
    execution = await workflow_service.start_execution(db_session, execution)
    await run_workflow_execution(db_session, execution["id"])
    return await workflow_service.get_execution(db_session, execution["id"])


async def _outputs(db_session, execution_id):
    rows = await execution_graph_service.list_execution_nodes(db_session, execution_id)
    return {r["node_id"]: r for r in rows}


# ─── Template rendering: nested refs ────────────────────────────


class TestNestedTemplateRefs:
    def test_render_resolves_trigger_static_state_and_node_fields(self):
        context = {
            "research": {"response": "manager"},
            "trigger": {"form": {"name": "Acme"}},
            "static": {"counter": 3},
            "state": {"stage": "done"},
        }
        rendered = _render_template(
            "Hi {{trigger.form.name}}, n={{static.counter}} s={{state.stage}} "
            "r={{research.response}}",
            context,
            {"trigger": {"name": "Acme"}},
        )
        assert rendered == "Hi Acme, n=3 s=done r=manager"

    def test_render_leaves_unknown_refs_untouched(self):
        rendered = _render_template(
            "Hello {{trigger.form.missing}} and {{nope.field}}",
            {"trigger": {"form": {"name": "Acme"}}},
            None,
        )
        assert "{{trigger.form.missing}}" in rendered
        assert "{{nope.field}}" in rendered

    def test_node_input_walks_nested_paths(self):
        out = _node_input(
            {"config": {"input": {
                "v": "{{trigger.form.name}}",
                "w": "{{static.counter}}",
            }}},
            {"trigger": {"form": {"name": "Acme"}}, "static": {"counter": 7}},
        )
        assert out == {"v": "Acme", "w": 7}

    def test_flatten_exposes_nested_input_paths(self):
        variables = _flatten_template_vars({}, {"trigger": {"name": "Acme"}})
        assert variables["input.trigger.name"] == "Acme"


# ─── validate_dag: state_keys and write_static ──────────────────


class TestValidateDagStateKeys:
    def _dag(self, **extra):
        dag = {
            "nodes": [
                {"id": "t1", "type": "transform", "name": "T",
                 "config": {"fields": [{"key": "stage", "value": "done"}]}},
            ],
            "edges": [{"source": "trigger", "target": "t1"}],
        }
        dag.update(extra)
        return dag

    def test_valid_state_keys_pass(self):
        errors = workflow_service.validate_dag(
            self._dag(state_keys=[{"key": "stage", "type": "string"}])
        )
        assert errors == []

    def test_state_keys_must_be_a_list(self):
        errors = workflow_service.validate_dag(self._dag(state_keys="stage"))
        assert any("state_keys must be a list" in e for e in errors)

    def test_state_keys_entry_needs_a_key(self):
        errors = workflow_service.validate_dag(self._dag(state_keys=[{"type": "string"}]))
        assert any("needs a non-empty 'key'" in e for e in errors)

    def test_state_keys_duplicate_key_rejected(self):
        errors = workflow_service.validate_dag(self._dag(state_keys=[
            {"key": "stage", "type": "string"},
            {"key": "stage", "type": "number"},
        ]))
        assert any("duplicate key" in e for e in errors)

    def test_state_keys_bad_type_rejected(self):
        errors = workflow_service.validate_dag(
            self._dag(state_keys=[{"key": "stage", "type": "date"}])
        )
        assert any("type must be one of" in e for e in errors)

    def test_write_static_must_be_bool(self):
        dag = self._dag()
        dag["nodes"][0]["config"]["write_static"] = "yes"
        errors = workflow_service.validate_dag(dag)
        assert any("write_static must be true or false" in e for e in errors)

    def test_write_static_bool_passes(self):
        dag = self._dag()
        dag["nodes"][0]["config"]["write_static"] = True
        assert workflow_service.validate_dag(dag) == []


# ─── workflow_static store ─────────────────────────────────────


class TestWorkflowStaticStore:
    def test_round_trip_update_and_delete(self, db_session):
        workflow_service.set_workflow_static(db_session, "wf-1", "counter", 41)
        assert workflow_service.get_workflow_static(db_session, "wf-1") == {"counter": 41}
        workflow_service.set_workflow_static(db_session, "wf-1", "counter", 42)
        assert workflow_service.get_workflow_static(db_session, "wf-1") == {"counter": 42}
        workflow_service.delete_workflow_static(db_session, "wf-1", "counter")
        assert workflow_service.get_workflow_static(db_session, "wf-1") == {}

    def test_empty_key_rejected(self, db_session):
        with pytest.raises(workflow_service.WorkflowError, match="must not be empty"):
            workflow_service.set_workflow_static(db_session, "wf-1", "  ", 1)

    def test_value_over_4kb_rejected(self, db_session):
        with pytest.raises(workflow_service.WorkflowError, match="larger than 4096"):
            workflow_service.set_workflow_static(db_session, "wf-1", "big", "x" * 5000)

    def test_100_key_cap_counts_new_keys_only(self, db_session):
        for i in range(100):
            workflow_service.set_workflow_static(db_session, "wf-1", f"k{i}", i)
        with pytest.raises(workflow_service.WorkflowError, match="100 static keys"):
            workflow_service.set_workflow_static(db_session, "wf-1", "k100", 100)
        # Updating one of the 100 still works.
        workflow_service.set_workflow_static(db_session, "wf-1", "k0", "updated")
        assert workflow_service.get_workflow_static(db_session, "wf-1")["k0"] == "updated"

    def test_keys_are_scoped_per_workflow(self, db_session):
        workflow_service.set_workflow_static(db_session, "wf-1", "k", 1)
        workflow_service.set_workflow_static(db_session, "wf-2", "k", 2)
        assert workflow_service.get_workflow_static(db_session, "wf-1") == {"k": 1}
        assert workflow_service.get_workflow_static(db_session, "wf-2") == {"k": 2}


# ─── Engine: state, static and trigger namespaces ─────────────


class TestEngineNamespaces:
    async def test_transform_writes_declared_state_key_for_downstream(
        self, db_session, ws, plain_agent, capture_gateway
    ):
        wf = await _make_workflow(
            db_session,
            ws,
            "State Flow",
            {
                "state_keys": [{"key": "stage", "type": "string"}],
                "nodes": [
                    {
                        "id": "set_stage",
                        "type": "transform",
                        "name": "Set stage",
                        "config": {"fields": [{"key": "stage", "value": "triaged"}]},
                    },
                    {
                        "id": "read_stage",
                        "type": "transform",
                        "name": "Read stage",
                        "config": {"fields": [{"key": "seen", "value": "{{state.stage}}"}]},
                    },
                ],
                "edges": [
                    {"source": "trigger", "target": "set_stage"},
                    {"source": "set_stage", "target": "read_stage"},
                ],
            },
        )
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        nodes = await _outputs(db_session, execution["id"])
        assert nodes["read_stage"]["output_data"]["seen"] == "triaged"

    async def test_transform_does_not_invent_undeclared_state_keys(
        self, db_session, ws, plain_agent, capture_gateway
    ):
        wf = await _make_workflow(
            db_session,
            ws,
            "Undeclared State",
            {
                "state_keys": [{"key": "stage", "type": "string"}],
                "nodes": [
                    {
                        "id": "set_other",
                        "type": "transform",
                        "name": "Set other",
                        "config": {"fields": [{"key": "other", "value": "x"}]},
                    },
                    {
                        "id": "read_other",
                        "type": "transform",
                        "name": "Read other",
                        "config": {"fields": [{"key": "seen", "value": "{{state.other}}"}]},
                    },
                ],
                "edges": [
                    {"source": "trigger", "target": "set_other"},
                    {"source": "set_other", "target": "read_other"},
                ],
            },
        )
        execution = await _run(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        nodes = await _outputs(db_session, execution["id"])
        # Undeclared keys never land in flow state: the template is left
        # untouched instead of resolving to the transform's output.
        assert nodes["read_other"]["output_data"]["seen"] == "{{state.other}}"

    async def test_write_static_persists_and_reads_next_run(
        self, db_session, ws, plain_agent, capture_gateway
    ):
        wf = await _make_workflow(
            db_session,
            ws,
            "Static Flow",
            {
                "nodes": [
                    {
                        "id": "remember",
                        "type": "transform",
                        "name": "Remember",
                        "config": {
                            "fields": [{"key": "counter", "value": 41}],
                            "write_static": True,
                        },
                    },
                    {
                        "id": "recall",
                        "type": "transform",
                        "name": "Recall",
                        "config": {"fields": [{"key": "seen", "value": "{{static.counter}}"}]},
                    },
                ],
                "edges": [
                    {"source": "trigger", "target": "remember"},
                    {"source": "remember", "target": "recall"},
                ],
            },
        )
        first = await _run(db_session, wf)
        assert first["status"] == WorkflowExecutionStatus.COMPLETED.value
        nodes = await _outputs(db_session, first["id"])
        # Same-run visibility: the write lands before the reader runs.
        assert nodes["recall"]["output_data"]["seen"] == "41"
        assert workflow_service.get_workflow_static(db_session, wf["id"]) == {"counter": 41}
        second = await _run(db_session, wf)
        assert second["status"] == WorkflowExecutionStatus.COMPLETED.value
        nodes = await _outputs(db_session, second["id"])
        assert nodes["recall"]["output_data"]["seen"] == "41"

    async def test_form_trigger_name_resolves_in_agent_prompt(
        self, db_session, ws, plain_agent, capture_gateway
    ):
        wf = await _make_workflow(
            db_session,
            ws,
            "Form Flow",
            {
                "nodes": [
                    {
                        "id": "research",
                        "type": "agent",
                        "name": "C8 Agent",
                        "config": {
                            "agent_id": plain_agent["id"],
                            "prompt": "Decide if {{trigger.form.name}} is a manager.",
                        },
                    },
                    {
                        "id": "is_manager",
                        "type": "condition",
                        "name": "Is a manager?",
                        "config": {
                            "expression": {
                                "operator": "contains",
                                "left": "{{research.response}}",
                                "right": "manager",
                            }
                        },
                    },
                    {
                        "id": "notify",
                        "type": "transform",
                        "name": "Notify",
                        "config": {"fields": [{"key": "who", "value": "{{trigger.form.name}}"}]},
                    },
                ],
                "edges": [
                    {"source": "trigger", "target": "research"},
                    {"source": "research", "target": "is_manager"},
                    {"source": "is_manager", "target": "notify", "condition": "true"},
                ],
            },
        )
        execution = await _run(
            db_session,
            wf,
            input_data={"trigger": {"name": "Acme"}},
            trigger_source="form",
        )
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        # The agent prompt reached the model with the form name rendered.
        user_texts = [
            m["content"]
            for messages in capture_gateway
            for m in messages
            if m["role"] == "user"
        ]
        assert user_texts, "gateway saw no user message"
        assert any("Acme" in t for t in user_texts)
        assert not any("{{trigger.form.name}}" in t for t in user_texts)
        nodes = await _outputs(db_session, execution["id"])
        assert nodes["is_manager"]["output_data"]["result"] is True
        assert nodes["notify"]["output_data"]["who"] == "Acme"
        # Trigger and static namespaces are not run results.

    async def test_drawer_test_run_on_form_workflow_resolves_form_refs(
        self, db_session, ws, plain_agent, capture_gateway
    ):
        """The canvas test drawer sends bare form values (no ``trigger``
        wrapper) with trigger_source "test"; the form namespace must still
        resolve, or the manager-intake template would run blind in tests."""
        wf = await _make_workflow(
            db_session,
            ws,
            "Form Drawer Flow",
            {
                "nodes": [
                    {
                        "id": "research",
                        "type": "agent",
                        "name": "C8 Agent",
                        "config": {
                            "agent_id": plain_agent["id"],
                            "prompt": "Decide if {{trigger.form.name}} is a manager.",
                        },
                    },
                    {
                        "id": "notify",
                        "type": "transform",
                        "name": "Notify",
                        "config": {"fields": [{"key": "who", "value": "{{trigger.form.name}}"}]},
                    },
                ],
                "edges": [
                    {"source": "trigger", "target": "research"},
                    {"source": "research", "target": "notify"},
                ],
            },
            trigger_type="form",
        )
        execution = await _run(
            db_session,
            wf,
            input_data={"name": "Acme", "request": "need a laptop"},
            trigger_source="test",
        )
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        user_texts = [
            m["content"]
            for messages in capture_gateway
            for m in messages
            if m["role"] == "user"
        ]
        assert user_texts, "gateway saw no user message"
        assert any("Acme" in t for t in user_texts)
        assert not any("{{trigger.form.name}}" in t for t in user_texts)
        nodes = await _outputs(db_session, execution["id"])
        assert nodes["notify"]["output_data"]["who"] == "Acme"
        assert "trigger" not in (execution.get("output_data") or {}).get("results", {})
