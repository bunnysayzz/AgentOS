"""Execution Graph integration tests: node-level tracing via the service + API."""

import uuid
from uuid import UUID

import pytest

from app.core.enums import NodeStatus, NodeType, WorkflowStatus
from app.schemas.workflow import WorkflowCreate
from app.services import agent_service, execution_graph_service, run_store, workflow_service


async def _create_execution(client, auth_headers, ws_id):
    agent = (
        await client.post(
            f"/api/v1/workspaces/{ws_id}/agents/",
            json={"name": "Graph Agent", "model_name": "gpt-4o"},
            headers=auth_headers,
        )
    ).json()
    await client.patch(
        f"/api/v1/workspaces/{ws_id}/agents/{agent['id']}",
        json={"status": "active"},
        headers=auth_headers,
    )
    # Two-step path: these tests are about the graph API, not about
    # running the agent, so the execution stays pending with no nodes.
    return (
        await client.post(
            f"/api/v1/workspaces/{ws_id}/agents/{agent['id']}/execute?auto_start=false",
            json={},
            headers=auth_headers,
        )
    ).json()


class TestExecutionGraph:
    async def test_empty_graph(self, client, auth_headers, test_workspace):
        execution = await _create_execution(client, auth_headers, test_workspace["id"])
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/executions/{execution['id']}/graph",
            headers=auth_headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["nodes"] == []
        assert data["total_tokens"] == 0

    async def test_graph_with_nodes(self, client, auth_headers, test_workspace, db_session):
        execution = await _create_execution(client, auth_headers, test_workspace["id"])
        eid = execution["id"]

        node = await execution_graph_service.create_node(
            db_session,
            execution_id=UUID(eid),
            node_type=NodeType.LLM_CALL,
            node_name="gpt-4o call",
            input_data={"prompt": "hi"},
            model_provider="openai",
            model_name="gpt-4o",
        )
        await execution_graph_service.update_node_status(
            db_session,
            node,
            status=NodeStatus.COMPLETED,
            output_data={"answer": "hi there"},
            prompt_tokens=10,
            completion_tokens=5,
            cost_usd=0.0004,
        )

        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/executions/{eid}/graph",
            headers=auth_headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["nodes"]) == 1
        assert data["total_tokens"] == 15
        assert data["total_cost_usd"] == pytest.approx(0.0004)
        assert data["nodes"][0]["node_type"] == "llm_call"
        assert data["nodes"][0]["status"] == "completed"

    async def test_list_nodes_endpoint(self, client, auth_headers, test_workspace, db_session):
        execution = await _create_execution(client, auth_headers, test_workspace["id"])
        eid = execution["id"]
        await execution_graph_service.create_node(
            db_session, execution_id=UUID(eid), node_type=NodeType.TOOL_CALL, node_name="fetch"
        )
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/executions/{eid}/graph/nodes",
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert len(resp.json()) == 1

    async def test_get_node_by_id(self, client, auth_headers, test_workspace, db_session):
        execution = await _create_execution(client, auth_headers, test_workspace["id"])
        eid = execution["id"]
        node = await execution_graph_service.create_node(
            db_session, execution_id=UUID(eid), node_type=NodeType.FUNCTION, node_name="compute"
        )
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/executions/{eid}/graph/nodes/{node.id}",
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["node_name"] == "compute"

    async def test_get_node_404_for_other_execution(self, client, auth_headers, test_workspace, db_session):
        execution = await _create_execution(client, auth_headers, test_workspace["id"])
        node = await execution_graph_service.create_node(
            db_session,
            execution_id=UUID(execution["id"]),
            node_type=NodeType.LLM_CALL,
            node_name="x",
        )
        other_execution = await _create_execution(client, auth_headers, test_workspace["id"])
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/executions/{other_execution['id']}/graph/nodes/{node.id}",
            headers=auth_headers,
        )
        assert resp.status_code == 404

    async def test_graph_requires_workspace_access(self, client, auth_headers, second_user, test_workspace):
        execution = await _create_execution(client, auth_headers, test_workspace["id"])
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/executions/{execution['id']}/graph",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 403


