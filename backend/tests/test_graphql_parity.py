"""GraphQL parity tests (PR 3).

For each core read, the same data is fetched over REST and over
GraphQL and the rows, the order, and the totals must agree. A
parity failure blocks the PR. Pagination tests walk a connection
with ``first`` / ``after`` (and ``last`` / ``before``) until the
walk ends and assert every row appears exactly once, and that
``totalCount`` equals the REST total.
"""

import pytest
from httpx import AsyncClient


async def _gql(client: AsyncClient, query: str, headers: dict | None = None):
    resp = await client.post("/graphql", json={"query": query}, headers=headers or {})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _create_agent(client, headers, ws_id, **overrides):
    payload = {"name": "Test Agent", "model_name": "gpt-4o", **overrides}
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/agents/", json=payload, headers=headers
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _rest_agents(client, headers, ws_id):
    resp = await client.get(
        f"/api/v1/workspaces/{ws_id}/agents/", headers=headers
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


AGENTS_QUERY = """
query Agents($workspaceId: ID!, $first: Int, $after: String) {
  agents(workspaceId: $workspaceId, first: $first, after: $after) {
    totalCount
    edges { cursor node { id workspaceId name description systemPrompt modelProvider modelName temperature maxTokens config status version published warnings createdAt } }
    pageInfo { hasNextPage hasPreviousPage startCursor endCursor }
  }
}
"""


async def _gql_agents(client, headers, ws_id, first=None, after=None):
    variables = {"workspaceId": ws_id}
    if first is not None:
        variables["first"] = first
    if after is not None:
        variables["after"] = after
    resp = await client.post(
        "/graphql", json={"query": AGENTS_QUERY, "variables": variables}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body, body
    return body["data"]["agents"]


class TestAgentsParity:
    async def test_agents_list_matches_rest_rows_order_and_total(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        created = [
            await _create_agent(client, auth_headers, ws_id, name=f"Parity {i}")
            for i in range(3)
        ]
        rest = await _rest_agents(client, auth_headers, ws_id)
        gql = await _gql_agents(client, auth_headers, ws_id)
        assert gql["totalCount"] == len(rest) == 3
        assert [e["node"]["id"] for e in gql["edges"]] == [a["id"] for a in rest]
        assert {e["node"]["name"] for e in gql["edges"]} == {
            c["name"] for c in created
        }
        by_id = {a["id"]: a for a in rest}
        for edge in gql["edges"]:
            node = edge["node"]
            row = by_id[node["id"]]
            assert node["workspaceId"] == row["workspace_id"]
            assert node["name"] == row["name"]
            assert node["modelProvider"] == row["model_provider"]
            assert node["modelName"] == row["model_name"]
            assert node["temperature"] == row["temperature"]
            assert node["maxTokens"] == row["max_tokens"]
            assert node["config"] == row["config"]
            assert node["status"] == row["status"].upper()
            assert node["version"] == row["version"]
            assert node["published"] == row["published"]
            assert node["warnings"] == row["warnings"]

    async def test_agent_single_matches_rest(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        created = await _create_agent(
            client, auth_headers, ws_id, name="Single", description="one agent"
        )
        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/agents/{created['id']}",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        rest = resp.json()
        body = await _gql(
            client,
            f"""{{ agent(workspaceId: "{ws_id}", id: "{created['id']}") {{
              id workspaceId name description modelProvider modelName status version
            }} }}""",
            auth_headers,
        )
        assert "errors" not in body, body
        node = body["data"]["agent"]
        assert node["id"] == rest["id"]
        assert node["workspaceId"] == rest["workspace_id"]
        assert node["name"] == rest["name"]
        assert node["description"] == rest["description"]
        assert node["modelProvider"] == rest["model_provider"]
        assert node["status"] == rest["status"].upper()

    async def test_agent_in_other_workspace_is_not_found(
        self, client, auth_headers, second_user, test_workspace
    ):
        ws_id = test_workspace["id"]
        created = await _create_agent(client, auth_headers, ws_id, name="Elsewhere")
        other = await client.post(
            "/api/v1/workspaces/",
            json={"name": "Other Workspace"},
            headers=second_user["auth_headers"],
        )
        assert other.status_code == 201, other.text
        other_id = other.json()["id"]
        body = await _gql(
            client,
            f"""{{ agent(workspaceId: "{other_id}", id: "{created['id']}") {{ id }} }}""",
            auth_headers,
        )
        # The workspace check fails first, so this is FORBIDDEN.
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "FORBIDDEN"
        body = await _gql(
            client,
            f"""{{ agent(workspaceId: "{ws_id}", id: "00000000-0000-0000-0000-000000000000") {{ id }} }}""",
            auth_headers,
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "NOT_FOUND"


class TestAgentsPagination:
    async def test_forward_walk_covers_every_row_once(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        for i in range(5):
            await _create_agent(client, auth_headers, ws_id, name=f"Page {i}")
        rest = await _rest_agents(client, auth_headers, ws_id)
        assert len(rest) == 5
        seen = []
        after = None
        while True:
            page = await _gql_agents(client, auth_headers, ws_id, first=2, after=after)
            assert page["totalCount"] == 5
            seen.extend(e["node"]["id"] for e in page["edges"])
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]
            assert after
        assert seen == [a["id"] for a in rest]
        assert len(set(seen)) == 5

    async def test_backward_walk_covers_every_row_once(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        for i in range(5):
            await _create_agent(client, auth_headers, ws_id, name=f"Back {i}")
        rest = await _rest_agents(client, auth_headers, ws_id)
        body = await _gql(
            client,
            f"""{{ agents(workspaceId: "{ws_id}", last: 2) {{
              totalCount
              edges {{ node {{ id }} }}
              pageInfo {{ hasPreviousPage startCursor endCursor }}
            }} }}""",
            auth_headers,
        )
        assert "errors" not in body, body
        page = body["data"]["agents"]
        assert page["totalCount"] == 5
        seen = [e["node"]["id"] for e in page["edges"]]
        assert page["pageInfo"]["hasPreviousPage"] is True
        while page["pageInfo"]["hasPreviousPage"]:
            before = page["pageInfo"]["startCursor"]
            resp = await client.post(
                "/graphql",
                json={
                    "query": """query Agents($workspaceId: ID!, $before: String) {
                      agents(workspaceId: $workspaceId, last: 2, before: $before) {
                        edges { node { id } }
                        pageInfo { hasPreviousPage startCursor }
                      }
                    }""",
                    "variables": {"workspaceId": ws_id, "before": before},
                },
                headers=auth_headers,
            )
            body = resp.json()
            assert "errors" not in body, body
            page = body["data"]["agents"]
            seen = [e["node"]["id"] for e in page["edges"]] + seen
        assert seen == [a["id"] for a in rest]
        assert len(set(seen)) == 5

    async def test_first_over_cap_errors(
        self, client, auth_headers, test_workspace
    ):
        body = await _gql(
            client,
            f"""{{ agents(workspaceId: "{test_workspace['id']}", first: 101) {{
              edges {{ node {{ id }} }}
            }} }}""",
            auth_headers,
        )
        assert body.get("errors"), body


class TestWorkspacesParity:
    async def test_workspaces_list_matches_rest(
        self, client, auth_headers, test_workspace
    ):
        resp = await client.get("/api/v1/workspaces/", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        rest = resp.json()
        body = await _gql(
            client,
            """{ workspaces { totalCount edges { node { id slug ownerId memberCount role isDemo name } } pageInfo { hasNextPage } } }""",
            auth_headers,
        )
        assert "errors" not in body, body
        gql = body["data"]["workspaces"]
        assert gql["totalCount"] == len(rest)
        assert [e["node"]["id"] for e in gql["edges"]] == [w["id"] for w in rest]
        by_id = {w["id"]: w for w in rest}
        for edge in gql["edges"]:
            node = edge["node"]
            row = by_id[node["id"]]
            assert node["slug"] == row["slug"]
            assert node["ownerId"] == row["owner_id"]
            assert node["memberCount"] == row["member_count"]
            assert node["role"] == row["role"]
            assert node["isDemo"] == row["is_demo"]

    async def test_workspace_single_matches_rest(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        rest = resp.json()
        body = await _gql(
            client,
            f"""{{ workspace(id: "{ws_id}") {{
              id name slug ownerId memberCount role isDemo
            }} }}""",
            auth_headers,
        )
        assert "errors" not in body, body
        node = body["data"]["workspace"]
        assert node["id"] == rest["id"]
        assert node["slug"] == rest["slug"]
        assert node["ownerId"] == rest["owner_id"]
        assert node["memberCount"] == rest["member_count"]
        assert node["role"] == rest["role"]

    async def test_workspace_nested_agents_match_rest(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        for i in range(3):
            await _create_agent(client, auth_headers, ws_id, name=f"Nested {i}")
        rest = await _rest_agents(client, auth_headers, ws_id)
        body = await _gql(
            client,
            f"""{{ workspace(id: "{ws_id}") {{
              agents(first: 10) {{
                totalCount
                edges {{ node {{ id name }} }}
                pageInfo {{ hasNextPage }}
              }}
            }} }}""",
            auth_headers,
        )
        assert "errors" not in body, body
        nested = body["data"]["workspace"]["agents"]
        assert nested["totalCount"] == len(rest) == 3
        assert nested["pageInfo"]["hasNextPage"] is False
        assert [e["node"]["id"] for e in nested["edges"]] == [
            a["id"] for a in rest
        ]


DASHBOARD_STATS_QUERY = """
query DashboardStats($workspaceId: ID, $days: Int) {
  dashboardStats(workspaceId: $workspaceId, days: $days) {
    workspaceCount modelCount callCount totalTokens totalCostUsd keyCount
    configuredProviders firstWs isGuest isDemo demoAvailable
    demoWorkspace { id name }
    workspaces { id name role createdAt }
    workspace {
      agentCount workflowCount promptCount toolCount teamCount secretCount
      artifactCount telemetryEvents telemetryErrors callCount totalTokens
      totalCostUsd runCount
      recentRuns { runId agentId agentName status model totalTokens costUsd createdAt }
    }
  }
}
"""

WORKSPACE_STATS_QUERY = """
query WorkspaceStats($workspaceId: ID!) {
  workspaceStats(workspaceId: $workspaceId) {
    agentCount workflowCount promptCount toolCount artifactCount secretCount memberCount
  }
}
"""


async def _rest_dashboard_stats(client, headers, ws_id, days=7):
    params = {"days": days}
    if ws_id:
        params["workspace_id"] = ws_id
    resp = await client.get(
        "/api/v1/dashboard/stats", params=params, headers=headers
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _gql_dashboard_stats(client, headers, ws_id, days=7):
    resp = await client.post(
        "/graphql",
        json={
            "query": DASHBOARD_STATS_QUERY,
            "variables": {"workspaceId": ws_id, "days": days},
        },
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body, body
    return body["data"]["dashboardStats"]


def _assert_dashboard_matches(rest: dict, gql: dict) -> None:
    """Same rows, same order, same totals: REST vs GraphQL."""
    assert gql["workspaceCount"] == rest["workspace_count"]
    assert gql["modelCount"] == rest["model_count"]
    assert gql["callCount"] == rest["call_count"]
    assert gql["totalTokens"] == rest["total_tokens"]
    assert gql["totalCostUsd"] == rest["total_cost_usd"]
    assert gql["keyCount"] == rest["key_count"]
    assert gql["configuredProviders"] == rest["configured_providers"]
    assert gql["firstWs"] == rest["first_ws"]
    assert gql["isGuest"] == rest.get("is_guest", False)
    assert gql["isDemo"] == rest.get("is_demo", False)
    assert gql["demoAvailable"] == rest.get("demo_available", False)
    rest_demo = rest.get("demo_workspace")
    if rest_demo is None:
        assert gql["demoWorkspace"] is None
    else:
        assert gql["demoWorkspace"]["id"] == rest_demo["id"]
        assert gql["demoWorkspace"]["name"] == rest_demo["name"]
    assert [w["id"] for w in gql["workspaces"]] == [
        w["id"] for w in rest["workspaces"]
    ]
    for gql_w, rest_w in zip(gql["workspaces"], rest["workspaces"]):
        assert gql_w["name"] == rest_w["name"]
        assert gql_w["role"] == rest_w.get("role")
    rest_ws = rest.get("workspace")
    if rest_ws is None:
        assert gql["workspace"] is None
        return
    ws = gql["workspace"]
    assert ws["agentCount"] == rest_ws["agent_count"]
    assert ws["workflowCount"] == rest_ws["workflow_count"]
    assert ws["promptCount"] == rest_ws["prompt_count"]
    assert ws["toolCount"] == rest_ws["tool_count"]
    assert ws["teamCount"] == rest_ws["team_count"]
    assert ws["secretCount"] == rest_ws["secret_count"]
    assert ws["artifactCount"] == rest_ws["artifact_count"]
    assert ws["telemetryEvents"] == rest_ws["telemetry_events"]
    assert ws["telemetryErrors"] == rest_ws["telemetry_errors"]
    assert ws["callCount"] == rest_ws["call_count"]
    assert ws["totalTokens"] == rest_ws["total_tokens"]
    assert ws["totalCostUsd"] == rest_ws["total_cost_usd"]
    assert ws["runCount"] == rest_ws["run_count"]
    assert [r["runId"] for r in ws["recentRuns"]] == [
        r["run_id"] for r in rest_ws["recent_runs"]
    ]
    for gql_r, rest_r in zip(ws["recentRuns"], rest_ws["recent_runs"]):
        assert gql_r["agentId"] == rest_r["agent_id"]
        assert gql_r["agentName"] == rest_r["agent_name"]
        assert gql_r["status"] == rest_r["status"]
        assert gql_r["model"] == rest_r["model"]
        assert gql_r["totalTokens"] == rest_r["total_tokens"]
        assert gql_r["costUsd"] == rest_r["cost_usd"]


class TestDashboardParity:
    async def test_dashboard_stats_matches_rest_with_agents(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        await _create_agent(client, auth_headers, ws_id, name="Dash One")
        await _create_agent(client, auth_headers, ws_id, name="Dash Two")
        rest = await _rest_dashboard_stats(client, auth_headers, ws_id)
        gql = await _gql_dashboard_stats(client, auth_headers, ws_id)
        _assert_dashboard_matches(rest, gql)
        assert gql["workspaceCount"] == 1
        assert gql["workspace"]["agentCount"] == 2

    async def test_dashboard_stats_no_workspace_arg_matches_rest(
        self, client, auth_headers, test_workspace
    ):
        rest = await _rest_dashboard_stats(client, auth_headers, None)
        gql = await _gql_dashboard_stats(client, auth_headers, None)
        _assert_dashboard_matches(rest, gql)
        assert gql["firstWs"] == test_workspace["id"]

    async def test_dashboard_stats_stale_workspace_falls_back_like_rest(
        self, client, auth_headers, test_workspace
    ):
        # A persisted selection pointing at a deleted workspace heals to
        # the default on both surfaces, never a FORBIDDEN.
        phantom = "00000000-0000-0000-0000-000000000000"
        rest = await _rest_dashboard_stats(client, auth_headers, phantom)
        gql = await _gql_dashboard_stats(client, auth_headers, phantom)
        _assert_dashboard_matches(rest, gql)
        assert gql["firstWs"] == test_workspace["id"]

    async def test_dashboard_stats_guest_matches_rest(self, client, test_workspace):
        # No demo workspace is seeded in the fake Firestore, so both
        # surfaces answer the zeroed guest payload with demo_available
        # false. The point is they agree, not that demo numbers exist.
        rest = await _rest_dashboard_stats(client, {}, None)
        gql = await _gql_dashboard_stats(client, {}, None)
        _assert_dashboard_matches(rest, gql)
        assert gql["isGuest"] is True
        assert gql["demoAvailable"] is False

    async def test_workspace_stats_matches_rest(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        await _create_agent(client, auth_headers, ws_id, name="WS One")
        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/stats", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        rest = resp.json()
        resp = await client.post(
            "/graphql",
            json={
                "query": WORKSPACE_STATS_QUERY,
                "variables": {"workspaceId": ws_id},
            },
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert "errors" not in body, body
        gql = body["data"]["workspaceStats"]
        assert gql["agentCount"] == rest["agent_count"] == 1
        assert gql["workflowCount"] == rest["workflow_count"]
        assert gql["promptCount"] == rest["prompt_count"]
        assert gql["toolCount"] == rest["tool_count"]
        assert gql["artifactCount"] == rest["artifact_count"]
        assert gql["secretCount"] == rest["secret_count"]
        assert gql["memberCount"] == rest["member_count"] == 1

    async def test_workspace_stats_other_owner_is_forbidden(
        self, client, auth_headers, second_user, test_workspace
    ):
        wb = await client.post(
            "/api/v1/workspaces/",
            json={"name": "Other Workspace"},
            headers=second_user["auth_headers"],
        )
        assert wb.status_code == 201, wb.text
        other_id = wb.json()["id"]
        body = await _gql(
            client,
            f'{{ workspaceStats(workspaceId: "{other_id}") {{ agentCount }} }}',
            auth_headers,
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "FORBIDDEN"

    async def test_workspace_stats_missing_workspace_is_not_found(
        self, client, auth_headers, test_workspace
    ):
        body = await _gql(
            client,
            '{ workspaceStats(workspaceId: "00000000-0000-0000-0000-000000000000") { agentCount } }',
            auth_headers,
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "NOT_FOUND"


# ─── PR 5: runs and telemetry ───────────────────────────────────

from app.core.db import now_iso
from app.models.telemetry import AuditAction
from app.schemas.telemetry import TelemetryEventCreate
from app.services import run_store, telemetry_service


async def _seed_run(db, agent_row, session_id="sess-1", **overrides):
    """A finished run with two steps, seeded straight into the store.

    No LLM call: the row is built with ``run_store`` exactly as the
    runtime builds it, then finished so tokens, cost and duration
    are set the same way REST sees them.
    """
    run = await run_store.create_run(
        db,
        agent_row,
        "hello",
        session_id=session_id,
        mode="sync",
        trigger_source="manual",
        **overrides,
    )
    run["started_at"] = now_iso()
    await run_store.add_step(
        db,
        run,
        {
            "kind": "model",
            "name": "llm",
            "model": "gpt-4o",
            "provider": "openai",
            "input": "hello",
            "output": "hi",
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "cost_usd": 0.001,
        },
    )
    await run_store.add_step(
        db,
        run,
        {
            "kind": "tool",
            "name": "search",
            "tool_name": "search",
            "tool_version": "1",
            "input": "q",
            "output": "result",
            "duration_ms": 120,
        },
    )
    run_store.finish_run(db, run, "completed", output="hi")
    return run


async def _rest_runs(client, headers, ws_id, agent_id):
    resp = await client.get(
        f"/api/v1/workspaces/{ws_id}/agents/{agent_id}/runs",
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


AGENT_RUNS_QUERY = """
query AgentRuns($workspaceId: ID!, $agentId: ID!, $first: Int, $after: String) {
  agentRuns(workspaceId: $workspaceId, agentId: $agentId, first: $first, after: $after) {
    totalCount
    edges { cursor node { id agentId agentName workspaceId sessionId status mode triggerSource input output errorMessage promptTokens completionTokens totalTokens costUsd stepCount parentRunId childRunIds startedAt completedAt durationMs } }
    pageInfo { hasNextPage endCursor }
  }
}
"""

AGENT_RUN_QUERY = """
query AgentRun($workspaceId: ID!, $agentId: ID!, $runId: ID!) {
  agentRun(workspaceId: $workspaceId, agentId: $agentId, runId: $runId) {
    id agentId agentName workspaceId sessionId status mode triggerSource input output
    promptTokens completionTokens totalTokens costUsd stepCount durationMs
    agent { id name }
    steps(first: 50) {
      totalCount
      edges { node { seq kind name status model provider input output toolName toolVersion durationMs promptTokens completionTokens costUsd errorMessage attempts runId } }
    }
    telemetryEvents(first: 50) {
      totalCount
      edges { node { id eventName } }
    }
    trace { executionId kind workspaceId totals { tokens costUsd runTokens runCostUsd totalsAgree } runs { id } steps { seq kind } }
  }
}
"""


async def _gql_agent_runs(client, headers, ws_id, agent_id, first=None, after=None):
    variables = {"workspaceId": ws_id, "agentId": agent_id}
    if first is not None:
        variables["first"] = first
    if after is not None:
        variables["after"] = after
    resp = await client.post(
        "/graphql",
        json={"query": AGENT_RUNS_QUERY, "variables": variables},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body, body
    return body["data"]["agentRuns"]


async def _gql_agent_run(client, headers, ws_id, agent_id, run_id):
    resp = await client.post(
        "/graphql",
        json={
            "query": AGENT_RUN_QUERY,
            "variables": {
                "workspaceId": ws_id,
                "agentId": agent_id,
                "runId": run_id,
            },
        },
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body, body
    return body["data"]["agentRun"]


class TestRunTraceParity:
    async def test_agent_run_trace_matches_rest(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws_id = test_workspace["id"]
        agent = await _create_agent(client, auth_headers, ws_id, name="Trace")
        run = await _seed_run(db_session, agent)
        event = await telemetry_service.create_event(
            db_session,
            ws_id,
            TelemetryEventCreate(
                event_name="agent.run",
                event_type="agent.run",
                severity="info",
            ),
            execution_id=run["id"],
        )
        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/agents/{agent['id']}/runs/{run['id']}",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        rest = resp.json()
        gql = await _gql_agent_run(
            client, auth_headers, ws_id, agent["id"], run["id"]
        )
        assert gql["id"] == rest["run_id"]
        assert gql["agentId"] == rest["agent_id"]
        assert gql["agentName"] == rest["agent_name"]
        assert gql["workspaceId"] == rest["workspace_id"]
        assert gql["sessionId"] == rest["session_id"]
        assert gql["status"] == rest["status"].upper()
        assert gql["mode"] == rest["mode"]
        assert gql["triggerSource"] == rest["trigger_source"]
        assert gql["input"] == rest["input"]
        assert gql["output"] == rest["output"]
        assert gql["promptTokens"] == rest["usage"]["prompt_tokens"] == 10
        assert gql["completionTokens"] == rest["usage"]["completion_tokens"] == 5
        assert gql["totalTokens"] == rest["usage"]["total_tokens"] == 15
        assert gql["costUsd"] == rest["usage"]["cost_usd"]
        assert gql["stepCount"] == rest["step_count"] == 2
        assert gql["durationMs"] == rest["duration_ms"]
        assert gql["agent"]["id"] == agent["id"]
        assert gql["agent"]["name"] == agent["name"]
        steps = gql["steps"]
        assert steps["totalCount"] == len(rest["steps"]) == 2
        for gql_step, rest_step in zip(
            [e["node"] for e in steps["edges"]], rest["steps"]
        ):
            assert gql_step["seq"] == rest_step["seq"]
            assert gql_step["kind"] == rest_step["kind"]
            assert gql_step["name"] == rest_step["name"]
            assert gql_step["status"] == rest_step["status"]
            assert gql_step["model"] == rest_step["model"]
            assert gql_step["provider"] == rest_step["provider"]
            assert gql_step["input"] == rest_step["input"]
            assert gql_step["output"] == rest_step["output"]
            assert gql_step["toolName"] == rest_step["tool_name"]
            assert gql_step["toolVersion"] == rest_step["tool_version"]
            assert gql_step["durationMs"] == rest_step["duration_ms"]
            assert gql_step["promptTokens"] == rest_step["prompt_tokens"]
            assert gql_step["completionTokens"] == rest_step["completion_tokens"]
            assert gql_step["costUsd"] == rest_step["cost_usd"]
            assert gql_step["attempts"] == rest_step["attempts"]
            assert gql_step["runId"] == run["id"]
        trace = gql["trace"]
        assert trace["executionId"] == run["id"]
        assert trace["workspaceId"] == ws_id
        assert [r["id"] for r in trace["runs"]] == [run["id"]]
        assert [s["seq"] for s in trace["steps"]] == [1, 2]
        assert trace["totals"]["runTokens"] == 15
        assert trace["totals"]["runCostUsd"] == rest["usage"]["cost_usd"]
        events = gql["telemetryEvents"]
        assert events["totalCount"] == 1
        assert events["edges"][0]["node"]["id"] == event["id"]
        assert events["edges"][0]["node"]["eventName"] == "agent.run"

    async def test_agent_runs_list_matches_rest_rows_order_and_total(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws_id = test_workspace["id"]
        agent = await _create_agent(client, auth_headers, ws_id, name="List")
        seeded = [
            await _seed_run(db_session, agent, session_id=f"sess-{i}")
            for i in range(3)
        ]
        rest = await _rest_runs(client, auth_headers, ws_id, agent["id"])
        gql = await _gql_agent_runs(client, auth_headers, ws_id, agent["id"])
        assert gql["totalCount"] == rest["total"] == 3
        assert [e["node"]["id"] for e in gql["edges"]] == [
            r["run_id"] for r in rest["runs"]
        ]
        assert {e["node"]["id"] for e in gql["edges"]} == {
            r["id"] for r in seeded
        }
        by_id = {r["run_id"]: r for r in rest["runs"]}
        for edge in gql["edges"]:
            node = edge["node"]
            row = by_id[node["id"]]
            assert node["status"] == row["status"].upper()
            assert node["totalTokens"] == row["usage"]["total_tokens"]
            assert node["costUsd"] == row["usage"]["cost_usd"]
            assert node["stepCount"] == row["step_count"]

    async def test_agent_runs_nested_on_agent_match_rest(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws_id = test_workspace["id"]
        agent = await _create_agent(client, auth_headers, ws_id, name="Nested")
        await _seed_run(db_session, agent, session_id="n-1")
        await _seed_run(db_session, agent, session_id="n-2")
        rest = await _rest_runs(client, auth_headers, ws_id, agent["id"])
        body = await _gql(
            client,
            f"""{{ agent(workspaceId: "{ws_id}", id: "{agent['id']}") {{
              runs(first: 10) {{
                totalCount
                edges {{ node {{ id }} }}
                pageInfo {{ hasNextPage }}
              }}
            }} }}""",
            auth_headers,
        )
        assert "errors" not in body, body
        nested = body["data"]["agent"]["runs"]
        assert nested["totalCount"] == len(rest["runs"]) == 2
        assert nested["pageInfo"]["hasNextPage"] is False
        assert [e["node"]["id"] for e in nested["edges"]] == [
            r["run_id"] for r in rest["runs"]
        ]

    async def test_agent_run_in_other_agent_is_not_found(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws_id = test_workspace["id"]
        agent = await _create_agent(client, auth_headers, ws_id, name="One")
        other = await _create_agent(client, auth_headers, ws_id, name="Two")
        run = await _seed_run(db_session, agent)
        body = await _gql(
            client,
            f"""{{ agentRun(workspaceId: "{ws_id}", agentId: "{other['id']}", runId: "{run['id']}") {{ id }} }}""",
            auth_headers,
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "NOT_FOUND"

    async def test_execution_trace_matches_rest(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws_id = test_workspace["id"]
        agent = await _create_agent(client, auth_headers, ws_id, name="Trace2")
        run = await _seed_run(db_session, agent)
        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/executions/{run['id']}/trace",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        rest = resp.json()
        body = await _gql(
            client,
            f"""{{ executionTrace(executionId: "{run['id']}") {{
              executionId kind workspaceId
              runs {{ id }}
              steps {{ seq kind }}
              telemetryEvents {{ id }}
              totals {{ tokens costUsd runTokens runCostUsd totalsAgree }}
            }} }}""",
            auth_headers,
        )
        assert "errors" not in body, body
        gql = body["data"]["executionTrace"]
        assert gql["executionId"] == rest["execution_id"]
        assert gql["kind"] == rest["kind"]
        assert gql["workspaceId"] == rest["workspace_id"]
        assert [r["id"] for r in gql["runs"]] == [
            r["run_id"] for r in rest["runs"]
        ]
        assert [s["seq"] for s in gql["steps"]] == [
            s["seq"] for s in rest["steps"]
        ]
        assert gql["totals"]["tokens"] == rest["totals"]["tokens"]
        assert gql["totals"]["costUsd"] == rest["totals"]["cost_usd"]
        assert gql["totals"]["runTokens"] == rest["totals"]["run_tokens"]
        assert gql["totals"]["runCostUsd"] == rest["totals"]["run_cost_usd"]
        assert gql["totals"]["totalsAgree"] == rest["totals"]["totals_agree"]

    async def test_execution_trace_missing_is_not_found(
        self, client, auth_headers, test_workspace
    ):
        body = await _gql(
            client,
            '{ executionTrace(executionId: "00000000-0000-0000-0000-000000000000") { executionId } }',
            auth_headers,
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "NOT_FOUND"


class TestAgentRunsPagination:
    async def test_forward_walk_covers_every_row_once(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws_id = test_workspace["id"]
        agent = await _create_agent(client, auth_headers, ws_id, name="Pages")
        for i in range(5):
            await _seed_run(db_session, agent, session_id=f"p-{i}")
        rest = await _rest_runs(client, auth_headers, ws_id, agent["id"])
        assert len(rest["runs"]) == 5
        seen = []
        after = None
        while True:
            page = await _gql_agent_runs(
                client, auth_headers, ws_id, agent["id"], first=2, after=after
            )
            assert page["totalCount"] == 5
            seen.extend(e["node"]["id"] for e in page["edges"])
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]
            assert after
        assert seen == [r["run_id"] for r in rest["runs"]]
        assert len(set(seen)) == 5


class TestOrchestratorTeamRunParity:
    async def _make_orchestrator(self, client, headers, ws_id, supervisor_id, member_id):
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/orchestrators",
            json={
                "name": "Orch",
                "supervisor_agent_id": supervisor_id,
                "members": [{"agent_id": member_id, "role": "member"}],
            },
            headers=headers,
        )
        assert resp.status_code == 201, resp.text
        return resp.json()

    async def _make_team(self, client, headers, ws_id, supervisor_id, member_id):
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/teams",
            json={
                "name": "Team",
                "supervisor_agent_id": supervisor_id,
                "members": [{"agent_id": member_id, "role": "member"}],
            },
            headers=headers,
        )
        assert resp.status_code == 201, resp.text
        return resp.json()

    async def test_orchestrator_runs_match_rest_with_child(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws_id = test_workspace["id"]
        agent = await _create_agent(client, auth_headers, ws_id, name="Sup")
        member = await _create_agent(client, auth_headers, ws_id, name="Member")
        orch = await self._make_orchestrator(
            client, auth_headers, ws_id, agent["id"], member["id"]
        )
        parent = await _seed_run(
            db_session, agent, session_id="o-1", orchestrator_id=orch["id"]
        )
        child = await _seed_run(
            db_session,
            agent,
            session_id="o-1-child",
            orchestrator_id=orch["id"],
            parent_run_id=parent["id"],
        )
        parent["child_run_ids"] = [child["id"]]
        run_store.save_run(db_session, parent)
        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/orchestrators/{orch['id']}/runs",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        rest = resp.json()
        body = await _gql(
            client,
            f"""{{ orchestratorRuns(workspaceId: "{ws_id}", orchestratorId: "{orch['id']}") {{
              totalCount
              edges {{ node {{ id status totalTokens }} }}
            }} }}""",
            auth_headers,
        )
        assert "errors" not in body, body
        gql = body["data"]["orchestratorRuns"]
        assert gql["totalCount"] == rest["total"] == 1
        assert [e["node"]["id"] for e in gql["edges"]] == [
            r["run_id"] for r in rest["runs"]
        ]
        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/orchestrators/{orch['id']}/runs/{parent['id']}",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        rest_run = resp.json()
        body = await _gql(
            client,
            f"""{{ orchestratorRun(workspaceId: "{ws_id}", orchestratorId: "{orch['id']}", runId: "{parent['id']}") {{
              id status totalTokens
              steps {{ totalCount }}
              childRuns {{ totalCount edges {{ node {{ id parentRunId }} }} }}
            }} }}""",
            auth_headers,
        )
        assert "errors" not in body, body
        node = body["data"]["orchestratorRun"]
        assert node["id"] == rest_run["run_id"]
        assert node["status"] == rest_run["status"].upper()
        assert node["totalTokens"] == rest_run["usage"]["total_tokens"]
        assert node["steps"]["totalCount"] == len(rest_run["steps"]) == 2
        assert node["childRuns"]["totalCount"] == len(rest_run["child_runs"]) == 1
        assert node["childRuns"]["edges"][0]["node"]["id"] == child["id"]
        assert node["childRuns"]["edges"][0]["node"]["parentRunId"] == parent["id"]

    async def test_team_runs_match_rest(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws_id = test_workspace["id"]
        agent = await _create_agent(client, auth_headers, ws_id, name="Sup2")
        member = await _create_agent(client, auth_headers, ws_id, name="Member2")
        team = await self._make_team(
            client, auth_headers, ws_id, agent["id"], member["id"]
        )
        parent = await _seed_run(
            db_session, agent, session_id="t-1", team_id=team["id"]
        )
        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/teams/{team['id']}/runs",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        rest = resp.json()
        body = await _gql(
            client,
            f"""{{ teamRuns(workspaceId: "{ws_id}", teamId: "{team['id']}") {{
              totalCount
              edges {{ node {{ id status }} }}
            }} }}""",
            auth_headers,
        )
        assert "errors" not in body, body
        gql = body["data"]["teamRuns"]
        assert gql["totalCount"] == rest["total"] == 1
        assert gql["edges"][0]["node"]["id"] == rest["runs"][0]["run_id"]
        body = await _gql(
            client,
            f"""{{ teamRun(workspaceId: "{ws_id}", teamId: "{team['id']}", runId: "{parent['id']}") {{
              id status totalTokens
            }} }}""",
            auth_headers,
        )
        assert "errors" not in body, body
        node = body["data"]["teamRun"]
        assert node["id"] == parent["id"]
        assert node["totalTokens"] == 15

    async def test_team_run_child_is_not_found_as_team_run(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws_id = test_workspace["id"]
        agent = await _create_agent(client, auth_headers, ws_id, name="Sup3")
        member = await _create_agent(client, auth_headers, ws_id, name="Member3")
        team = await self._make_team(
            client, auth_headers, ws_id, agent["id"], member["id"]
        )
        parent = await _seed_run(
            db_session, agent, session_id="t-2", team_id=team["id"]
        )
        child = await _seed_run(
            db_session,
            agent,
            session_id="t-2-child",
            team_id=team["id"],
            parent_run_id=parent["id"],
        )
        body = await _gql(
            client,
            f"""{{ teamRun(workspaceId: "{ws_id}", teamId: "{team['id']}", runId: "{child['id']}") {{ id }} }}""",
            auth_headers,
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "NOT_FOUND"


TELEMETRY_EVENTS_QUERY = """
query TelemetryEvents($workspaceId: ID!, $eventType: String, $severity: EventSeverity, $executionId: ID, $first: Int, $after: String) {
  telemetryEvents(workspaceId: $workspaceId, eventType: $eventType, severity: $severity, executionId: $executionId, first: $first, after: $after) {
    totalCount
    edges { node { id eventName eventType severity attributes durationMs errorMessage costUsd traceId createdAt run { id } } }
    pageInfo { hasNextPage endCursor }
  }
}
"""

TELEMETRY_STATS_QUERY = """
query TelemetryStats($workspaceId: ID!, $days: Int) {
  telemetryStats(workspaceId: $workspaceId, days: $days) {
    periodDays totalEvents errors totalCostUsd telemetryEventCostUsd avgDurationMs
    eventsByType auditByAction llmCalls totalTokens llmCostUsd agentRuns
  }
}
"""

AUDIT_LOGS_QUERY = """
query AuditLogs($workspaceId: ID!, $action: AuditAction, $resourceType: String) {
  auditLogs(workspaceId: $workspaceId, action: $action, resourceType: $resourceType) {
    totalCount
    edges { node { id workspaceId userId action resourceType resourceId details ipAddress createdAt } }
  }
}
"""


async def _seed_event(client, headers, ws_id, **overrides):
    payload = {
        "event_name": "agent.run",
        "event_type": "agent.run",
        "severity": "info",
        "attributes": {"agent_id": "a1"},
        "duration_ms": 10,
        "cost_usd": 0.002,
    }
    payload.update(overrides)
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/events", json=payload, headers=headers
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _rest_events(client, headers, ws_id, params=None):
    resp = await client.get(
        f"/api/v1/workspaces/{ws_id}/events",
        params=params or {},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _gql_events(client, headers, ws_id, **variables):
    variables = {"workspaceId": ws_id, **variables}
    resp = await client.post(
        "/graphql",
        json={"query": TELEMETRY_EVENTS_QUERY, "variables": variables},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body, body
    return body["data"]["telemetryEvents"]


class TestTelemetryParity:
    async def test_telemetry_events_match_rest_rows_order_and_total(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        created = [
            await _seed_event(
                client,
                auth_headers,
                ws_id,
                event_name=f"run.{i}",
                event_type="agent.run",
                severity="info" if i < 2 else "error",
                duration_ms=10 + i,
                cost_usd=0.002,
            )
            for i in range(3)
        ]
        rest = await _rest_events(client, auth_headers, ws_id)
        gql = await _gql_events(client, auth_headers, ws_id)
        assert gql["totalCount"] == len(rest) == 3
        assert [e["node"]["id"] for e in gql["edges"]] == [e["id"] for e in rest]
        assert {e["node"]["id"] for e in gql["edges"]} == {
            e["id"] for e in created
        }
        by_id = {e["id"]: e for e in rest}
        for edge in gql["edges"]:
            node = edge["node"]
            row = by_id[node["id"]]
            assert node["eventName"] == row["event_name"]
            assert node["eventType"] == row["event_type"]
            assert node["severity"] == row["severity"].upper()
            assert node["attributes"] == row["attributes"]
            assert node["durationMs"] == row["duration_ms"]
            assert node["costUsd"] == row["cost_usd"]
            assert node["traceId"] == row["trace_id"]
            assert node["run"] is None

    async def test_telemetry_events_filters_match_rest(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        await _seed_event(
            client, auth_headers, ws_id, event_type="agent.run", severity="info"
        )
        await _seed_event(
            client, auth_headers, ws_id, event_type="tool.call", severity="error"
        )
        await _seed_event(
            client, auth_headers, ws_id, event_type="agent.run", severity="error"
        )
        rest = await _rest_events(
            client, auth_headers, ws_id, {"event_type": "agent.run"}
        )
        gql = await _gql_events(
            client, auth_headers, ws_id, eventType="agent.run"
        )
        assert gql["totalCount"] == len(rest) == 2
        assert [e["node"]["id"] for e in gql["edges"]] == [e["id"] for e in rest]
        rest = await _rest_events(
            client, auth_headers, ws_id, {"severity": "error"}
        )
        gql = await _gql_events(client, auth_headers, ws_id, severity="ERROR")
        assert gql["totalCount"] == len(rest) == 2
        assert [e["node"]["id"] for e in gql["edges"]] == [e["id"] for e in rest]

    async def test_telemetry_event_run_resolves_through_loader(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws_id = test_workspace["id"]
        agent = await _create_agent(client, auth_headers, ws_id, name="Evt")
        run = await _seed_run(db_session, agent)
        await telemetry_service.create_event(
            db_session,
            ws_id,
            TelemetryEventCreate(
                event_name="agent.run",
                event_type="agent.run",
                severity="info",
            ),
            execution_id=run["id"],
        )
        gql = await _gql_events(
            client, auth_headers, ws_id, executionId=run["id"]
        )
        assert gql["totalCount"] == 1
        assert gql["edges"][0]["node"]["run"]["id"] == run["id"]

    async def test_telemetry_stats_match_rest(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        await _seed_event(
            client, auth_headers, ws_id, event_type="agent.run",
            severity="info", duration_ms=10, cost_usd=0.002,
        )
        await _seed_event(
            client, auth_headers, ws_id, event_type="tool.call",
            severity="error", duration_ms=30, cost_usd=0.004,
        )
        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/events/stats",
            params={"days": 7},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        rest = resp.json()
        resp = await client.post(
            "/graphql",
            json={
                "query": TELEMETRY_STATS_QUERY,
                "variables": {"workspaceId": ws_id, "days": 7},
            },
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert "errors" not in body, body
        gql = body["data"]["telemetryStats"]
        assert gql["periodDays"] == rest["period_days"] == 7
        assert gql["totalEvents"] == rest["total_events"] == 2
        assert gql["errors"] == rest["errors"] == 1
        assert gql["totalCostUsd"] == rest["total_cost_usd"]
        assert gql["telemetryEventCostUsd"] == rest["telemetry_event_cost_usd"]
        assert gql["avgDurationMs"] == rest["avg_duration_ms"] == 20.0
        assert gql["eventsByType"] == rest["events_by_type"]
        assert gql["auditByAction"] == rest["audit_by_action"]
        assert gql["llmCalls"] == rest["llm_calls"]
        assert gql["totalTokens"] == rest["total_tokens"]
        assert gql["llmCostUsd"] == rest["llm_cost_usd"]
        assert gql["agentRuns"] == rest["agent_runs"]

    async def test_audit_logs_match_rest(
        self, client, auth_headers, test_workspace, test_user, db_session
    ):
        ws_id = test_workspace["id"]
        await telemetry_service.create_audit_log(
            db_session,
            ws_id,
            test_user["id"],
            AuditAction.CREATE,
            "agent",
            resource_id="agent-1",
            details={"name": "A"},
            ip_address="127.0.0.1",
        )
        await telemetry_service.create_audit_log(
            db_session,
            ws_id,
            test_user["id"],
            AuditAction.DELETE,
            "agent",
            resource_id="agent-2",
        )
        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/audit-logs", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        rest = resp.json()
        resp = await client.post(
            "/graphql",
            json={
                "query": AUDIT_LOGS_QUERY,
                "variables": {"workspaceId": ws_id},
            },
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert "errors" not in body, body
        gql = body["data"]["auditLogs"]
        assert gql["totalCount"] == len(rest) == 2
        assert [e["node"]["id"] for e in gql["edges"]] == [r["id"] for r in rest]
        by_id = {r["id"]: r for r in rest}
        for edge in gql["edges"]:
            node = edge["node"]
            row = by_id[node["id"]]
            assert node["workspaceId"] == row["workspace_id"]
            assert node["userId"] == row["user_id"]
            assert node["action"] == row["action"].upper()
            assert node["resourceType"] == row["resource_type"]
            assert node["resourceId"] == row["resource_id"]
            assert node["details"] == row["details"]
            assert node["ipAddress"] == row["ip_address"]
        resp = await client.post(
            "/graphql",
            json={
                "query": AUDIT_LOGS_QUERY,
                "variables": {"workspaceId": ws_id, "action": "CREATE"},
            },
            headers=auth_headers,
        )
        body = resp.json()
        assert "errors" not in body, body
        assert body["data"]["auditLogs"]["totalCount"] == 1
        assert (
            body["data"]["auditLogs"]["edges"][0]["node"]["resourceId"]
            == "agent-1"
        )


class TestRunsAuthIsolation:
    async def test_agent_runs_on_other_workspace_is_forbidden(
        self, client, auth_headers, second_user, test_workspace
    ):
        ws_id = test_workspace["id"]
        agent = await _create_agent(client, auth_headers, ws_id, name="Mine")
        other = await client.post(
            "/api/v1/workspaces/",
            json={"name": "Other Workspace"},
            headers=second_user["auth_headers"],
        )
        assert other.status_code == 201, other.text
        other_id = other.json()["id"]
        body = await _gql(
            client,
            f"""{{ agentRuns(workspaceId: "{other_id}", agentId: "{agent['id']}") {{
              totalCount
            }} }}""",
            auth_headers,
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "FORBIDDEN"
        body = await _gql(
            client,
            f"""{{ agentRun(workspaceId: "{other_id}", agentId: "{agent['id']}", runId: "00000000-0000-0000-0000-000000000000") {{ id }} }}""",
            auth_headers,
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "FORBIDDEN"
        body = await _gql(
            client,
            f"""{{ telemetryEvents(workspaceId: "{other_id}") {{ totalCount }} }}""",
            auth_headers,
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "FORBIDDEN"
        body = await _gql(
            client,
            f"""{{ auditLogs(workspaceId: "{other_id}") {{ totalCount }} }}""",
            auth_headers,
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "FORBIDDEN"
        body = await _gql(
            client,
            f"""{{ telemetryStats(workspaceId: "{other_id}") {{ totalEvents }} }}""",
            auth_headers,
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "FORBIDDEN"
