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
