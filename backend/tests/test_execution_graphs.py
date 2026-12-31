"""Execution Graph integration tests: node-level tracing via the service + API."""

import uuid
from uuid import UUID

import pytest

from app.core.enums import LLMProvider, NodeStatus, NodeType, WorkflowStatus
from app.schemas.workflow import WorkflowCreate
from app.services import (
    agent_service,
    execution_graph_service,
    mcp_service,
    run_store,
    workflow_service,
)
from app.services.model_pricing import calculate_cost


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
        # A pending agent run is one real node, not 0 nodes (#538).
        assert len(data["nodes"]) == 1
        assert data["nodes"][0]["node_type"] == "agent_call"
        assert data["nodes"][0]["status"] == "pending"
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

        # The graph endpoint does not 404 for a run id either; the
        # run itself is the one node (#538).
        graph = await client.get(
            f"/api/v1/workspaces/{ws_id}/executions/{run['id']}/graph",
            headers=auth_headers,
        )
        assert graph.status_code == 200
        nodes = graph.json()["nodes"]
        assert len(nodes) == 1
        assert nodes[0]["node_name"] == "Picker Agent"
        assert nodes[0]["status"] == "completed"

    async def test_empty_workspace_shows_empty_list(
        self, client, auth_headers, test_workspace
    ):
        assert await self._recent(client, auth_headers, test_workspace["id"]) == []

