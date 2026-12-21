"""Guest run-content redaction tests.

The public demo workspace is shared by every visitor and demo chat
runs land in the same trace store as any run. A guest must never read
another visitor's run input, output, error or tool payloads on any
guest-readable surface (REST or GraphQL), while status, agent name,
tokens, cost and duration stay visible for the showcase. Signed-in
members reading their own workspace see everything, as before.
"""

import uuid

from httpx import AsyncClient

from app.core.collections import (
    AGENTS,
    AGENT_TEAMS,
    AUDIT,
    EVENTS,
    NODES,
    ORCHESTRATORS,
    RUN_STEPS,
    RUNS,
    TOOLS,
    TOOL_EXECUTIONS,
    WORKFLOW_EXECUTIONS,
    WORKFLOWS,
)
from app.core.db import stamp
from app.services import run_store

MARKER = "visitor-secret-marker-7f3a"


def _run_row(workspace_id, agent_id, **extra):
    row = {
        "agent_id": str(agent_id),
        "agent_name": "Demo Agent",
        "workspace_id": str(workspace_id),
        "session_id": f"session-{MARKER}",
        "user_id": f"user-{MARKER}",
        "status": "completed",
        "mode": "sync",
        "trigger_source": "manual",
        "input": f"input {MARKER}",
        "output": f"output {MARKER}",
        "error_message": f"error {MARKER}",
        "prompt_tokens": 11,
        "completion_tokens": 7,
        "total_tokens": 18,
        "cost_usd": 0.01,
        "step_count": 1,
        "duration_ms": 123,
        "child_run_ids": [],
        "tool_calls": [{"tool": "search", "args": {"q": MARKER}}],
        "pending_approval": {"tool": "search", "args": {"q": MARKER}},
    }
    row.update(extra)
    return stamp(row)


async def _seed_demo_with_marker_run(client: AsyncClient, db) -> dict:
    resp = await client.get("/api/v1/demo/workspace")
    assert resp.status_code == 200, resp.text
    demo = resp.json()
    ws_id = demo["id"]
    agent_id = demo["published_agents"][0]["id"]

    run = _run_row(ws_id, agent_id)
    db.add(RUNS, run)
    db.add(RUN_STEPS, stamp({
        "run_id": str(run["id"]),
        "agent_id": str(agent_id),
        "workspace_id": str(ws_id),
        "seq": 1,
        "kind": "tool",
        "name": "search",
        "status": "completed",
        "input": f"step input {MARKER}",
        "output": f"step output {MARKER}",
        "tool_name": "search",
        "tool_args": {"q": MARKER},
        "error_message": f"step error {MARKER}",
        "duration_ms": 5,
        "prompt_tokens": 1,
        "completion_tokens": 2,
        "cost_usd": 0.001,
    }))
    db.add(NODES, stamp({
        "execution_id": str(run["id"]),
        "node_id": "node-1",
        "parent_node_id": None,
        "node_type": "agent_call",
        "node_name": "Demo Agent",
        "status": "completed",
        "input_data": {"input": MARKER},
        "output_data": {"response": MARKER},
        "error_message": f"node error {MARKER}",
        "started_at": None,
        "completed_at": None,
        "model_provider": None,
        "model_name": None,
        "duration_ms": 5,
        "prompt_tokens": 1,
        "completion_tokens": 2,
        "cost_usd": 0.001,
    }))
    event = stamp({
        "workspace_id": str(ws_id),
        "execution_id": str(run["id"]),
        "event_name": "run.completed",
        "event_type": "run",
        "severity": "error",
        "attributes": {"note": MARKER},
        "error_message": f"event error {MARKER}",
        "duration_ms": 5,
        "cost_usd": 0.001,
        "trace_id": str(run["id"]),
    })
    db.add(EVENTS, event)
    db.add(AUDIT, stamp({
        "workspace_id": str(ws_id),
        "user_id": f"user-{MARKER}",
        "action": "execute",
        "resource_type": "agent_run",
        "resource_id": str(run["id"]),
        "details": {"note": MARKER},
        "ip_address": MARKER,
    }))

    team = stamp({"workspace_id": str(ws_id), "name": "Demo Team"})
    db.add(AGENT_TEAMS, team)
    team_run = _run_row(ws_id, agent_id, team_id=str(team["id"]))
    db.add(RUNS, team_run)

    orch = stamp({"workspace_id": str(ws_id), "name": "Demo Orchestrator"})
    db.add(ORCHESTRATORS, orch)
    orch_run = _run_row(ws_id, agent_id, orchestrator_id=str(orch["id"]))
    db.add(RUNS, orch_run)

    workflow = stamp({"workspace_id": str(ws_id), "name": "Demo Workflow"})
    db.add(WORKFLOWS, workflow)
    wf_execution = stamp({
        "workflow_id": str(workflow["id"]),
        "status": "completed",
        "triggered_by": "manual",
        "trigger_event": {"note": MARKER},
        "input_data": {"input": MARKER},
        "output_data": {"response": MARKER},
        "error_message": f"workflow error {MARKER}",
        "started_at": None,
        "completed_at": None,
        "duration_ms": 9,
        "total_tokens": 18,
        "total_cost_usd": 0.01,
    })
    db.add(WORKFLOW_EXECUTIONS, wf_execution)

    tool = stamp({
        "workspace_id": str(ws_id),
        "name": "Demo Tool",
        "slug": "demo-tool-redaction",
        "is_public": False,
    })
    db.add(TOOLS, tool)
    db.add(TOOL_EXECUTIONS, stamp({
        "tool_id": str(tool["id"]),
        "execution_id": str(run["id"]),
        "status": "completed",
        "input_params": {"q": MARKER},
        "output_data": {"result": MARKER},
        "error_message": f"tool error {MARKER}",
        "started_at": None,
        "completed_at": None,
        "duration_ms": 3,
    }))

    return {
        "ws_id": ws_id,
        "agent_id": agent_id,
        "run_id": str(run["id"]),
        "event_id": str(event["id"]),
        "team_id": str(team["id"]),
        "team_run_id": str(team_run["id"]),
        "orch_id": str(orch["id"]),
        "orch_run_id": str(orch_run["id"]),
        "workflow_id": str(workflow["id"]),
        "wf_execution_id": str(wf_execution["id"]),
        "tool_id": str(tool["id"]),
    }


