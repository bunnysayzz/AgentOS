"""Workflow domain integration tests: CRUD, DAG validation, execution lifecycle, approval gate."""

from app.models.workflow import WorkflowExecutionStatus, WorkflowStatus
from app.schemas.workflow import WorkflowCreate
from app.services import workflow_service


async def _create_workflow(client, headers, ws_id, **overrides):
    payload = {"name": "Test Workflow", **overrides}
    resp = await client.post(f"/api/v1/workspaces/{ws_id}/workflows/", json=payload, headers=headers)
    assert resp.status_code == 201
    return resp.json()


class TestWorkflowCRUD:
    async def test_create_workflow_is_draft(self, client, auth_headers, test_workspace):
        wf = await _create_workflow(client, auth_headers, test_workspace["id"])
        assert wf["status"] == "draft"
        assert wf["version"] == 1

    async def test_create_with_valid_dag(self, client, auth_headers, test_workspace):
        dag = {
            "nodes": [
                {"id": "n1", "type": "agent"},
                {"id": "n2", "type": "tool", "config": {"tool_id": "00000000-0000-0000-0000-000000000001"}},
            ],
            "edges": [{"source": "n1", "target": "n2"}],
        }
        wf = await _create_workflow(client, auth_headers, test_workspace["id"], dag_definition=dag)
        assert wf["dag_definition"] == dag

    async def test_create_with_cyclic_dag_rejected(self, client, auth_headers, test_workspace):
        dag = {
            "nodes": [{"id": "a", "type": "agent"}, {"id": "b", "type": "tool"}],
            "edges": [{"source": "a", "target": "b"}, {"source": "b", "target": "a"}],
        }
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/",
            json={"name": "Cyclic", "dag_definition": dag},
            headers=auth_headers,
        )
        assert resp.status_code == 400
        assert "cycle" in resp.json()["detail"].lower()

    async def test_create_with_dangling_edge_rejected(self, client, auth_headers, test_workspace):
        dag = {
            "nodes": [{"id": "a", "type": "agent"}],
            "edges": [{"source": "a", "target": "missing"}],
        }
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/",
            json={"name": "Dangling", "dag_definition": dag},
            headers=auth_headers,
        )
        assert resp.status_code == 400

    async def test_list_and_get_workflows(self, client, auth_headers, test_workspace):
        await _create_workflow(client, auth_headers, test_workspace["id"], name="WF One")
        listing = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/", headers=auth_headers
        )
        assert listing.status_code == 200
        assert len(listing.json()) == 1
        wid = listing.json()[0]["id"]
        one = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wid}", headers=auth_headers
        )
        assert one.status_code == 200 and one.json()["name"] == "WF One"

    async def test_update_with_invalid_dag_rejected(self, client, auth_headers, test_workspace):
        wf = await _create_workflow(client, auth_headers, test_workspace["id"])
        resp = await client.patch(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}",
            json={"dag_definition": {"nodes": [{"id": "a"}], "edges": []}},
            headers=auth_headers,
        )
        assert resp.status_code == 400

    async def test_delete_workflow(self, client, auth_headers, test_workspace):
        wf = await _create_workflow(client, auth_headers, test_workspace["id"])
        resp = await client.delete(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}",
            headers=auth_headers,
        )
        assert resp.status_code == 204
        listing = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/", headers=auth_headers
        )
        assert wf["id"] not in [w["id"] for w in listing.json()]