class TestGraphTotalsAgreeWithTrace:
    """B4: the graph cards and the trace must read the same totals.

    Agent and team runs never write graph nodes, so the old node-only
    sums reported 0 nodes / 0 ms / $0 / 0 tokens for a run that spent
    tokens, while the trace showed the spend, and the badge still said
    the totals agree. The graph summary now falls back to the linked
    runs' ledger totals, and the badge is a real comparison.
    """

    async def _agent_row(self, client, auth_headers, ws_id, db_session):
        agent = (
            await client.post(
                f"/api/v1/workspaces/{ws_id}/agents/",
                json={"name": "Totals Agent", "model_name": "gpt-4o-mini"},
                headers=auth_headers,
            )
        ).json()
        return await agent_service.get_agent_by_id(db_session, agent["id"])

    async def _run_with_call(
        self, client, auth_headers, ws_id, db_session,
        prompt=100, completion=19, status="completed", error_call=False,
    ):
        """A finished run with one ledger call (plus, optionally, a
        failed provider attempt carrying phantom tokens)."""
        agent_row = await self._agent_row(client, auth_headers, ws_id, db_session)
        run = await run_store.create_run(db_session, agent_row, "hi")
        cost = calculate_cost("gpt-4o-mini", prompt, completion)
        mcp_service._record_call(
            db_session, ws_id, agent_row["id"], None, LLMProvider.OPENAI,
            "gpt-4o-mini", None, [{"role": "user", "content": "hi"}],
            0.7, None, "hello", "stop", prompt, completion, cost, 90,
            False, None, False, trace_id=str(run["id"]),
        )
        if error_call:
            mcp_service._record_call(
                db_session, ws_id, agent_row["id"], None, LLMProvider.OPENAI,
                "gpt-4o-mini", None, [{"role": "user", "content": "hi"}],
                0.7, None, "", "error", 500, 500,
                calculate_cost("gpt-4o-mini", 500, 500), 90,
                True, "all providers unavailable", False,
                trace_id=str(run["id"]),
            )
        run["started_at"] = "2026-12-01T00:00:00+00:00"
        run = run_store.finish_run(
            db_session, run, status=status,
            output="hello" if status == "completed" else None,
            error_message=None if status == "completed" else "boom",
        )
        return run, cost

    async def _graph_and_trace(self, client, auth_headers, ws_id, run_id):
        graph = await client.get(
            f"/api/v1/workspaces/{ws_id}/executions/{run_id}/graph",
            headers=auth_headers,
        )
        assert graph.status_code == 200, graph.text
        trace = await client.get(
            f"/api/v1/workspaces/{ws_id}/executions/{run_id}/trace",
            headers=auth_headers,
        )
        assert trace.status_code == 200, trace.text
        return graph.json(), trace.json()

    async def test_run_without_nodes_reports_ledger_totals(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws_id = test_workspace["id"]
        run, cost = await self._run_with_call(
            client, auth_headers, ws_id, db_session
        )

        graph, trace = await self._graph_and_trace(
            client, auth_headers, ws_id, run["id"]
        )
        # The cards: the run's real spend, not zeros, and one node
        # carrying it (#538).
        assert len(graph["nodes"]) == 1
        assert graph["nodes"][0]["prompt_tokens"] == 100
        assert graph["nodes"][0]["completion_tokens"] == 19
        assert graph["nodes"][0]["cost_usd"] == pytest.approx(cost)
        assert graph["total_tokens"] == 119
        assert graph["total_cost_usd"] == pytest.approx(cost)
        assert graph["total_duration_ms"] == run["duration_ms"]
        assert graph["total_duration_ms"] > 0
        # The trace headline says the same numbers, and the badge agrees.
        assert trace["totals"]["tokens"] == 119
        assert trace["totals"]["cost_usd"] == pytest.approx(cost)
        assert trace["totals"]["ledger_tokens"] == 119
        assert trace["totals"]["graph_tokens"] == 119
        assert trace["totals"]["run_tokens"] == 119
        assert trace["totals"]["totals_agree"] is True

    async def test_failed_run_without_nodes_reports_ledger_totals(
        self, client, auth_headers, test_workspace, db_session
    ):
        # Same contradiction live for failed run 945140e1: cards 0,
        # trace 108 tokens. A run that spent tokens before failing
        # still spent them.
        ws_id = test_workspace["id"]
        run, cost = await self._run_with_call(
            client, auth_headers, ws_id, db_session,
            prompt=90, completion=18, status="failed",
        )

        graph, trace = await self._graph_and_trace(
            client, auth_headers, ws_id, run["id"]
        )
        assert len(graph["nodes"]) == 1
        assert graph["nodes"][0]["status"] == "failed"
        assert graph["total_tokens"] == 108
        assert graph["total_cost_usd"] == pytest.approx(cost)
        assert trace["totals"]["tokens"] == 108
        assert trace["totals"]["totals_agree"] is True

    async def test_failed_provider_attempt_is_not_spend(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws_id = test_workspace["id"]
        run, cost = await self._run_with_call(
            client, auth_headers, ws_id, db_session, error_call=True
        )

        graph, trace = await self._graph_and_trace(
            client, auth_headers, ws_id, run["id"]
        )
        # The error row's 1000 phantom tokens move no total, but the
        # row itself stays listed in the trace.
        assert graph["total_tokens"] == 119
        assert graph["total_cost_usd"] == pytest.approx(cost)
        assert trace["totals"]["tokens"] == 119
        assert trace["totals"]["cost_usd"] == pytest.approx(cost)
        assert trace["totals"]["totals_agree"] is True
        assert len(trace["llm_calls"]) == 2
        assert any(c["is_error"] for c in trace["llm_calls"])

    async def test_badge_says_differ_when_node_totals_are_missing(
        self, client, auth_headers, test_workspace, db_session
    ):
        # A node that recorded no usage while the ledger has spend:
        # the old badge called that agreement (a zero on the graph
        # side passed). The totals really differ, so it must say so.
        execution = await _create_execution(client, auth_headers, test_workspace["id"])
        eid = execution["id"]
        node = await execution_graph_service.create_node(
            db_session,
            execution_id=UUID(eid),
            node_type=NodeType.LLM_CALL,
            node_name="gpt-4o-mini call",
            model_name="gpt-4o-mini",
        )
        await execution_graph_service.update_node_status(
            db_session, node, status=NodeStatus.COMPLETED,
            output_data={"answer": "hi there"}, duration_ms=100,
        )
        agent_row = await self._agent_row(client, auth_headers, test_workspace["id"], db_session)
        mcp_service._record_call(
            db_session, test_workspace["id"], agent_row["id"], UUID(eid),
            LLMProvider.OPENAI, "gpt-4o-mini", None,
            [{"role": "user", "content": "hi"}],
            0.7, None, "hello", "stop", 100, 50,
            calculate_cost("gpt-4o-mini", 100, 50), 90,
            False, None, False,
        )

        trace = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/executions/{eid}/trace",
            headers=auth_headers,
        )
        assert trace.status_code == 200, trace.text
        totals = trace.json()["totals"]
        assert totals["ledger_tokens"] == 150
        assert totals["graph_tokens"] == 0
        assert totals["totals_agree"] is False


class TestRecentExecutionsManyWorkflows:
    """#538: a workflow run must not vanish from the recent list
    because its workflow fell outside the first 100 by updated_at."""

    async def test_oldest_workflow_run_still_listed(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws_id = test_workspace["id"]
        # 101 workflows; the target is the least recently updated.
        target = None
        for i in range(101):
            wf = await workflow_service.create_workflow(
                db_session, ws_id,
                WorkflowCreate(name=f"Flow {i}", dag_definition={"nodes": [{"id": "a1", "type": "agent", "name": "A"}], "edges": []}),
            )
            wf["status"] = WorkflowStatus.ACTIVE.value
            wf["updated_at"] = f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}+00:00"
            db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)
            if i == 0:
                target = wf
        execution = await workflow_service.create_execution(
            db_session, target, {}, is_test=True,
        )
        rows, _total = await workflow_service.list_workspace_executions(
            db_session, ws_id, page=1, page_size=20,
        )
        assert [r["id"] for r in rows] == [execution["id"]]
        assert rows[0]["workflow_name"] == "Flow 0"
