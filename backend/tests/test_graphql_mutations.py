"""GraphQL mutation tests (PR 7).

One test per mutation in the PR 7 scope, run through the real
``/graphql`` endpoint, plus the deleteAgent isolation test
deferred from PR 2, the admin-only role test, and the
createApiKey once-only secret test. Fixtures and the ``_gql``
helper follow ``test_graphql_auth.py``.

Local mode has one implicit user and no guests, so the
multi-user and guest cases are skipped there.
"""

import pytest
from httpx import AsyncClient

from tests.conftest import is_local_mode


async def _gql(client: AsyncClient, query: str, headers: dict | None = None):
    resp = await client.post("/graphql", json={"query": query}, headers=headers or {})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _mut(client: AsyncClient, mutation: str, headers: dict):
    """Run a mutation and return its data, failing loudly on errors."""
    body = await _gql(client, mutation, headers)
    assert "errors" not in body, body
    return body["data"]


def _code(body: dict) -> str:
    assert body.get("errors"), body
    return body["errors"][0]["extensions"]["code"]


async def _make_workspace(client: AsyncClient, headers: dict, name: str) -> dict:
    resp = await client.post("/api/v1/workspaces/", json={"name": name}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _add_member(
    client: AsyncClient, owner_headers: dict, ws_id: str, user_id: str
) -> dict:
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        json={"user_id": user_id, "role": "member"},
        headers=owner_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_agent_rest(
    client: AsyncClient, headers: dict, ws_id: str, name: str = "Mut Agent"
) -> dict:
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/agents/",
        json={"name": name, "model_name": "gpt-4o"},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


class TestWorkspaceMutations:
    async def test_create_workspace(self, client, auth_headers, test_user):
        data = await _mut(
            client,
            """mutation {
              createWorkspace(input: {name: "GQL Workspace"}) {
                id name slug ownerId memberCount role isDemo
              }
            }""",
            auth_headers,
        )
        ws = data["createWorkspace"]
        assert ws["name"] == "GQL Workspace"
        assert ws["slug"] == "gql-workspace"
        assert ws["ownerId"] == test_user["id"]
        assert ws["memberCount"] == 1
        assert ws["isDemo"] is False

        resp = await client.get(
            f"/api/v1/workspaces/{ws['id']}", headers=auth_headers
        )
        assert resp.status_code == 200
        assert resp.json()["name"] == "GQL Workspace"

    async def test_create_workspace_guest_is_unauthenticated(self, client):
        if is_local_mode():
            pytest.skip("no guest user in local mode")
        body = await _gql(
            client,
            """mutation {
              createWorkspace(input: {name: "Guest Workspace"}) { id }
            }""",
        )
        assert _code(body) == "UNAUTHENTICATED"

    async def test_update_workspace(self, client, auth_headers, test_workspace):
        ws_id = test_workspace["id"]
        data = await _mut(
            client,
            f"""mutation {{
              updateWorkspace(id: "{ws_id}", input: {{
                name: "Renamed", description: "new desc"
              }}) {{ id name description slug }}
            }}""",
            auth_headers,
        )
        ws = data["updateWorkspace"]
        assert ws["name"] == "Renamed"
        assert ws["description"] == "new desc"
        assert ws["slug"] == test_workspace["slug"]

    async def test_update_workspace_member_is_forbidden(
        self, client, auth_headers, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              updateWorkspace(id: "{test_workspace["id"]}", input: {{name: "Nope"}}) {{
                id name
              }}
            }}""",
            second_user["auth_headers"],
        )
        assert _code(body) == "FORBIDDEN"

    async def test_delete_workspace(self, client, auth_headers):
        ws = await _make_workspace(client, auth_headers, "Delete Me")
        data = await _mut(
            client,
            f"""mutation {{
              deleteWorkspace(id: "{ws['id']}") {{
                success workspace {{ id name }}
              }}
            }}""",
            auth_headers,
        )
        assert data["deleteWorkspace"]["success"] is True
        assert data["deleteWorkspace"]["workspace"]["id"] == ws["id"]
        body = await _gql(
            client, f'{{ workspace(id: "{ws["id"]}") {{ id }} }}', auth_headers
        )
        assert _code(body) == "NOT_FOUND"

    async def test_delete_workspace_member_is_forbidden(
        self, client, auth_headers, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              deleteWorkspace(id: "{test_workspace["id"]}") {{
                success workspace {{ id }}
              }}
            }}""",
            second_user["auth_headers"],
        )
        assert _code(body) == "FORBIDDEN"


