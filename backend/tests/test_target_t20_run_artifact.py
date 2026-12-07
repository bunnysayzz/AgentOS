"""Tests for T20 (L28, deep audit S8): run output lands in Artifacts
through an explicit save step, not an automatic dump.

Covers: an agent run with save_output_as_artifact set writes an
artifact row linked to the run id, with the finished output as its
content; a run without the flag writes no artifact; a workflow
artifact node writes an artifact for a chosen value with the
run/execution link; the flag is exposed on agent create/update
(service and REST); the artifact node is in the workflow node
registry and its config validates.
"""

from datetime import datetime, timezone

import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB
from app.models.agent import AgentStatus
from app.models.workflow import WorkflowExecutionStatus, WorkflowStatus
from app.schemas.agent import AgentCreate, AgentUpdate
from app.schemas.mcp import ChatCompletionResponse
from app.models.mcp import LLMProvider
from app.schemas.workflow import WorkflowCreate
from app.services import (
    agent_runtime,
    agent_service,
    artifact_service,
    workflow_service,
)
from app.services.workflow_node_registry import get_node_type, list_node_types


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


def _raw_response(content="", tool_calls=None, prompt=10, completion=5, cost=0.0001):
    return {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "message": {"role": "assistant", "content": content, "tool_calls": tool_calls or []},
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        "cost_usd": cost,
    }


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="T20 WS", description="run artifact tests"),
        owner=test_user,
    )


async def _make_agent(db_session, ws, name, save=False):
    created = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name=name,
            description=f"test agent {name}",
            system_prompt="You are a test agent.",
            model_provider="groq",
            model_name="llama-3.3-70b-versatile",
            temperature=0.2,
            max_tokens=256,
            save_output_as_artifact=save,
        ),
    )
    created["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, created["id"], created)
    return created


def _install_plain_answer(monkeypatch, content="Hello from fake LLM."):
    """Script both model paths: raw (tools bound) and plain (tool-free)."""

    async def fake_raw(db, request, **kwargs):
        return _raw_response(content=content)

    async def fake_plain(db, request, **kwargs):
        return _plain_response(content)

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)
    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)


async def _artifacts(db_session, ws):
    rows, _total = await artifact_service.list_workspace_artifacts(db_session, ws["id"])
    return rows


class TestAgentRunSave:
    async def test_run_with_save_flag_produces_artifact_linked_to_run(
        self, db_session, ws, monkeypatch
    ):
        agent = await _make_agent(db_session, ws, "Saver", save=True)
        _install_plain_answer(monkeypatch, content="The finished brief.")

        result = await agent_runtime.run_agent(db_session, agent, "Write the brief.")
        assert result["status"] == "completed"
        assert result["output"] == "The finished brief."

        rows = await _artifacts(db_session, ws)
        assert len(rows) == 1
        row = rows[0]
        assert row.get("run_id") == str(result["run_id"])
        assert result.get("artifact_id") == str(row["id"])
        content = await artifact_service.read_artifact_bytes(db_session, row)
        assert content == b"The finished brief."
        assert (row.get("artifact_metadata") or {}).get("agent_id") == str(agent["id"])

    async def test_run_without_flag_produces_no_artifact(
        self, db_session, ws, monkeypatch
    ):
        agent = await _make_agent(db_session, ws, "Plain", save=False)
        _install_plain_answer(monkeypatch, content="The finished brief.")

        result = await agent_runtime.run_agent(db_session, agent, "Write the brief.")
        assert result["status"] == "completed"
        assert result.get("artifact_id") is None

        rows = await _artifacts(db_session, ws)
        assert rows == []

    async def test_flag_defaults_off_on_create(self, db_session, ws):
        agent = await _make_agent(db_session, ws, "Default")
        assert agent.get("save_output_as_artifact") is False


