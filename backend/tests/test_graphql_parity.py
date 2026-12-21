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
    workspaceCount modelCount callCount failedCallCount totalTokens totalCostUsd keyCount
    configuredProviders firstWs isGuest isDemo demoAvailable
    demoWorkspace { id name }
    workspaces { id name role createdAt }
    workspace {
      agentCount workflowCount promptCount toolCount teamCount secretCount
      artifactCount telemetryEvents telemetryErrors callCount failedCallCount totalTokens
      totalCostUsd runCount
      recentRuns { runId agentId agentName status model totalTokens costUsd failedCalls createdAt }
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
    assert gql["failedCallCount"] == rest["failed_call_count"]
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
    assert ws["failedCallCount"] == rest_ws["failed_call_count"]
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
        assert gql_r["failedCalls"] == rest_r["failed_calls"]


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
        assert gql["workspaceCount"] == 2
        assert gql["workspace"]["agentCount"] == 2

    async def test_dashboard_stats_no_workspace_arg_matches_rest(
        self, client, auth_headers, test_workspace
    ):
        rest = await _rest_dashboard_stats(client, auth_headers, None)
        gql = await _gql_dashboard_stats(client, auth_headers, None)
        _assert_dashboard_matches(rest, gql)
        # No arg means Personal, the signed-in default, on both surfaces.
        assert gql["firstWs"] == rest["first_ws"]
        assert gql["firstWs"] != test_workspace["id"]

    async def test_dashboard_stats_stale_workspace_falls_back_like_rest(
        self, client, auth_headers, test_workspace
    ):
        # A persisted selection pointing at a deleted workspace heals to
        # the default on both surfaces, never a FORBIDDEN.
        phantom = "00000000-0000-0000-0000-000000000000"
        rest = await _rest_dashboard_stats(client, auth_headers, phantom)
        gql = await _gql_dashboard_stats(client, auth_headers, phantom)
        _assert_dashboard_matches(rest, gql)
        assert gql["firstWs"] == rest["first_ws"]
        assert gql["firstWs"] != test_workspace["id"]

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
from app.core.enums import AuditAction
from app.schemas.telemetry import TelemetryEventCreate
from app.services import mcp_service, run_store, telemetry_service


async def _seed_run(db, agent_row, session_id="sess-1", **overrides):
    """A finished run with two steps, seeded straight into the store.

    No LLM call: the row is built with ``run_store`` exactly as the
    runtime builds it, then finished so tokens, cost and duration
    are set the same way REST sees them. The model step's spend is
    backed by one ledger row joined by trace id: since T8 the run
    totals are read from the ledger, so a step with no row behind it
    would leave the run at zero.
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
    from app.core.enums import LLMProvider

    mcp_service._record_call(
        db, run.get("workspace_id"), run.get("agent_id"),
        run.get("execution_id"), LLMProvider.OPENAI,
        "gpt-4o", None, [{"role": "user", "content": "hello"}],
        0.7, None, "hi", "stop", 10, 5, 0.001, 0,
        False, None, False, trace_id=str(run["id"]),
    )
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


# ─── PR 6: remaining reads ──────────────────────────────


async def _gql_q(client, query, variables, headers):
    resp = await client.post(
        "/graphql", json={"query": query, "variables": variables}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body, body
    return body["data"]


async def _make_superuser(db_session, test_user):
    from app.services import auth_service

    user = db_session.get_first(auth_service.USERS, "email", test_user["email"])
    assert user is not None
    user["is_superuser"] = True
    db_session.set(auth_service.USERS, user["id"], user)


PROMPTS_QUERY = """
query Prompts($workspaceId: ID!, $first: Int, $after: String) {
  prompts(workspaceId: $workspaceId, first: $first, after: $after) {
    totalCount
    edges { cursor node { id workspaceId name description promptType isPublic currentVersion createdAt } }
    pageInfo { hasNextPage endCursor }
  }
}
"""


async def _create_prompt(client, headers, ws_id, name, content="Hello {{name}}"):
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/prompts",
        json={"name": name, "initial_content": content},
        headers=headers,
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()


class TestPromptsParity:
    async def test_prompts_list_matches_rest_rows_order_and_total(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        created = [
            await _create_prompt(client, auth_headers, ws_id, f"Parity {i}")
            for i in range(3)
        ]
        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/prompts", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        rest = resp.json()
        gql = await _gql_q(
            client, PROMPTS_QUERY, {"workspaceId": ws_id}, auth_headers
        )
        gql = gql["prompts"]
        assert gql["totalCount"] == len(rest) == 3
        assert [e["node"]["id"] for e in gql["edges"]] == [p["id"] for p in rest]
        assert {e["node"]["name"] for e in gql["edges"]} == {
            c["name"] for c in created
        }
        by_id = {p["id"]: p for p in rest}
        for edge in gql["edges"]:
            node = edge["node"]
            row = by_id[node["id"]]
            assert node["workspaceId"] == row["workspace_id"]
            assert node["name"] == row["name"]
            assert node["promptType"] == row["prompt_type"]
            assert node["isPublic"] == row["is_public"]
            assert node["currentVersion"] == row["current_version"]

    async def test_prompt_single_and_versions_and_render(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        created = await _create_prompt(client, auth_headers, ws_id, "Greet")
        pid = created["id"]
        data = await _gql_q(
            client,
            """query P($workspaceId: ID!, $id: ID!) {
              prompt(workspaceId: $workspaceId, id: $id) {
                id name currentVersion
                versions(first: 10) { totalCount edges { node { version content } } }
              }
            }""",
            {"workspaceId": ws_id, "id": pid},
            auth_headers,
        )
        node = data["prompt"]
        assert node["id"] == pid
        assert node["currentVersion"] == 1
        assert node["versions"]["totalCount"] == 1
        assert node["versions"]["edges"][0]["node"]["version"] == 1
        assert "Hello" in node["versions"]["edges"][0]["node"]["content"]

        rendered = await _gql_q(
            client,
            """query R($promptId: ID!, $variables: JSON) {
              renderPrompt(promptId: $promptId, variables: $variables) {
                content promptId version
              }
            }""",
            {"promptId": pid, "variables": {"name": "World"}},
            auth_headers,
        )
        assert rendered["renderPrompt"]["content"] == "Hello World"
        assert rendered["renderPrompt"]["promptId"] == pid

    async def test_prompts_pagination_walk(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        for i in range(5):
            await _create_prompt(client, auth_headers, ws_id, f"Walk {i}")
        seen: list[str] = []
        after = None
        total = None
        while True:
            page = await _gql_q(
                client,
                PROMPTS_QUERY,
                {"workspaceId": ws_id, "first": 2, "after": after},
                auth_headers,
            )
            page = page["prompts"]
            total = page["totalCount"]
            seen.extend(e["node"]["id"] for e in page["edges"])
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]
        assert total == 5
        assert len(seen) == 5
        assert len(set(seen)) == 5


TOOLS_QUERY = """
query Tools($workspaceId: ID!, $first: Int, $after: String) {
  tools(workspaceId: $workspaceId, first: $first, after: $after) {
    totalCount
    edges { node { id workspaceId name toolType isPublic isActive version } }
  }
}
"""


async def _create_tool(client, headers, ws_id, name, public=False):
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/tools",
        json={"name": name, "is_public": public},
        headers=headers,
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()


class TestToolsParity:
    async def test_tools_list_matches_rest(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        created = [
            await _create_tool(client, auth_headers, ws_id, f"Tool {i}")
            for i in range(3)
        ]
        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/tools", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        rest = resp.json()
        gql = await _gql_q(client, TOOLS_QUERY, {"workspaceId": ws_id}, auth_headers)
        gql = gql["tools"]
        assert gql["totalCount"] == len(rest) == 3
        assert [e["node"]["id"] for e in gql["edges"]] == [t["id"] for t in rest]
        by_id = {t["id"]: t for t in rest}
        for edge in gql["edges"]:
            node = edge["node"]
            row = by_id[node["id"]]
            assert node["name"] == row["name"]
            assert node["toolType"] == row["tool_type"]
            assert node["isPublic"] == row["is_public"]
            assert node["isActive"] == row["is_active"]
            assert node["version"] == row["version"]
        assert {c["name"] for c in created} == {
            e["node"]["name"] for e in gql["edges"]
        }

    async def test_tool_single_and_public_tools(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        created = await _create_tool(
            client, auth_headers, ws_id, "Shared Tool", public=True
        )
        data = await _gql_q(
            client,
            """query T($workspaceId: ID!, $id: ID!) {
              tool(workspaceId: $workspaceId, id: $id) { id name isPublic }
              publicTools(first: 50) { edges { node { id name } } }
            }""",
            {"workspaceId": ws_id, "id": created["id"]},
            auth_headers,
        )
        assert data["tool"]["id"] == created["id"]
        assert data["tool"]["isPublic"] is True
        ids = [e["node"]["id"] for e in data["publicTools"]["edges"]]
        assert created["id"] in ids


async def _create_workflow(client, headers, ws_id, name):
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/workflows",
        json={"name": name},
        headers=headers,
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()


class TestWorkflowsParity:
    async def test_workflows_list_matches_rest(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        created = [
            await _create_workflow(client, auth_headers, ws_id, f"Flow {i}")
            for i in range(3)
        ]
        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/workflows", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        rest = resp.json()
        data = await _gql_q(
            client,
            """query W($workspaceId: ID!) {
              workflows(workspaceId: $workspaceId) {
                totalCount
                edges { node { id workspaceId name status version } }
              }
            }""",
            {"workspaceId": ws_id},
            auth_headers,
        )
        gql = data["workflows"]
        assert gql["totalCount"] == len(rest) == 3
        assert [e["node"]["id"] for e in gql["edges"]] == [
            w["id"] for w in rest
        ]
        by_id = {w["id"]: w for w in rest}
        for edge in gql["edges"]:
            node = edge["node"]
            row = by_id[node["id"]]
            assert node["name"] == row["name"]
            assert node["status"] == row["status"].upper()
            assert node["version"] == row["version"]
        assert {c["name"] for c in created} == {
            e["node"]["name"] for e in gql["edges"]
        }

    async def test_workflow_single_and_executions_empty(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        created = await _create_workflow(client, auth_headers, ws_id, "Solo Flow")
        data = await _gql_q(
            client,
            """query W($workspaceId: ID!, $id: ID!) {
              workflow(workspaceId: $workspaceId, id: $id) {
                id name
                executions(first: 10) { totalCount }
              }
              workflowExecutions(workspaceId: $workspaceId, workflowId: $id) {
                totalCount
              }
            }""",
            {"workspaceId": ws_id, "id": created["id"]},
            auth_headers,
        )
        assert data["workflow"]["id"] == created["id"]
        assert data["workflow"]["executions"]["totalCount"] == 0
        assert data["workflowExecutions"]["totalCount"] == 0


class TestOrchestratorsTeamsParity:
    async def test_orchestrator_and_team_members_resolve_agents(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        supervisor = await _create_agent(
            client, auth_headers, ws_id, name="Boss Agent"
        )
        agent = await _create_agent(client, auth_headers, ws_id, name="Worker")
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/orchestrators",
            json={
                "name": "Boss",
                "supervisor_agent_id": supervisor["id"],
                "members": [{"agent_id": agent["id"], "role": "worker"}],
            },
            headers=auth_headers,
        )
        assert resp.status_code in (200, 201), resp.text
        orch = resp.json()
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/teams",
            json={
                "name": "Crew",
                "supervisor_agent_id": supervisor["id"],
                "members": [{"agent_id": agent["id"], "role": "member"}],
            },
            headers=auth_headers,
        )
        assert resp.status_code in (200, 201), resp.text
        team = resp.json()
        data = await _gql_q(
            client,
            """query OT($workspaceId: ID!, $orchId: ID!, $teamId: ID!) {
              orchestrator(workspaceId: $workspaceId, id: $orchId) {
                id name strategy supervisorAgentId maxHandoffs
                members { agentId role order agent { id name } }
              }
              team(workspaceId: $workspaceId, id: $teamId) {
                id name supervisorAgentId
                members { agentId role order agent { id name } }
              }
              orchestrators(workspaceId: $workspaceId) { totalCount }
              teams(workspaceId: $workspaceId) { totalCount }
            }""",
            {"workspaceId": ws_id, "orchId": orch["id"], "teamId": team["id"]},
            auth_headers,
        )
        node = data["orchestrator"]
        assert node["id"] == orch["id"]
        assert node["supervisorAgentId"] == supervisor["id"]
        assert len(node["members"]) == 1
        assert node["members"][0]["agentId"] == agent["id"]
        assert node["members"][0]["order"] == 0
        assert node["members"][0]["agent"]["name"] == "Worker"
        assert data["team"]["members"][0]["agent"]["id"] == agent["id"]
        assert data["orchestrators"]["totalCount"] == 1
        assert data["teams"]["totalCount"] == 1


class TestMemoryParity:
    async def test_memory_entries_search_session_and_single(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        for i, content in enumerate(["alpha note", "beta note"]):
            resp = await client.post(
                f"/api/v1/workspaces/{ws_id}/memory",
                json={
                    "role": "user",
                    "content": content,
                    "session_id": "sess-1",
                },
                headers=auth_headers,
            )
            assert resp.status_code == 201, resp.text
        data = await _gql_q(
            client,
            """query M($workspaceId: ID!) {
              memoryEntries(workspaceId: $workspaceId) {
                totalCount edges { node { id content role sessionId memoryType } }
              }
              searchMemory(workspaceId: $workspaceId, query: "alpha") {
                totalCount edges { node { content } }
              }
              memorySessions(workspaceId: $workspaceId) {
                totalCount edges { node { sessionId entryCount preview } }
              }
            }""",
            {"workspaceId": ws_id},
            auth_headers,
        )
        assert data["memoryEntries"]["totalCount"] == 2
        assert {e["node"]["content"] for e in data["memoryEntries"]["edges"]} == {
            "alpha note",
            "beta note",
        }
        assert data["searchMemory"]["totalCount"] == 1
        assert data["searchMemory"]["edges"][0]["node"]["content"] == "alpha note"
        assert data["memorySessions"]["totalCount"] == 1
        session = data["memorySessions"]["edges"][0]["node"]
        assert session["sessionId"] == "sess-1"
        assert session["entryCount"] == 2

        entry_id = data["memoryEntries"]["edges"][0]["node"]["id"]
        single = await _gql_q(
            client,
            """query E($workspaceId: ID!, $entryId: ID!) {
              memoryEntry(workspaceId: $workspaceId, entryId: $entryId) {
                id content
              }
              memorySession(workspaceId: $workspaceId, sessionId: "sess-1") {
                sessionId entryCount
                entries(first: 10) { totalCount }
              }
            }""",
            {"workspaceId": ws_id, "entryId": entry_id},
            auth_headers,
        )
        assert single["memoryEntry"]["id"] == entry_id
        assert single["memorySession"]["entryCount"] == 2
        assert single["memorySession"]["entries"]["totalCount"] == 2


class TestArtifactsParity:
    async def test_artifacts_metadata_only(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/artifacts",
            json={"name": "doc.txt", "content_type": "text/plain"},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        created = resp.json()
        data = await _gql_q(
            client,
            """query A($workspaceId: ID!, $id: ID!) {
              artifacts(workspaceId: $workspaceId) {
                totalCount edges { node { id name contentType sizeBytes hasStoredBytes } }
              }
              artifact(workspaceId: $workspaceId, id: $id) { id name contentType }
            }""",
            {"workspaceId": ws_id, "id": created["id"]},
            auth_headers,
        )
        assert data["artifacts"]["totalCount"] == 1
        node = data["artifacts"]["edges"][0]["node"]
        assert node["id"] == created["id"]
        assert node["name"] == "doc.txt"
        assert node["contentType"] == "text/plain"
        assert node["hasStoredBytes"] is False
        assert data["artifact"]["id"] == created["id"]


class TestGalleryProvidersParity:
    async def test_gallery_agents_after_demo_seed(self, client):
        # Guests only: a signed-in caller never sees the demo
        # workspace on any page, gallery included, so the demo agents
        # only show up on the guest query, exactly as on REST.
        resp = await client.get("/api/v1/demo/workspace")
        assert resp.status_code == 200, resp.text
        data = await _gql_q(
            client,
            """query { galleryAgents(first: 10) {
              totalCount edges { node { id name } }
            } }""",
            {},
            {},
        )
        assert data["galleryAgents"]["totalCount"] >= 2
        first = data["galleryAgents"]["edges"][0]["node"]
        single = await _gql_q(
            client,
            """query G($id: ID!) { galleryAgent(id: $id) { id name } }""",
            {"id": first["id"]},
            {},
        )
        assert single["galleryAgent"]["id"] == first["id"]

    async def test_detect_provider_and_providers(
        self, client, auth_headers, openai_provider
    ):
        data = await _gql_q(
            client,
            """query {
              detectProvider(keyPrefix: "sk-ant-api03-test") {
                detected provider label defaultModel
              }
              providers(first: 10) { edges { node { provider displayName keyHint } } }
              provider(name: "openai") { provider displayName }
              mcpModels(provider: "openai", first: 5) {
                totalCount edges { node { id provider } }
              }
            }""",
            {},
            auth_headers,
        )
        assert data["detectProvider"]["detected"] is True
        assert data["detectProvider"]["provider"] == "anthropic"
        assert any(
            e["node"]["provider"] == "openai"
            for e in data["providers"]["edges"]
        )
        assert data["provider"]["provider"] == "openai"
        assert data["mcpModels"]["totalCount"] >= 1

    async def test_mcp_marketplace_and_gateway_tools_public(
        self, client, auth_headers
    ):
        data = await _gql_q(
            client,
            """query {
              mcpMarketplace(first: 5) { totalCount edges { node { id name } } }
              mcpGatewayTools(first: 5) { totalCount }
            }""",
            {},
            auth_headers,
        )
        assert data["mcpMarketplace"]["totalCount"] >= 0
        assert data["mcpGatewayTools"]["totalCount"] >= 0


class TestBudgetsEvalsAbParity:
    async def test_budget_costs_eval_and_ab(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/evaluations/suites",
            json={"name": "Quality Suite"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        suite = resp.json()
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/ab-tests",
            json={
                "name": "Prompt v2 test",
                "variants": [
                    {"name": "Control", "content": "You are helpful."},
                    {"name": "Variant B", "content": "You are concise."},
                ],
            },
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        ab = resp.json()
        data = await _gql_q(
            client,
            """query B($workspaceId: ID!, $suiteId: ID!, $abId: ID!) {
              budget(workspaceId: $workspaceId) {
                budget { monthlyLimitUsd dailyLimitUsd hardLimit }
                monthly { totalCostUsd }
              }
              costSummary(workspaceId: $workspaceId) { totalCostUsd }
              costBreakdown(workspaceId: $workspaceId) {
                totalCostUsd byAgent { agentId costUsd } byUser { userId costUsd }
              }
              evaluationSuites(workspaceId: $workspaceId) {
                totalCount edges { node { id name } }
              }
              evaluationSuite(workspaceId: $workspaceId, id: $suiteId) { id name }
              evaluationRuns(workspaceId: $workspaceId, suiteId: $suiteId) { totalCount }
              abTests(workspaceId: $workspaceId) {
                totalCount edges { node { id name status } }
              }
              abTest(workspaceId: $workspaceId, id: $abId) { id name }
              abTestResults(workspaceId: $workspaceId, testId: $abId) {
                testId variants { variant { id name } totalRuns }
              }
              abTestVariants(workspaceId: $workspaceId, testId: $abId) {
                totalCount edges { node { name isControl } }
              }
            }""",
            {"workspaceId": ws_id, "suiteId": suite["id"], "abId": ab["id"]},
            auth_headers,
        )
        assert data["budget"]["budget"]["monthlyLimitUsd"] == 10.0
        assert data["budget"]["monthly"]["totalCostUsd"] == 0.0
        assert data["costSummary"]["totalCostUsd"] == 0.0
        assert data["costBreakdown"]["totalCostUsd"] == 0.0
        assert data["evaluationSuites"]["totalCount"] == 1
        assert data["evaluationSuite"]["id"] == suite["id"]
        assert data["evaluationRuns"]["totalCount"] == 0
        assert data["abTests"]["totalCount"] == 1
        assert data["abTest"]["id"] == ab["id"]
        assert data["abTestResults"]["testId"] == ab["id"]
        assert len(data["abTestResults"]["variants"]) == 2
        assert all(
            v["totalRuns"] == 0 for v in data["abTestResults"]["variants"]
        )
        assert data["abTestVariants"]["totalCount"] == 2


class TestSecretsTeamSchedulesWebhooksParity:
    async def test_secrets_invites_member_schedules_webhooks(
        self, client, auth_headers, test_user, test_workspace
    ):
        ws_id = test_workspace["id"]
        agent = await _create_agent(client, auth_headers, ws_id, name="Sched Agent")
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/secrets",
            json={"name": "api_token", "value": "s3cr3t-value"},
            headers=auth_headers,
        )
        assert resp.status_code in (200, 201), resp.text
        secret = resp.json()
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/team/invites",
            json={"email": "invited@example.com", "role": "member"},
            headers=auth_headers,
        )
        assert resp.status_code in (200, 201), resp.text
        invite = resp.json()
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/schedules",
            json={
                "target_type": "agent",
                "target_id": agent["id"],
                "input": "run now",
                "schedule_type": "once",
                "run_at": "2030-01-01T00:00:00Z",
            },
            headers=auth_headers,
        )
        assert resp.status_code in (200, 201), resp.text
        schedule = resp.json()
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/webhook-subscriptions",
            json={
                "url": "https://example.com/hook",
                "events": ["run.completed"],
            },
            headers=auth_headers,
        )
        assert resp.status_code in (200, 201), resp.text
        sub = resp.json()
        data = await _gql_q(
            client,
            """query S($workspaceId: ID!, $secretId: ID!, $userId: ID!, $schedId: ID!, $subId: ID!) {
              secrets(workspaceId: $workspaceId) {
                totalCount edges { node { id name provider } }
              }
              secret(workspaceId: $workspaceId, id: $secretId) { id name }
              invites(workspaceId: $workspaceId) {
                totalCount edges { node { id email role status } }
              }
              memberRole(workspaceId: $workspaceId, userId: $userId) {
                userId role
                permissions { manageMembers manageWorkspace }
              }
              teamActivity(workspaceId: $workspaceId) { totalCount }
              teamActivityStats(workspaceId: $workspaceId) { totalEvents }
              runSchedules(workspaceId: $workspaceId) {
                totalCount edges { node { id targetType enabled } }
              }
              runSchedule(workspaceId: $workspaceId, id: $schedId) { id targetType }
              webhookSubscriptions(workspaceId: $workspaceId) {
                totalCount edges { node { id url events } }
              }
              webhookSubscription(workspaceId: $workspaceId, id: $subId) { id url }
              webhookDeliveries(workspaceId: $workspaceId, subscriptionId: $subId) {
                totalCount
              }
              webhookLogs(workspaceId: $workspaceId) { totalCount }
            }""",
            {
                "workspaceId": ws_id,
                "secretId": secret["id"],
                "userId": test_user["id"],
                "schedId": schedule["id"],
                "subId": sub["id"],
            },
            auth_headers,
        )
        assert data["secrets"]["totalCount"] == 1
        assert data["secrets"]["edges"][0]["node"]["name"] == "api_token"
        assert "s3cr3t-value" not in str(data)
        assert data["secret"]["id"] == secret["id"]
        assert data["invites"]["totalCount"] == 1
        assert data["invites"]["edges"][0]["node"]["email"] == "invited@example.com"
        assert data["memberRole"]["role"] == "owner"
        assert data["memberRole"]["permissions"]["manageMembers"] is True
        assert data["runSchedules"]["totalCount"] == 1
        assert data["runSchedule"]["targetType"] == "agent"
        assert data["webhookSubscriptions"]["totalCount"] == 1
        assert data["webhookSubscription"]["url"] == "https://example.com/hook"
        assert data["webhookDeliveries"]["totalCount"] == 0
        assert data["webhookLogs"]["totalCount"] == 0

    async def test_api_keys_and_my_invites(
        self, client, auth_headers, second_user, test_workspace
    ):
        ws_id = test_workspace["id"]
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/team/invites",
            json={"email": second_user["email"], "role": "member"},
            headers=auth_headers,
        )
        assert resp.status_code in (200, 201), resp.text
        data = await _gql_q(
            client,
            """query {
              apiKeys(first: 10) { totalCount }
              myInvites(first: 10) {
                totalCount edges { node { email status } }
              }
            }""",
            {},
            second_user["auth_headers"],
        )
        assert data["apiKeys"]["totalCount"] == 0
        assert data["myInvites"]["totalCount"] == 1
        assert data["myInvites"]["edges"][0]["node"]["email"] == second_user["email"]


class TestMcpReadsParity:
    async def test_mcp_costs_scoped_and_guest_blocked(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        data = await _gql_q(
            client,
            """query C($workspaceId: ID!) {
              mcpCosts(workspaceId: $workspaceId) {
                summary { totalCostUsd totalCalls }
                byProvider { provider costUsd }
              }
              mcpCalls(workspaceId: $workspaceId) { totalCount }
              workspaceProviderOverrides(workspaceId: $workspaceId) { totalCount }
            }""",
            {"workspaceId": ws_id},
            auth_headers,
        )
        assert data["mcpCosts"]["summary"]["totalCostUsd"] == 0.0
        assert data["mcpCosts"]["summary"]["totalCalls"] == 0
        assert data["mcpCalls"]["totalCount"] == 0
        assert data["workspaceProviderOverrides"]["totalCount"] == 0

        body = await _gql(
            client,
            '{ mcpCosts { summary { totalCostUsd } } }',
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "UNAUTHENTICATED"

        body = await _gql(
            client,
            '{ instanceMcpServers(first: 5) { totalCount } }',
            auth_headers,
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "FORBIDDEN"


class TestAdminReadsParity:
    async def test_admin_reads_as_superuser(
        self, client, auth_headers, db_session, test_user, test_workspace
    ):
        await _make_superuser(db_session, test_user)
        data = await _gql_q(
            client,
            """query {
              users(first: 10) { totalCount edges { node { id email isSuperuser } } }
              adminSettings { settings }
              storageSettings { provider }
              setupStatus { setupCompleted mode }
              ssoConfig { enabled }
              twoFactorStatus { enabled }
            }""",
            {},
            auth_headers,
        )
        assert data["users"]["totalCount"] >= 1
        assert any(
            e["node"]["email"] == test_user["email"]
            and e["node"]["isSuperuser"] is True
            for e in data["users"]["edges"]
        )
        assert isinstance(data["adminSettings"]["settings"], dict)
        assert data["storageSettings"]["provider"]
        assert data["setupStatus"]["setupCompleted"] is True
        assert data["ssoConfig"]["enabled"] is False
        assert data["twoFactorStatus"]["enabled"] is False

    async def test_user_lookup_and_single_user(
        self, client, auth_headers, db_session, test_user
    ):
        await _make_superuser(db_session, test_user)
        data = await _gql_q(
            client,
            """query U($email: String!, $id: ID!) {
              userLookup(email: $email) { id email }
              user(id: $id) { id email }
            }""",
            {"email": test_user["email"], "id": test_user["id"]},
            auth_headers,
        )
        assert data["userLookup"]["email"] == test_user["email"]
        assert data["user"]["id"] == test_user["id"]


class TestPR6AuthIsolation:
    async def test_other_workspace_reads_forbidden(
        self, client, auth_headers, second_user
    ):
        resp = await client.post(
            "/api/v1/workspaces/",
            json={"name": "Other Workspace"},
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 201, resp.text
        other_ws = resp.json()
        for field in ("prompts", "secrets", "orchestrators", "budgets"):
            body = await _gql(
                client,
                f'{{ {field}(workspaceId: "{other_ws["id"]}") {{ totalCount }} }}'
                if field != "budgets"
                else f'{{ budget(workspaceId: "{other_ws["id"]}") {{ blocked }} }}',
                auth_headers,
            )
            assert body.get("errors"), (field, body)
            assert body["errors"][0]["extensions"]["code"] == "FORBIDDEN", (
                field,
                body,
            )


# ─── Canvas C6: single-node re-run parity ─────────────────


class TestWorkflowRerunParity:
    TRANSFORM_DAG = {
        "nodes": [
            {
                "id": "n1",
                "type": "transform",
                "config": {"fields": [{"key": "greeting", "value": "hello"}]},
            },
            {
                "id": "n2",
                "type": "transform",
                "config": {
                    "fields": [
                        {"key": "echo", "value": "{{input.name}} says {{n1.greeting}}"}
                    ]
                },
            },
        ],
        "edges": [{"source": "n1", "target": "n2"}],
    }

    async def _active_transform_workflow(self, client, headers, ws_id):
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/workflows",
            json={"name": "Parity Rerun Flow", "dag_definition": self.TRANSFORM_DAG},
            headers=headers,
        )
        assert resp.status_code in (200, 201), resp.text
        wf = resp.json()
        resp = await client.patch(
            f"/api/v1/workspaces/{ws_id}/workflows/{wf['id']}",
            json={"status": "active"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        return resp.json()

    async def _completed_execution(
        self, client, headers, db_session, ws_id, workflow_id
    ):
        """Execute, start without auto-run, drive the engine directly."""
        from app.services import execution_engine as ee
        from app.services import workflow_service

        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/workflows/{workflow_id}/execute",
            json={"input_data": {"name": "first"}},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        execution = resp.json()
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/workflows/{workflow_id}"
            f"/executions/{execution['id']}/start?auto_run=false",
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        await ee.run_workflow_execution(db_session, execution["id"])
        done = await workflow_service.get_execution(
            db_session, execution["id"]
        )
        assert done["status"] == "completed", done.get("error_message")
        return done

    async def _poll_execution_status(
        self, client, headers, ws_id, workflow_id, execution_id
    ):
        import asyncio

        for _ in range(100):
            body = await _gql(
                client,
                f"""{{ workflowExecution(workspaceId: "{ws_id}",
                  workflowId: "{workflow_id}",
                  executionId: "{execution_id}") {{
                  status
                }} }}""",
                headers,
            )
            status = body["data"]["workflowExecution"]["status"]
            if status in ("COMPLETED", "FAILED"):
                return status
            await asyncio.sleep(0.05)
        raise AssertionError("execution did not finish")

    async def test_rest_rerun_and_gql_run_single_node_same_shape(
        self, client, auth_headers, db_session, test_workspace
    ):
        ws_id = test_workspace["id"]
        wf = await self._active_transform_workflow(
            client, auth_headers, ws_id
        )
        original = await self._completed_execution(
            client, auth_headers, db_session, ws_id, wf["id"]
        )
        assert original["output_data"]["results"]["n2"]["echo"] == (
            "first says hello"
        )

        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/workflows/{wf['id']}"
            f"/executions/{original['id']}/nodes/n2/rerun",
            json={"input_override": {"name": "second"}},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        rest_rerun = resp.json()
        assert rest_rerun["is_test"] is True
        assert rest_rerun["rerun_of"] == original["id"]
        assert rest_rerun["from_node"] == "n2"
        assert await self._poll_execution_status(
            client, auth_headers, ws_id, wf["id"], rest_rerun["id"]
        ) == "COMPLETED"

        data = await _gql_q(
            client,
            """mutation RSN($workspaceId: ID!, $workflowId: ID!,
              $executionId: ID!, $nodeId: String!, $inputOverride: JSON) {
              runSingleNode(workspaceId: $workspaceId,
                workflowId: $workflowId,
                executionId: $executionId, nodeId: $nodeId,
                inputOverride: $inputOverride) {
                id status isTest rerunOf fromNode
              }
            }""",
            {
                "workspaceId": ws_id,
                "workflowId": wf["id"],
                "executionId": original["id"],
                "nodeId": "n2",
                "inputOverride": {"name": "third"},
            },
            auth_headers,
        )
        gql_rerun = data["runSingleNode"]
        assert gql_rerun["status"] == "RUNNING"
        assert gql_rerun["isTest"] is True
        assert gql_rerun["rerunOf"] == original["id"]
        assert gql_rerun["fromNode"] == "n2"
        assert await self._poll_execution_status(
            client, auth_headers, ws_id, wf["id"], gql_rerun["id"]
        ) == "COMPLETED"

        # Same shape: the REST row and the GraphQL node agree field
        # for field, and both re-runs produced the overridden output.
        for rerun, name in (
            (rest_rerun, "second"),
            (gql_rerun, "third"),
        ):
            body = await _gql(
                client,
                f"""{{ workflowExecution(workspaceId: "{ws_id}",
                  workflowId: "{wf['id']}",
                  executionId: "{rerun['id']}") {{
                  id status isTest rerunOf fromNode outputData
                }} }}""",
                auth_headers,
            )
            row = body["data"]["workflowExecution"]
            assert row["id"] == rerun["id"]
            assert row["status"] == "COMPLETED"
            assert row["isTest"] is True
            assert row["rerunOf"] == original["id"]
            assert row["fromNode"] == "n2"
            assert row["outputData"]["results"]["n2"]["echo"] == (
                f"{name} says hello"
            )

    async def test_gql_nodes_match_rest_graph_rows(
        self, client, auth_headers, db_session, test_workspace
    ):
        ws_id = test_workspace["id"]
        wf = await self._active_transform_workflow(
            client, auth_headers, ws_id
        )
        original = await self._completed_execution(
            client, auth_headers, db_session, ws_id, wf["id"]
        )

        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/executions/{original['id']}/graph",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        rest_nodes = resp.json()["nodes"]
        assert len(rest_nodes) == 2

        body = await _gql(
            client,
            f"""{{ workflowExecution(workspaceId: "{ws_id}",
              workflowId: "{wf['id']}",
              executionId: "{original['id']}") {{
              totalTokens totalCostUsd
              nodes {{
                id nodeId nodeType nodeName status
                inputData outputData errorMessage
                startedAt completedAt durationMs
                modelProvider modelName
                promptTokens completionTokens costUsd
              }}
            }} }}""",
            auth_headers,
        )
        gql_execution = body["data"]["workflowExecution"]
        gql_nodes = gql_execution["nodes"]
        assert len(gql_nodes) == len(rest_nodes)
        rest_by_id = {n["node_id"]: n for n in rest_nodes}
        assert set(rest_by_id) == {"n1", "n2"}
        for gql_node in gql_nodes:
            rest_node = rest_by_id[gql_node["nodeId"]]
            assert gql_node["id"] == rest_node["id"]
            assert gql_node["nodeType"] == rest_node["node_type"]
            assert gql_node["nodeName"] == rest_node["node_name"]
            assert gql_node["status"] == rest_node["status"]
            assert gql_node["inputData"] == rest_node["input_data"]
            assert gql_node["outputData"] == rest_node["output_data"]
            assert gql_node["errorMessage"] == rest_node["error_message"]
            assert gql_node["durationMs"] == rest_node["duration_ms"]
            assert gql_node["modelProvider"] == rest_node["model_provider"]
            assert gql_node["modelName"] == rest_node["model_name"]
            assert gql_node["promptTokens"] == rest_node["prompt_tokens"]
            assert (
                gql_node["completionTokens"] == rest_node["completion_tokens"]
            )
            assert gql_node["costUsd"] == rest_node["cost_usd"]
        # Totals agree with the graph sums, on both surfaces.
        assert gql_execution["totalTokens"] == sum(
            (n["prompt_tokens"] or 0) + (n["completion_tokens"] or 0)
            for n in rest_nodes
        )
        assert gql_execution["totalCostUsd"] == round(
            sum(n["cost_usd"] or 0.0 for n in rest_nodes), 6
        )