class TestRecentExecutions:
    """O-P0-2 / M-P1-12: the picker must list runs, not just workflows."""

    async def _agent_row(self, client, auth_headers, ws_id, db_session):
        agent = (
            await client.post(
                f"/api/v1/workspaces/{ws_id}/agents/",
                json={"name": "Picker Agent", "model_name": "gpt-4o"},
                headers=auth_headers,
            )
        ).json()
        return await agent_service.get_agent_by_id(db_session, agent["id"])

    async def _recent(self, client, auth_headers, ws_id):
        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/executions",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        return resp.json()

    async def test_lists_agent_team_orchestrator_runs_and_workflows(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws_id = test_workspace["id"]
        agent_row = await self._agent_row(client, auth_headers, ws_id, db_session)

        agent_run = await run_store.create_run(db_session, agent_row, "hi")
        agent_run = run_store.finish_run(db_session, agent_run, status="completed", output="hello")
        team_run = await run_store.create_run(
            db_session, agent_row, "hi", team_id=str(uuid.uuid4())
        )
        team_run = run_store.finish_run(db_session, team_run, status="completed", output="hello")
        orch_run = await run_store.create_run(
            db_session, agent_row, "hi", orchestrator_id=str(uuid.uuid4())
        )
        orch_run = run_store.finish_run(db_session, orch_run, status="completed", output="hello")
        # A member run belongs to its parent, not to the picker.
        child_run = await run_store.create_run(
            db_session, agent_row, "hi", parent_run_id=str(agent_run["id"])
        )

        workflow = await workflow_service.create_workflow(
            db_session,
            ws_id,
            WorkflowCreate(
                name="Picker Flow",
                trigger_type="manual",
            ),
        )
        workflow["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, workflow["id"], workflow)
        execution = await workflow_service.create_execution(
            db_session, workflow, input_data={"input": "hi"}
        )

        rows = await self._recent(client, auth_headers, ws_id)
        by_id = {r["id"]: r for r in rows}

        # Every top-level run shows up with the same id Telemetry shows.
        assert by_id[str(agent_run["id"])]["kind"] == "agent"
        assert by_id[str(agent_run["id"])]["name"] == "Picker Agent"
        assert by_id[str(team_run["id"])]["kind"] == "team"
        assert by_id[str(orch_run["id"])]["kind"] == "orchestrator"
        # The workflow execution is still listed, unchanged.
        assert by_id[str(execution["id"])]["kind"] == "workflow"
        assert by_id[str(execution["id"])]["name"] == "Picker Flow"
        assert by_id[str(execution["id"])]["workflow_id"] == str(workflow["id"])
        # The child run stays out of the picker.
        assert str(child_run["id"]) not in by_id
        # Newest first.
        created = [r["created_at"] for r in rows]
        assert created == sorted(created, reverse=True)

    async def test_run_from_list_loads_trace(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws_id = test_workspace["id"]
        agent_row = await self._agent_row(client, auth_headers, ws_id, db_session)
        run = await run_store.create_run(db_session, agent_row, "hi")
        run = run_store.finish_run(db_session, run, status="completed", output="hello")

        rows = await self._recent(client, auth_headers, ws_id)
        assert [r["id"] for r in rows] == [str(run["id"])]

        trace = await client.get(
            f"/api/v1/workspaces/{ws_id}/executions/{run['id']}/trace",
            headers=auth_headers,
        )
        assert trace.status_code == 200, trace.text
        assert trace.json()["execution_id"] == str(run["id"])

        # The graph endpoint does not 404 for a run id either; a run
        # just has no graph nodes, so it comes back empty.
        graph = await client.get(
            f"/api/v1/workspaces/{ws_id}/executions/{run['id']}/graph",
            headers=auth_headers,
        )
        assert graph.status_code == 200
        assert graph.json()["nodes"] == []

    async def test_empty_workspace_shows_empty_list(
        self, client, auth_headers, test_workspace
    ):
        assert await self._recent(client, auth_headers, test_workspace["id"]) == []