async def test_guest_rest_surfaces_hide_run_content(client: AsyncClient, db_session):
    ids = await _seed_demo_with_marker_run(client, db_session)
    ws, agent, run = ids["ws_id"], ids["agent_id"], ids["run_id"]
    urls = [
        f"/api/v1/workspaces/{ws}/executions",
        f"/api/v1/workspaces/{ws}/agents/{agent}/runs",
        f"/api/v1/workspaces/{ws}/agents/{agent}/runs/{run}",
        f"/api/v1/workspaces/{ws}/agents/{agent}/runs/{run}/stream",
        f"/api/v1/workspaces/{ws}/agents/{agent}/executions",
        f"/api/v1/workspaces/{ws}/agents/{agent}/executions/{run}",
        f"/api/v1/workspaces/{ws}/executions/{run}/trace",
        f"/api/v1/workspaces/{ws}/executions/{run}/graph",
        f"/api/v1/workspaces/{ws}/executions/{run}/graph/nodes",
        f"/api/v1/workspaces/{ws}/teams/{ids['team_id']}/runs",
        f"/api/v1/workspaces/{ws}/teams/{ids['team_id']}/runs/{ids['team_run_id']}",
        f"/api/v1/workspaces/{ws}/teams/{ids['team_id']}/runs/{ids['team_run_id']}/stream",
        f"/api/v1/workspaces/{ws}/orchestrators/{ids['orch_id']}/runs",
        f"/api/v1/workspaces/{ws}/orchestrators/{ids['orch_id']}/runs/{ids['orch_run_id']}",
        f"/api/v1/workspaces/{ws}/orchestrators/{ids['orch_id']}/runs/{ids['orch_run_id']}/stream",
        f"/api/v1/workspaces/{ws}/workflows/{ids['workflow_id']}/executions",
        f"/api/v1/workspaces/{ws}/workflows/{ids['workflow_id']}/executions/{ids['wf_execution_id']}",
        f"/api/v1/workspaces/{ws}/events",
        f"/api/v1/workspaces/{ws}/events/{ids['event_id']}",
        f"/api/v1/workspaces/{ws}/audit-logs",
        f"/api/v1/tools/{ids['tool_id']}/executions",
    ]
    for url in urls:
        resp = await client.get(url)
        assert resp.status_code == 200, (url, resp.text)
        assert MARKER not in resp.text, url

    # Showcase fields survive redaction.
    resp = await client.get(f"/api/v1/workspaces/{ws}/agents/{agent}/runs/{run}")
    body = resp.json()
    assert body["status"] == "completed"
    assert body["input"] is None
    assert body["output"] is None
    assert body["error_message"] is None
    assert body["session_id"] is None
    assert body["usage"]["total_tokens"] == 18
    assert body["duration_ms"] == 123
    assert body["steps"][0]["tool_name"] == "search"
    assert body["steps"][0]["tool_args"] is None