class TestAgentFlagExposed:
    async def test_create_and_update_persist_flag(self, db_session, ws):
        agent = await _make_agent(db_session, ws, "Toggle", save=True)
        assert agent.get("save_output_as_artifact") is True

        updated = await agent_service.update_agent(
            db_session, agent, AgentUpdate(save_output_as_artifact=False)
        )
        assert updated.get("save_output_as_artifact") is False

        updated = await agent_service.update_agent(
            db_session, agent, AgentUpdate(save_output_as_artifact=True)
        )
        assert updated.get("save_output_as_artifact") is True

    async def test_create_and_update_via_api(
        self, client: AsyncClient, auth_headers: dict, ws
    ):
        base = f"/api/v1/workspaces/{ws['id']}/agents"
        resp = await client.post(
            base,
            json={
                "name": "Api Saver",
                "description": "api flag test",
                "system_prompt": "You are a test agent.",
                "model_provider": "groq",
                "model_name": "llama-3.3-70b-versatile",
                "save_output_as_artifact": True,
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["save_output_as_artifact"] is True
        agent_id = resp.json()["id"]

        resp = await client.patch(
            f"{base}/{agent_id}",
            json={"save_output_as_artifact": False},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["save_output_as_artifact"] is False


class TestWorkflowArtifactNode:
    async def test_node_writes_artifact_for_chosen_value(
        self, db_session, ws, monkeypatch
    ):
        from app.services.execution_engine import run_workflow_execution

        agent = await _make_agent(db_session, ws, "Node Agent")
        _install_plain_answer(monkeypatch, content="Agent says hello.")

        wf = await workflow_service.create_workflow(
            db_session,
            ws["id"],
            WorkflowCreate(
                name="Save Flow",
                dag_definition={
                    "nodes": [
                        {"id": "a1", "type": "agent", "name": "Node Agent"},
                        {
                            "id": "s1",
                            "type": "artifact",
                            "name": "Save it",
                            "config": {
                                "name": "saved-brief",
                                "value": "{{a1.response}}",
                            },
                        },
                    ],
                    "edges": [
                        {"source": "trigger", "target": "a1"},
                        {"source": "a1", "target": "s1"},
                    ],
                },
            ),
        )
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)

        execution = await workflow_service.create_execution(
            db_session, wf, input_data={"input": "go"}, triggered_by="tester"
        )
        execution = await workflow_service.start_execution(db_session, execution)
        await run_workflow_execution(db_session, execution["id"])

        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        results = (done.get("output_data") or {}).get("results") or {}
        assert results["s1"]["artifact_id"]

        rows = await _artifacts(db_session, ws)
        assert len(rows) == 1
        row = rows[0]
        assert row["name"] == "saved-brief"
        # The run/execution link: a workflow node links to its execution.
        assert row.get("run_id") == str(execution["id"])
        content = await artifact_service.read_artifact_bytes(db_session, row)
        assert content == b"Agent says hello."

    async def test_node_saves_literal_value(self, db_session, ws):
        from app.services.execution_engine import run_workflow_execution

        wf = await workflow_service.create_workflow(
            db_session,
            ws["id"],
            WorkflowCreate(
                name="Literal Flow",
                dag_definition={
                    "nodes": [
                        {
                            "id": "s1",
                            "type": "artifact",
                            "name": "Save it",
                            "config": {"name": "literal", "value": "pinned text"},
                        },
                    ],
                    "edges": [{"source": "trigger", "target": "s1"}],
                },
            ),
        )
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)

        execution = await workflow_service.create_execution(
            db_session, wf, input_data={"input": "go"}, triggered_by="tester"
        )
        execution = await workflow_service.start_execution(db_session, execution)
        await run_workflow_execution(db_session, execution["id"])

        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        rows = await _artifacts(db_session, ws)
        assert len(rows) == 1
        assert rows[0].get("run_id") == str(execution["id"])
        content = await artifact_service.read_artifact_bytes(db_session, rows[0])
        assert content == b"pinned text"


class TestArtifactNodeRegistry:
    def test_registry_entry(self):
        entry = get_node_type("artifact")
        assert entry is not None
        assert entry["engine_runner"] == "_run_workflow_artifact"
        assert entry["available"] is True
        assert "value" in entry["required_config"]
        assert entry["group"] == "Delivery"
        assert any(e["type"] == "artifact" for e in list_node_types())

    def test_validation_rejects_missing_value(self):
        errors = workflow_service.validate_dag(
            {
                "nodes": [
                    {"id": "s1", "type": "artifact", "name": "Save", "config": {}},
                ],
                "edges": [{"source": "trigger", "target": "s1"}],
            }
        )
        assert any("config.value" in e for e in errors)

    def test_validation_accepts_value(self):
        errors = workflow_service.validate_dag(
            {
                "nodes": [
                    {
                        "id": "s1",
                        "type": "artifact",
                        "name": "Save",
                        "config": {"name": "out", "value": "{{input}}"},
                    },
                ],
                "edges": [{"source": "trigger", "target": "s1"}],
            }
        )
        assert errors == []

    async def test_node_types_api_lists_artifact(
        self, client: AsyncClient, auth_headers: dict, ws
    ):
        resp = await client.get(
            f"/api/v1/workspaces/{ws['id']}/workflows/node-types",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        types = {e["type"] for e in resp.json()}
        assert "artifact" in types
