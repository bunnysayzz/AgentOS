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