async def test_guest_graphql_surfaces_hide_run_content(client: AsyncClient, db_session):
    ids = await _seed_demo_with_marker_run(client, db_session)
    ws, agent, run = ids["ws_id"], ids["agent_id"], ids["run_id"]
    query = """
    query GuestRuns($ws: ID!, $agent: ID!, $run: ID!) {
      agentRuns(workspaceId: $ws, agentId: $agent) {
        edges { node { id status agentName sessionId input output errorMessage totalTokens costUsd durationMs } }
      }
      agentRun(workspaceId: $ws, agentId: $agent, runId: $run) {
        id status input output errorMessage sessionId
        steps { edges { node { kind toolName input output errorMessage } } }
        trace { executionId execution graph runs { id input output } steps { input output } }
      }
      executionTrace(executionId: $run) {
        executionId execution graph runs { id input output } steps { input output }
        telemetryEvents { eventName errorMessage attributes }
      }
      telemetryEvents(workspaceId: $ws) {
        edges { node { eventName errorMessage attributes } }
      }
      auditLogs(workspaceId: $ws) {
        edges { node { action userId details ipAddress } }
      }
      workflowExecutions(workspaceId: $ws, workflowId: "%s") {
        edges { node { status inputData outputData errorMessage triggerEvent totalTokens } }
      }
      toolExecutions(workspaceId: $ws, toolId: "%s") {
        edges { node { status inputParams outputData errorMessage } }
      }
    }
    """ % (ids["workflow_id"], ids["tool_id"])
    resp = await client.post(
        "/graphql",
        json={"query": query, "variables": {"ws": ws, "agent": agent, "run": run}},
    )
    assert resp.status_code == 200, resp.text
    assert MARKER not in resp.text, resp.text
    body = resp.json()
    assert "errors" not in body, body
    node = body["data"]["agentRun"]
    assert node["status"] == "COMPLETED"
    assert node["input"] is None
    assert node["output"] is None


async def test_member_reads_own_run_content_unchanged(
    client: AsyncClient, db_session, auth_headers, test_workspace
):
    ws_id = test_workspace["id"]
    agent = stamp({
        "workspace_id": str(ws_id),
        "name": "Member Agent",
        "status": "active",
    })
    db_session.add(AGENTS, agent)
    run = _run_row(ws_id, agent["id"])
    db_session.add(RUNS, run)
    db_session.add(RUN_STEPS, stamp({
        "run_id": str(run["id"]),
        "agent_id": str(agent["id"]),
        "workspace_id": str(ws_id),
        "seq": 1,
        "kind": "tool",
        "status": "completed",
        "input": f"step input {MARKER}",
        "output": f"step output {MARKER}",
        "tool_name": "search",
        "tool_args": {"q": MARKER},
    }))

    base = f"/api/v1/workspaces/{ws_id}/agents/{agent['id']}"
    for url in [
        f"{base}/runs",
        f"{base}/runs/{run['id']}",
        f"{base}/runs/{run['id']}/stream",
        f"{base}/executions",
        f"{base}/executions/{run['id']}",
        f"/api/v1/workspaces/{ws_id}/executions/{run['id']}/trace",
    ]:
        resp = await client.get(url, headers=auth_headers)
        assert resp.status_code == 200, (url, resp.text)
        assert MARKER in resp.text, url

    query = """
    query MemberRun($ws: ID!, $agent: ID!, $run: ID!) {
      agentRun(workspaceId: $ws, agentId: $agent, runId: $run) {
        input output sessionId
        steps { edges { node { input output } } }
      }
    }
    """
    resp = await client.post(
        "/graphql",
        json={
            "query": query,
            "variables": {"ws": ws_id, "agent": str(agent["id"]), "run": str(run["id"])},
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    assert MARKER in resp.text, resp.text


def test_redact_run_content_nested_and_defaults():
    run = _run_row(str(uuid.uuid4()), str(uuid.uuid4()))
    steps = [{"seq": 1, "kind": "tool", "input": MARKER, "output": MARKER,
              "tool_args": {"q": MARKER}, "status": "completed"}]

    guest = run_store.public_run(run, steps, redact_content=True)
    assert guest["input"] is None
    assert guest["output"] is None
    assert guest["session_id"] is None
    assert guest["status"] == "completed"
    assert guest["usage"]["total_tokens"] == 18
    assert guest["steps"][0]["tool_args"] is None

    member = run_store.public_run(run, steps)
    assert MARKER in member["input"]
    assert MARKER in member["steps"][0]["output"]

    guest_exec = run_store.project_execution(run, redact_content=True)
    assert guest_exec["input_data"] is None
    assert guest_exec["output_data"] is None
    assert guest_exec["error_message"] is None
    assert guest_exec["status"] == "completed"

    member_exec = run_store.project_execution(run)
    assert MARKER in str(member_exec["input_data"])