class TestWorkflowExecution:
    async def test_cannot_execute_draft(self, client, auth_headers, test_workspace):
        wf = await _create_workflow(client, auth_headers, test_workspace["id"])
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/execute",
            json={"input_data": {}},
            headers=auth_headers,
        )
        assert resp.status_code == 400

    async def test_execute_active_workflow(self, client, auth_headers, test_workspace):
        wf = await _create_workflow(client, auth_headers, test_workspace["id"])
        await client.patch(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}",
            json={"status": "active"},
            headers=auth_headers,
        )
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/execute",
            json={"input_data": {"repo": "foo"}},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "pending"
        assert data["input_data"] == {"repo": "foo"}

    async def test_execution_lifecycle(self, client, auth_headers, test_workspace):
        wf = await _create_workflow(client, auth_headers, test_workspace["id"])
        await client.patch(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}",
            json={"status": "active"},
            headers=auth_headers,
        )
        eid = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/execute",
                json={},
                headers=auth_headers,
            )
        ).json()["id"]
        base = f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/executions/{eid}"

        r = await client.post(f"{base}/start?auto_run=false", headers=auth_headers)
        assert r.status_code == 200 and r.json()["status"] == "running"

        r = await client.post(f"{base}/pause", headers=auth_headers)
        assert r.status_code == 200 and r.json()["status"] == "paused"

        # auto_run=false here: this test checks the state machine only.
        # Resume with the default auto_run=true re-schedules the engine,
        # which would complete this trivial workflow before cancel runs.
        # The re-scheduled resume path is covered by
        # test_phase8_workflow_pause_cron.py.
        r = await client.post(f"{base}/resume?auto_run=false", headers=auth_headers)
        assert r.status_code == 200 and r.json()["status"] == "running"

        r = await client.post(f"{base}/cancel", headers=auth_headers)
        assert r.status_code == 200 and r.json()["status"] == "cancelled"

    async def test_approve_requires_awaiting_approval(self, client, auth_headers, test_workspace):
        wf = await _create_workflow(client, auth_headers, test_workspace["id"])
        await client.patch(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}",
            json={"status": "active"},
            headers=auth_headers,
        )
        eid = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/execute",
                json={},
                headers=auth_headers,
            )
        ).json()["id"]
        # Approving a pending (not awaiting-approval) execution must fail
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/executions/{eid}/approve",
            headers=auth_headers,
        )
        assert resp.status_code == 400

    async def test_execution_listing(self, client, auth_headers, test_workspace):
        wf = await _create_workflow(client, auth_headers, test_workspace["id"])
        await client.patch(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}",
            json={"status": "active"},
            headers=auth_headers,
        )
        await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/execute",
            json={},
            headers=auth_headers,
        )
        listing = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/executions",
            headers=auth_headers,
        )
        assert listing.status_code == 200
        assert len(listing.json()) == 1

    async def test_execution_not_found(self, client, auth_headers, test_workspace):
        wf = await _create_workflow(client, auth_headers, test_workspace["id"])
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/executions/00000000-0000-0000-0000-000000000000/start",
            headers=auth_headers,
        )
        assert resp.status_code == 404

    async def test_workspace_recent_executions(self, client, auth_headers, test_workspace):
        wf = await _create_workflow(client, auth_headers, test_workspace["id"], name="WF Recent")
        await client.patch(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}",
            json={"status": "active"},
            headers=auth_headers,
        )
        await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/execute",
            json={},
            headers=auth_headers,
        )
        listing = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/executions",
            headers=auth_headers,
        )
        assert listing.status_code == 200
        assert len(listing.json()) == 1
        assert listing.json()[0]["workflow_name"] == "WF Recent"
        assert listing.json()[0]["workflow_id"] == wf["id"]

    async def test_workspace_recent_executions_empty(self, client, auth_headers, test_workspace):
        listing = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/executions",
            headers=auth_headers,
        )
        assert listing.status_code == 200
        assert listing.json() == []


class TestCanvasDAGValidation:
    """C1: positions, trigger edges, and registry membership in validate_dag."""

    async def test_create_with_positions_validates_and_stores(self, client, auth_headers, test_workspace):
        dag = {
            "nodes": [
                {"id": "n1", "type": "agent", "position": {"x": 320, "y": 120}},
                {"id": "n2", "type": "tool", "position": {"x": 640, "y": 120},
                 "config": {"tool_id": "00000000-0000-0000-0000-000000000001"}},
            ],
            "edges": [{"source": "n1", "target": "n2"}],
            "notes": [{"id": "note1", "text": "canvas note", "position": {"x": 640, "y": 40}}],
        }
        wf = await _create_workflow(client, auth_headers, test_workspace["id"], dag_definition=dag)
        assert wf["dag_definition"] == dag

    async def test_create_with_invalid_position_rejected(self, client, auth_headers, test_workspace):
        dag = {
            "nodes": [{"id": "n1", "type": "agent", "position": {"x": "left", "y": 120}}],
            "edges": [],
        }
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/",
            json={"name": "Bad Position", "dag_definition": dag},
            headers=auth_headers,
        )
        assert resp.status_code == 400
        assert "position" in resp.json()["detail"].lower()

    async def test_create_with_trigger_edge_validates(self, client, auth_headers, test_workspace):
        dag = {
            "nodes": [{"id": "n1", "type": "agent"}],
            "edges": [{"source": "trigger", "target": "n1"}],
        }
        wf = await _create_workflow(client, auth_headers, test_workspace["id"], dag_definition=dag)
        assert wf["dag_definition"] == dag

    async def test_create_with_trigger_as_target_rejected(self, client, auth_headers, test_workspace):
        dag = {
            "nodes": [{"id": "n1", "type": "agent"}],
            "edges": [{"source": "n1", "target": "trigger"}],
        }
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/",
            json={"name": "Trigger Target", "dag_definition": dag},
            headers=auth_headers,
        )
        assert resp.status_code == 400

    async def test_create_with_unknown_node_type_rejected(self, client, auth_headers, test_workspace):
        dag = {
            "nodes": [{"id": "n1", "type": "teleport"}],
            "edges": [],
        }
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/",
            json={"name": "Unknown Type", "dag_definition": dag},
            headers=auth_headers,
        )
        assert resp.status_code == 400
        assert "teleport" in resp.json()["detail"]

    async def test_create_with_legacy_alias_type_validates(self, client, auth_headers, test_workspace):
        # tool_call is the pre-registry alias for tool; old DAGs keep validating.
        dag = {
            "nodes": [
                {"id": "n1", "type": "tool_call",
                 "config": {"tool_id": "00000000-0000-0000-0000-000000000001"}},
            ],
            "edges": [],
        }
        wf = await _create_workflow(client, auth_headers, test_workspace["id"], dag_definition=dag)
        assert wf["dag_definition"] == dag