class TestAgentMutations:
    async def test_create_agent(self, client, auth_headers, test_workspace):
        ws_id = test_workspace["id"]
        data = await _mut(
            client,
            f"""mutation {{
              createAgent(workspaceId: "{ws_id}", input: {{
                name: "GQL Agent", modelProvider: "openai",
                modelName: "gpt-4o-mini", temperature: 0.5
              }}) {{
                id workspaceId name modelProvider modelName
                temperature status version published
              }}
            }}""",
            auth_headers,
        )
        agent = data["createAgent"]
        assert agent["name"] == "GQL Agent"
        assert agent["workspaceId"] == ws_id
        assert agent["modelName"] == "gpt-4o-mini"
        assert agent["temperature"] == 0.5
        assert agent["status"] == "DRAFT"
        assert agent["published"] is False

    async def test_create_agent_bad_provider_is_bad_input(
        self, client, auth_headers, test_workspace
    ):
        body = await _gql(
            client,
            f"""mutation {{
              createAgent(workspaceId: "{test_workspace["id"]}", input: {{
                name: "Bad Provider", modelProvider: "no-such-provider"
              }}) {{ id }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_update_agent_leaves_untouched_fields_alone(
        self, client, auth_headers, test_workspace
    ):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              updateAgent(workspaceId: "{test_workspace["id"]}",
                id: "{agent['id']}",
                input: {{name: "Renamed Agent", temperature: 0.2}}) {{
                id name modelName temperature version
              }}
            }}""",
            auth_headers,
        )
        updated = data["updateAgent"]
        assert updated["name"] == "Renamed Agent"
        assert updated["temperature"] == 0.2
        assert updated["modelName"] == "gpt-4o"
        assert updated["version"] == 2

    async def test_delete_agent(self, client, auth_headers, test_workspace):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              deleteAgent(workspaceId: "{test_workspace["id"]}",
                id: "{agent['id']}") {{
                success agent {{ id name status }}
              }}
            }}""",
            auth_headers,
        )
        assert data["deleteAgent"]["success"] is True
        assert data["deleteAgent"]["agent"]["id"] == agent["id"]
        body = await _gql(
            client,
            f"""{{ agent(workspaceId: "{test_workspace["id"]}",
              id: "{agent['id']}") {{ id }} }}""",
            auth_headers,
        )
        assert _code(body) == "NOT_FOUND"

    async def test_delete_agent_other_workspace_is_forbidden(
        self, client, auth_headers, second_user, test_workspace
    ):
        """Deferred from PR 2: as A, deleteAgent in B's workspace 403s."""
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        wb = await _make_workspace(client, second_user["auth_headers"], "B Workspace")
        other = await _create_agent_rest(
            client, second_user["auth_headers"], wb["id"], "B Agent"
        )
        body = await _gql(
            client,
            f"""mutation {{
              deleteAgent(workspaceId: "{wb['id']}", id: "{other['id']}") {{
                success agent {{ id }}
              }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "FORBIDDEN"

    async def test_publish_and_unpublish_agent(
        self, client, auth_headers, test_workspace
    ):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              updateAgent(workspaceId: "{test_workspace["id"]}",
                id: "{agent['id']}", input: {{status: ACTIVE}}) {{
                id status
              }}
            }}""",
            auth_headers,
        )
        assert data["updateAgent"]["status"] == "ACTIVE"
        data = await _mut(
            client,
            f"""mutation {{
              publishAgent(workspaceId: "{test_workspace["id"]}",
                id: "{agent['id']}") {{ id published status }}
            }}""",
            auth_headers,
        )
        assert data["publishAgent"]["published"] is True
        data = await _mut(
            client,
            f"""mutation {{
              unpublishAgent(workspaceId: "{test_workspace["id"]}",
                id: "{agent['id']}") {{ id published }}
            }}""",
            auth_headers,
        )
        assert data["unpublishAgent"]["published"] is False

    async def test_publish_draft_agent_is_bad_input(
        self, client, auth_headers, test_workspace
    ):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              publishAgent(workspaceId: "{test_workspace["id"]}",
                id: "{agent['id']}") {{ id published }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_member_can_create_agent(
        self, client, auth_headers, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              createAgent(workspaceId: "{test_workspace["id"]}", input: {{
                name: "Member Agent"
              }}) {{ id name }}
            }}""",
            second_user["auth_headers"],
        )
        assert data["createAgent"]["name"] == "Member Agent"


class TestPromptMutations:
    async def _create_prompt(self, client, headers, ws_id, name="GQL Prompt"):
        data = await _mut(
            client,
            f"""mutation {{
              createPrompt(workspaceId: "{ws_id}", input: {{
                name: "{name}", initialContent: "hello v1"
              }}) {{ id name slug currentVersion }}
            }}""",
            headers,
        )
        return data["createPrompt"]

    async def test_create_prompt(self, client, auth_headers, test_workspace):
        prompt = await self._create_prompt(
            client, auth_headers, test_workspace["id"]
        )
        assert prompt["name"] == "GQL Prompt"
        assert prompt["slug"] == "gql_prompt"
        assert prompt["currentVersion"] == 1

    async def test_create_prompt_slug_taken_is_bad_input(
        self, client, auth_headers, test_workspace
    ):
        await self._create_prompt(client, auth_headers, test_workspace["id"])
        body = await _gql(
            client,
            f"""mutation {{
              createPrompt(workspaceId: "{test_workspace["id"]}", input: {{
                name: "GQL Prompt", initialContent: "again"
              }}) {{ id }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_update_prompt(self, client, auth_headers, test_workspace):
        prompt = await self._create_prompt(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              updatePrompt(workspaceId: "{test_workspace["id"]}",
                id: "{prompt['id']}",
                input: {{description: "updated desc"}}) {{
                id name description currentVersion
              }}
            }}""",
            auth_headers,
        )
        assert data["updatePrompt"]["description"] == "updated desc"
        assert data["updatePrompt"]["currentVersion"] == 1

    async def test_delete_prompt(self, client, auth_headers, test_workspace):
        prompt = await self._create_prompt(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              deletePrompt(workspaceId: "{test_workspace["id"]}",
                id: "{prompt['id']}") {{
                success prompt {{ id name }}
              }}
            }}""",
            auth_headers,
        )
        assert data["deletePrompt"]["success"] is True
        body = await _gql(
            client,
            f"""{{ prompt(workspaceId: "{test_workspace["id"]}",
              id: "{prompt['id']}") {{ id }} }}""",
            auth_headers,
        )
        assert _code(body) == "NOT_FOUND"

    async def test_create_prompt_version(self, client, auth_headers, test_workspace):
        prompt = await self._create_prompt(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              createPromptVersion(workspaceId: "{test_workspace["id"]}",
                promptId: "{prompt['id']}",
                input: {{content: "hello v2", commitMessage: "v2"}}) {{
                id promptId version content commitMessage
              }}
            }}""",
            auth_headers,
        )
        version = data["createPromptVersion"]
        assert version["version"] == 2
        assert version["content"] == "hello v2"
        assert version["commitMessage"] == "v2"

    async def test_rollback_prompt_version(
        self, client, auth_headers, test_workspace
    ):
        prompt = await self._create_prompt(
            client, auth_headers, test_workspace["id"]
        )
        await _mut(
            client,
            f"""mutation {{
              createPromptVersion(workspaceId: "{test_workspace["id"]}",
                promptId: "{prompt['id']}",
                input: {{content: "hello v2"}}) {{ version }}
            }}""",
            auth_headers,
        )
        data = await _mut(
            client,
            f"""mutation {{
              rollbackPromptVersion(workspaceId: "{test_workspace["id"]}",
                promptId: "{prompt['id']}", version: 1) {{
                version content commitMessage
              }}
            }}""",
            auth_headers,
        )
        rolled = data["rollbackPromptVersion"]
        assert rolled["version"] == 3
        assert rolled["content"] == "hello v1"
        assert rolled["commitMessage"] == "Rollback to version 1"

    async def test_rollback_missing_version_is_not_found(
        self, client, auth_headers, test_workspace
    ):
        prompt = await self._create_prompt(
            client, auth_headers, test_workspace["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              rollbackPromptVersion(workspaceId: "{test_workspace["id"]}",
                promptId: "{prompt['id']}", version: 99) {{ version }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "NOT_FOUND"


class TestToolMutations:
    async def _create_tool(self, client, headers, ws_id, name="GQL Tool"):
        data = await _mut(
            client,
            f"""mutation {{
              createTool(workspaceId: "{ws_id}", input: {{
                name: "{name}", toolType: BUILTIN, source: "builtin",
                slug: "calculator",
                schemaDefinition: {{
                  type: "object",
                  properties: {{expression: {{type: "string"}}}},
                  required: ["expression"]
                }}
              }}) {{ id name slug toolType source isActive version }}
            }}""",
            headers,
        )
        return data["createTool"]

    async def test_create_tool(self, client, auth_headers, test_workspace):
        tool = await self._create_tool(
            client, auth_headers, test_workspace["id"]
        )
        assert tool["name"] == "GQL Tool"
        assert tool["slug"] == "calculator"
        assert tool["toolType"] == "builtin"
        assert tool["isActive"] is True

    async def test_create_tool_member_is_forbidden(
        self, client, auth_headers, second_user, test_workspace
    ):
        """Admin-only mutation: a member gets FORBIDDEN."""
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              createTool(workspaceId: "{test_workspace["id"]}", input: {{
                name: "Member Tool"
              }}) {{ id }}
            }}""",
            second_user["auth_headers"],
        )
        assert _code(body) == "FORBIDDEN"

    async def test_update_tool(self, client, auth_headers, test_workspace):
        tool = await self._create_tool(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              updateTool(workspaceId: "{test_workspace["id"]}",
                id: "{tool['id']}",
                input: {{description: "does maths"}}) {{
                id name description version
              }}
            }}""",
            auth_headers,
        )
        assert data["updateTool"]["description"] == "does maths"

    async def test_delete_tool(self, client, auth_headers, test_workspace):
        tool = await self._create_tool(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              deleteTool(workspaceId: "{test_workspace["id"]}",
                id: "{tool['id']}") {{
                success tool {{ id name }}
              }}
            }}""",
            auth_headers,
        )
        assert data["deleteTool"]["success"] is True
        assert data["deleteTool"]["tool"]["id"] == tool["id"]

    async def test_execute_tool(self, client, auth_headers, test_workspace):
        tool = await self._create_tool(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              executeTool(workspaceId: "{test_workspace["id"]}",
                id: "{tool['id']}",
                args: {{expression: "2+3"}}) {{
                toolId ok result durationMs attempts costUsd executionId
              }}
            }}""",
            auth_headers,
        )
        result = data["executeTool"]
        assert result["toolId"] == tool["id"]
        assert result["ok"] is True
        assert result["result"]["data"]["result"] == 5
        assert result["attempts"] == 1
        assert result["costUsd"] == 0.0
        assert result["executionId"]

    async def test_execute_tool_bad_args_is_bad_input(
        self, client, auth_headers, test_workspace
    ):
        tool = await self._create_tool(
            client, auth_headers, test_workspace["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              executeTool(workspaceId: "{test_workspace["id"]}",
                id: "{tool['id']}", args: {{}}) {{ ok }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_execute_tool_missing_tool_is_not_found(
        self, client, auth_headers, test_workspace
    ):
        body = await _gql(
            client,
            f"""mutation {{
              executeTool(workspaceId: "{test_workspace["id"]}",
                id: "00000000-0000-0000-0000-000000000000",
                args: {{}}) {{ ok }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "NOT_FOUND"


class TestSecretMutations:
    async def _create_secret(self, client, headers, ws_id, name="GQL Secret"):
        data = await _mut(
            client,
            f"""mutation {{
              createSecret(workspaceId: "{ws_id}", input: {{
                name: "{name}", value: "s3cr3t-value"
              }}) {{ id name slug provider isActive }}
            }}""",
            headers,
        )
        return data["createSecret"]

    async def test_create_secret(self, client, auth_headers, test_workspace):
        secret = await self._create_secret(
            client, auth_headers, test_workspace["id"]
        )
        assert secret["name"] == "GQL Secret"
        assert secret["slug"] == "gql_secret"
        assert secret["provider"] == "builtin"
        assert secret["isActive"] is True

    async def test_create_secret_never_returns_value(
        self, client, auth_headers, test_workspace
    ):
        body = await _gql(
            client,
            f"""mutation {{
              createSecret(workspaceId: "{test_workspace["id"]}", input: {{
                name: "Hidden Value", value: "do-not-leak-me"
              }}) {{ id name slug }}
            }}""",
            auth_headers,
        )
        assert "errors" not in body, body
        assert "do-not-leak-me" not in str(body)

    async def test_create_secret_member_is_forbidden(
        self, client, auth_headers, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              createSecret(workspaceId: "{test_workspace["id"]}", input: {{
                name: "Member Secret", value: "x"
              }}) {{ id }}
            }}""",
            second_user["auth_headers"],
        )
        assert _code(body) == "FORBIDDEN"

    async def test_update_secret(self, client, auth_headers, test_workspace):
        secret = await self._create_secret(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              updateSecret(workspaceId: "{test_workspace["id"]}",
                id: "{secret['id']}",
                input: {{name: "Renamed Secret", value: "new-value"}}) {{
                id name
              }}
            }}""",
            auth_headers,
        )
        assert data["updateSecret"]["name"] == "Renamed Secret"

    async def test_delete_secret(self, client, auth_headers, test_workspace):
        secret = await self._create_secret(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              deleteSecret(workspaceId: "{test_workspace["id"]}",
                id: "{secret['id']}") {{
                success secret {{ id name }}
              }}
            }}""",
            auth_headers,
        )
        assert data["deleteSecret"]["success"] is True
        assert data["deleteSecret"]["secret"]["id"] == secret["id"]


class TestApiKeyMutations:
    async def test_create_api_key_returns_secret_once(
        self, client, auth_headers
    ):
        data = await _mut(
            client,
            """mutation {
              createApiKey(input: {name: "GQL Key", scopes: ["read"]}) {
                success fullKey
                apiKey { id name keyPrefix isActive scopes }
              }
            }""",
            auth_headers,
        )
        payload = data["createApiKey"]
        assert payload["success"] is True
        assert payload["fullKey"].startswith("agos_")
        assert payload["apiKey"]["keyPrefix"] == payload["fullKey"][:13]
        assert payload["apiKey"]["scopes"] == ["read"]
        assert payload["apiKey"]["isActive"] is True

        # The full key is never readable again: the list query only
        # returns metadata, and the secret itself is nowhere in it.
        body = await _gql(
            client,
            """{ apiKeys(first: 10) {
              edges { node { id name keyPrefix scopes } }
            } }""",
            auth_headers,
        )
        assert "errors" not in body, body
        assert payload["fullKey"] not in str(body)
        assert "fullKey" not in str(body)
        keys = [e["node"] for e in body["data"]["apiKeys"]["edges"]]
        assert any(k["id"] == payload["apiKey"]["id"] for k in keys)

    async def test_create_api_key_guest_is_unauthenticated(self, client):
        if is_local_mode():
            pytest.skip("no guest user in local mode")
        body = await _gql(
            client,
            """mutation {
              createApiKey(input: {name: "Guest Key"}) { fullKey }
            }""",
        )
        assert _code(body) == "UNAUTHENTICATED"

    async def test_delete_api_key(self, client, auth_headers):
        created = await _mut(
            client,
            """mutation {
              createApiKey(input: {name: "Delete Me Key"}) {
                apiKey { id }
              }
            }""",
            auth_headers,
        )
        key_id = created["createApiKey"]["apiKey"]["id"]
        data = await _mut(
            client,
            f"""mutation {{
              deleteApiKey(id: "{key_id}") {{
                success apiKey {{ id isActive }}
              }}
            }}""",
            auth_headers,
        )
        assert data["deleteApiKey"]["success"] is True
        assert data["deleteApiKey"]["apiKey"]["isActive"] is False

    async def test_delete_api_key_other_user_is_not_found(
        self, client, auth_headers, second_user
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        created = await _mut(
            client,
            """mutation {
              createApiKey(input: {name: "Not Yours Key"}) {
                apiKey { id }
              }
            }""",
            auth_headers,
        )
        key_id = created["createApiKey"]["apiKey"]["id"]
        body = await _gql(
            client,
            f"""mutation {{
              deleteApiKey(id: "{key_id}") {{ success }}
            }}""",
            second_user["auth_headers"],
        )
        assert _code(body) == "NOT_FOUND"