class TestAgentSubSlotSnapshot:
    """C3: the snapshot freezes the override; a mid-run edit to the
    agent row never changes the running execution."""

    async def test_snapshot_freezes_override_across_agent_row_edit(
        self, db_session, test_user, monkeypatch
    ):
        from datetime import datetime, timezone

        from app.models.agent import AgentStatus
        from app.models.mcp import LLMProvider
        from app.schemas.agent import AgentCreate
        from app.schemas.mcp import ChatCompletionResponse
        from app.schemas.workspace import WorkspaceCreate
        from app.services import (
            agent_runtime,
            agent_service,
            run_store,
            workspace_service,
        )
        from app.services.execution_engine import run_workflow_execution

        ws = await workspace_service.create_workspace(
            db_session,
            WorkspaceCreate(name="Snap WS", description="snapshot sub-slot test"),
            owner=test_user,
        )
        created = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(
                name="Snap Agent",
                description="snapshot test agent",
                system_prompt="You are a test agent.",
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
            ),
        )
        created["status"] = AgentStatus.ACTIVE.value
        db_session.set(agent_service.AGENTS, created["id"], created)

        wf = await workflow_service.create_workflow(
            db_session,
            ws["id"],
            WorkflowCreate(
                name="Snap Flow",
                dag_definition={
                    "nodes": [
                        {
                            "id": "a1",
                            "type": "agent",
                            "name": "Snap Agent",
                            "config": {
                                "agent_id": str(created["id"]),
                                "model_override": {
                                    "provider": "anthropic",
                                    "model": "claude-sonnet-4-5",
                                },
                            },
                        }
                    ],
                    "edges": [],
                },
            ),
        )
        # The snapshot is built at execution creation, before the edit.
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)
        execution = await workflow_service.create_execution(
            db_session, wf, input_data={"input": "hi"}
        )
        assert execution["run_definition"]["agent_subslots"]["a1"]["model_override"] == {
            "provider": "anthropic",
            "model": "claude-sonnet-4-5",
        }
        # Mid-run edit to the agent row: a different model entirely.
        created["model_name"] = "some-other-model"
        created["model_provider"] = "openai"
        db_session.set(agent_service.AGENTS, created["id"], created)

        seen = []

        async def fake_plain(db, request, **kwargs):
            seen.append(request)
            return ChatCompletionResponse(
                id="chatcmpl-fake",
                model=request.model,
                provider=LLMProvider.ANTHROPIC,
                choices=[{"index": 0, "message": {"role": "assistant", "content": "done"}, "finish_reason": "stop"}],
                usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                cost_usd=0.0001,
                created=datetime.now(timezone.utc),
            )

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)
        execution = await workflow_service.start_execution(db_session, execution)
        await run_workflow_execution(db_session, execution["id"])
        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert seen and seen[0].model == "claude-sonnet-4-5"
        run = await run_store.get_run_by_execution(db_session, done["id"])
        assert run is not None
        assert run.get("_model") == "claude-sonnet-4-5"
