"""GraphQL mutation tests (PR 7, PR 8).

One test per mutation in the PR 7 and PR 8 scopes, run through
the real ``/graphql`` endpoint, plus the deleteAgent isolation
test deferred from PR 2, the admin-only role test, and the
createApiKey once-only secret test. Fixtures and the ``_gql``
helper follow ``test_graphql_auth.py``.

Local mode has one implicit user and no guests, so the
multi-user and guest cases are skipped there.
"""

import pytest
from httpx import AsyncClient

from tests.conftest import is_local_mode


async def _make_superuser(db_session, test_user):
    from app.services import auth_service

    user = db_session.get_first(auth_service.USERS, "email", test_user["email"])
    assert user is not None
    user["is_superuser"] = True
    db_session.set(auth_service.USERS, user["id"], user)


async def _set_allow_user_provider_keys(db_session, value: bool):
    from app.core import deployment as deployment_module

    doc = db_session.get(
        deployment_module.DEPLOYMENT_SETTINGS,
        deployment_module.DEPLOYMENT_DOC_ID,
    )
    assert doc is not None
    doc["allow_user_provider_keys"] = value
    db_session.set(
        deployment_module.DEPLOYMENT_SETTINGS,
        deployment_module.DEPLOYMENT_DOC_ID,
        doc,
    )


async def _activate_agent(client, headers, ws_id, agent_id):
    data = await _mut(
        client,
        f"""mutation {{
          updateAgent(workspaceId: "{ws_id}", id: "{agent_id}",
            input: {{status: ACTIVE}}) {{ id status }}
        }}""",
        headers,
    )
    assert data["updateAgent"]["status"] == "ACTIVE"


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
    client: AsyncClient, owner_headers: dict, ws_id: str, user_id: str, role: str = "member"
) -> dict:
    body = {"user_id": user_id, "role": role}
    if role == "admin":
        body["reauth_token"] = await _admin_grant_token(client, owner_headers)
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        json=body,
        headers=owner_headers,
    )

async def _admin_grant_token(client, headers):
    """Mint an admin_grant reauth token for the signed-in owner via
    the real reauth endpoint with a fresh Firebase sign-in."""
    import time

    from app.core import firebase as firebase_core
    from tests.conftest import fake_firebase_uid

    me = (await client.get("/api/v1/auth/me", headers=headers)).json()
    original = firebase_core.verify_firebase_token
    firebase_core.verify_firebase_token = lambda token: {
        "uid": fake_firebase_uid(me["email"]), "email": me["email"],
        "email_verified": True, "auth_time": time.time() - 10,
    }
    try:
        resp = await client.post(
            "/api/v1/users/me/reauth/verify",
            json={"purpose": "admin_grant", "method": "firebase",
                  "firebase_id_token": "fresh"},
            headers=headers,
        )
    finally:
        firebase_core.verify_firebase_token = original
    assert resp.status_code == 200, resp.text
    return resp.json()["reauth_token"]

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
                success affectedWorkflows agent {{ id name status }}
              }}
            }}""",
            auth_headers,
        )
        assert data["deleteAgent"]["success"] is True
        assert data["deleteAgent"]["affectedWorkflows"] == []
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


class TestPromptEditAuth:
    """Prompt roles: member creates/edits, admin deletes, viewer neither.

    Sync round 2 aligned backend with the UI and the role model:
    members create and edit prompts and versions, delete stays
    admin-only, global prompts stay superuser-only. REST and GraphQL
    carry the same gates.
    """

    async def _update_body(self, client, headers, ws_id, prompt_id):
        return await _gql(
            client,
            f"""mutation {{
              updatePrompt(workspaceId: "{ws_id}",
                id: "{prompt_id}",
                input: {{description: "hacked"}}) {{
                id description
              }}
            }}""",
            headers,
        )

    async def _make_global_prompt(self, client, headers, name="Global GQL"):
        resp = await client.post(
            "/api/v1/prompts",
            json={"name": name, "initial_content": "v1"},
            headers=headers,
        )
        assert resp.status_code == 201, resp.text
        return resp.json()

    async def test_member_update_prompt_is_allowed(
        self, client, auth_headers, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        prompt = await TestPromptMutations()._create_prompt(
            client, auth_headers, test_workspace["id"]
        )
        body = await self._update_body(
            client,
            second_user["auth_headers"],
            test_workspace["id"],
            prompt["id"],
        )
        assert body["data"]["updatePrompt"]["description"] == "hacked"

    async def test_viewer_update_prompt_is_forbidden(
        self, client, auth_headers, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"], "viewer"
        )
        prompt = await TestPromptMutations()._create_prompt(
            client, auth_headers, test_workspace["id"]
        )
        body = await self._update_body(
            client,
            second_user["auth_headers"],
            test_workspace["id"],
            prompt["id"],
        )
        assert _code(body) == "FORBIDDEN"

    async def test_member_create_prompt_is_allowed(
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
              createPrompt(workspaceId: "{test_workspace["id"]}", input: {{
                name: "Member Prompt", initialContent: "hi"
              }}) {{ id }}
            }}""",
            second_user["auth_headers"],
        )
        assert body["data"]["createPrompt"]["id"]

    async def test_member_delete_forbidden_version_rollback_allowed(
        self, client, auth_headers, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        prompt = await TestPromptMutations()._create_prompt(
            client, auth_headers, test_workspace["id"]
        )
        ws_id = test_workspace["id"]
        pid = prompt["id"]
        member = second_user["auth_headers"]
        delete = await _gql(
            client,
            f"""mutation {{
              deletePrompt(workspaceId: "{ws_id}", id: "{pid}") {{
                success
              }}
            }}""",
            member,
        )
        assert _code(delete) == "FORBIDDEN"
        version = await _gql(
            client,
            f"""mutation {{
              createPromptVersion(workspaceId: "{ws_id}",
                promptId: "{pid}",
                input: {{content: "v2"}}) {{ version }}
            }}""",
            member,
        )
        assert version["data"]["createPromptVersion"]["version"] == 2
        rollback = await _gql(
            client,
            f"""mutation {{
              rollbackPromptVersion(workspaceId: "{ws_id}",
                promptId: "{pid}", version: 1) {{ version }}
            }}""",
            member,
        )
        assert rollback["data"]["rollbackPromptVersion"]["version"] == 3

    async def test_admin_update_prompt_is_allowed(
        self, client, auth_headers, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"], "admin"
        )
        prompt = await TestPromptMutations()._create_prompt(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              updatePrompt(workspaceId: "{test_workspace["id"]}",
                id: "{prompt['id']}",
                input: {{description: "admin edit"}}) {{
                id description
              }}
            }}""",
            second_user["auth_headers"],
        )
        assert data["updatePrompt"]["description"] == "admin edit"

    async def test_superuser_update_global_prompt_is_allowed(
        self, client, auth_headers, test_user, test_workspace, db_session
    ):
        await _make_superuser(db_session, test_user)
        prompt = await self._make_global_prompt(client, auth_headers)
        data = await _mut(
            client,
            f"""mutation {{
              updatePrompt(workspaceId: "{test_workspace["id"]}",
                id: "{prompt['id']}",
                input: {{description: "superuser edit"}}) {{
                id description
              }}
            }}""",
            auth_headers,
        )
        assert data["updatePrompt"]["description"] == "superuser edit"

    async def test_member_update_global_prompt_is_forbidden(
        self, client, auth_headers, test_user, second_user, test_workspace, db_session
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        await _make_superuser(db_session, test_user)
        prompt = await self._make_global_prompt(client, auth_headers)
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        body = await self._update_body(
            client,
            second_user["auth_headers"],
            test_workspace["id"],
            prompt["id"],
        )
        assert _code(body) == "FORBIDDEN"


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


class TestOrchestratorMutations:
    async def _create_orchestrator(
        self, client, headers, ws_id, agent_id, name="GQL Orchestrator"
    ):
        member = await _create_agent_rest(
            client, headers, ws_id, "GQL Orchestrator Member"
        )
        data = await _mut(
            client,
            f"""mutation {{
              createOrchestrator(workspaceId: "{ws_id}", input: {{
                name: "{name}", supervisorAgentId: "{agent_id}",
                members: [{{agentId: "{member['id']}", role: "worker"}}]
              }}) {{
                id workspaceId name strategy maxHandoffs
                supervisorAgentId
                members {{ agentId role }}
              }}
            }}""",
            headers,
        )
        return data["createOrchestrator"]

    async def test_create_orchestrator(
        self, client, auth_headers, test_workspace
    ):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        orch = await self._create_orchestrator(
            client, auth_headers, test_workspace["id"], agent["id"]
        )
        assert orch["name"] == "GQL Orchestrator"
        assert orch["workspaceId"] == test_workspace["id"]
        assert orch["strategy"] == "supervisor"
        assert orch["supervisorAgentId"] == agent["id"]
        assert orch["members"][0]["agentId"] != agent["id"]
        assert orch["members"][0]["role"] == "worker"

    async def test_create_orchestrator_empty_members_is_bad_input(
        self, client, auth_headers, test_workspace
    ):
        body = await _gql(
            client,
            f"""mutation {{
              createOrchestrator(workspaceId: "{test_workspace["id"]}", input: {{
                name: "No Members", members: []
              }}) {{ id }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_update_orchestrator(
        self, client, auth_headers, test_workspace
    ):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        orch = await self._create_orchestrator(
            client, auth_headers, test_workspace["id"], agent["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              updateOrchestrator(workspaceId: "{test_workspace["id"]}",
                id: "{orch['id']}",
                input: {{name: "Renamed Orchestrator", maxHandoffs: 3}}) {{
                id name maxHandoffs strategy
              }}
            }}""",
            auth_headers,
        )
        assert data["updateOrchestrator"]["name"] == "Renamed Orchestrator"
        assert data["updateOrchestrator"]["maxHandoffs"] == 3
        assert data["updateOrchestrator"]["strategy"] == "supervisor"

    async def test_delete_orchestrator(
        self, client, auth_headers, test_workspace
    ):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        orch = await self._create_orchestrator(
            client, auth_headers, test_workspace["id"], agent["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              deleteOrchestrator(workspaceId: "{test_workspace["id"]}",
                id: "{orch['id']}") {{
                success orchestrator {{ id name }}
              }}
            }}""",
            auth_headers,
        )
        assert data["deleteOrchestrator"]["success"] is True
        assert data["deleteOrchestrator"]["orchestrator"]["id"] == orch["id"]
        body = await _gql(
            client,
            f"""{{ orchestrator(workspaceId: "{test_workspace["id"]}",
              id: "{orch['id']}") {{ id }} }}""",
            auth_headers,
        )
        assert _code(body) == "NOT_FOUND"

    async def test_member_can_create_orchestrator(
        self, client, auth_headers, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        member = await _create_agent_rest(
            client, auth_headers, test_workspace["id"], "Member Orch Member"
        )
        data = await _mut(
            client,
            f"""mutation {{
              createOrchestrator(workspaceId: "{test_workspace["id"]}", input: {{
                name: "Member Orchestrator",
                supervisorAgentId: "{agent['id']}",
                members: [{{agentId: "{member['id']}", role: "worker"}}]
              }}) {{ id name }}
            }}""",
            second_user["auth_headers"],
        )
        assert data["createOrchestrator"]["name"] == "Member Orchestrator"


class TestTeamMutations:
    async def _create_team(
        self, client, headers, ws_id, agent_id, name="GQL Team"
    ):
        member = await _create_agent_rest(
            client, headers, ws_id, "GQL Team Member"
        )
        data = await _mut(
            client,
            f"""mutation {{
              createTeam(workspaceId: "{ws_id}", input: {{
                name: "{name}", supervisorAgentId: "{agent_id}",
                members: [{{agentId: "{member['id']}", role: "worker"}}]
              }}) {{
                id workspaceId name routingMode supervisorAgentId
                members {{ agentId role }}
              }}
            }}""",
            headers,
        )
        return data["createTeam"]

    async def test_create_team(self, client, auth_headers, test_workspace):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        team = await self._create_team(
            client, auth_headers, test_workspace["id"], agent["id"]
        )
        assert team["name"] == "GQL Team"
        assert team["routingMode"] == "supervisor"
        assert team["supervisorAgentId"] == agent["id"]
        assert team["members"][0]["agentId"] != agent["id"]

    async def test_update_team(self, client, auth_headers, test_workspace):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        team = await self._create_team(
            client, auth_headers, test_workspace["id"], agent["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              updateTeam(workspaceId: "{test_workspace["id"]}",
                id: "{team['id']}",
                input: {{name: "Renamed Team", maxHandoffs: 2}}) {{
                id name routingMode maxHandoffs
              }}
            }}""",
            auth_headers,
        )
        assert data["updateTeam"]["name"] == "Renamed Team"
        assert data["updateTeam"]["routingMode"] == "supervisor"
        assert data["updateTeam"]["maxHandoffs"] == 2

    async def test_delete_team(self, client, auth_headers, test_workspace):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        team = await self._create_team(
            client, auth_headers, test_workspace["id"], agent["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              deleteTeam(workspaceId: "{test_workspace["id"]}",
                id: "{team['id']}") {{
                success team {{ id name }}
              }}
            }}""",
            auth_headers,
        )
        assert data["deleteTeam"]["success"] is True
        assert data["deleteTeam"]["team"]["id"] == team["id"]
        body = await _gql(
            client,
            f"""{{ team(workspaceId: "{test_workspace["id"]}",
              id: "{team['id']}") {{ id }} }}""",
            auth_headers,
        )
        assert _code(body) == "NOT_FOUND"


class TestRunScheduleMutations:
    async def _create_schedule(
        self, client, headers, ws_id, agent_id, name_input="hello"
    ):
        data = await _mut(
            client,
            f"""mutation {{
              createRunSchedule(workspaceId: "{ws_id}", input: {{
                targetType: "agent", targetId: "{agent_id}",
                input: "{name_input}", scheduleType: "once",
                runAt: "2099-01-01T00:00:00Z"
              }}) {{
                id workspaceId targetType targetId scheduleType
                runAt enabled runCount
              }}
            }}""",
            headers,
        )
        return data["createRunSchedule"]

    async def test_create_run_schedule(
        self, client, auth_headers, test_workspace
    ):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        schedule = await self._create_schedule(
            client, auth_headers, test_workspace["id"], agent["id"]
        )
        assert schedule["targetType"] == "agent"
        assert schedule["targetId"] == agent["id"]
        assert schedule["scheduleType"] == "once"
        assert schedule["enabled"] is True
        assert schedule["runCount"] == 0

    async def test_create_run_schedule_bad_target_is_bad_input(
        self, client, auth_headers, test_workspace
    ):
        body = await _gql(
            client,
            f"""mutation {{
              createRunSchedule(workspaceId: "{test_workspace["id"]}", input: {{
                targetType: "nope", targetId: "x",
                input: "hi", scheduleType: "once",
                runAt: "2099-01-01T00:00:00Z"
              }}) {{ id }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_update_run_schedule(
        self, client, auth_headers, test_workspace
    ):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        schedule = await self._create_schedule(
            client, auth_headers, test_workspace["id"], agent["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              updateRunSchedule(workspaceId: "{test_workspace["id"]}",
                id: "{schedule['id']}",
                input: {{input: "updated", enabled: false}}) {{
                id input enabled
              }}
            }}""",
            auth_headers,
        )
        assert data["updateRunSchedule"]["input"] == "updated"
        assert data["updateRunSchedule"]["enabled"] is False

    async def test_run_schedule_now(
        self, client, auth_headers, test_workspace
    ):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        schedule = await self._create_schedule(
            client, auth_headers, test_workspace["id"], agent["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              runScheduleNow(workspaceId: "{test_workspace["id"]}",
                id: "{schedule['id']}") {{
                success status run {{ id agentId status }}
              }}
            }}""",
            auth_headers,
        )
        payload = data["runScheduleNow"]
        assert payload["success"] is True
        assert payload["status"] == "pending"
        assert payload["run"]["agentId"] == agent["id"]
        assert payload["run"]["status"] == "PENDING"

    async def test_run_schedule_now_disabled_is_bad_input(
        self, client, auth_headers, test_workspace
    ):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        schedule = await self._create_schedule(
            client, auth_headers, test_workspace["id"], agent["id"]
        )
        await _mut(
            client,
            f"""mutation {{
              updateRunSchedule(workspaceId: "{test_workspace["id"]}",
                id: "{schedule['id']}", input: {{enabled: false}}) {{ id }}
            }}""",
            auth_headers,
        )
        body = await _gql(
            client,
            f"""mutation {{
              runScheduleNow(workspaceId: "{test_workspace["id"]}",
                id: "{schedule['id']}") {{ success }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_delete_run_schedule(
        self, client, auth_headers, test_workspace
    ):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        schedule = await self._create_schedule(
            client, auth_headers, test_workspace["id"], agent["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              deleteRunSchedule(workspaceId: "{test_workspace["id"]}",
                id: "{schedule['id']}") {{
                success schedule {{ id }}
              }}
            }}""",
            auth_headers,
        )
        assert data["deleteRunSchedule"]["success"] is True
        assert data["deleteRunSchedule"]["schedule"]["id"] == schedule["id"]
        body = await _gql(
            client,
            f"""{{ runSchedule(workspaceId: "{test_workspace["id"]}",
              id: "{schedule['id']}") {{ id }} }}""",
            auth_headers,
        )
        assert _code(body) == "NOT_FOUND"


class TestInviteMutations:
    async def _create_invite(
        self, client, headers, ws_id, email, role="member"
    ):
        data = await _mut(
            client,
            f"""mutation {{
              createInvite(workspaceId: "{ws_id}", input: {{
                email: "{email}", role: "{role}"
              }}) {{
                success inviteToken
                invite {{ id workspaceId email role status }}
              }}
            }}""",
            headers,
        )
        return data["createInvite"]

    async def test_create_invite(
        self, client, auth_headers, test_workspace
    ):
        payload = await self._create_invite(
            client, auth_headers, test_workspace["id"], "invited@example.com"
        )
        assert payload["success"] is True
        assert payload["invite"]["email"] == "invited@example.com"
        assert payload["invite"]["role"] == "member"
        assert payload["invite"]["status"] == "pending"
        assert payload["inviteToken"]

    async def test_create_invite_member_is_forbidden(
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
              createInvite(workspaceId: "{test_workspace["id"]}", input: {{
                email: "nope@example.com"
              }}) {{ success }}
            }}""",
            second_user["auth_headers"],
        )
        assert _code(body) == "FORBIDDEN"

    async def test_accept_invite_as_own_user(
        self, client, auth_headers, second_user, test_workspace
    ):
        """The invitee accepts with their own account, not the inviter's."""
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        payload = await self._create_invite(
            client,
            auth_headers,
            test_workspace["id"],
            second_user["email"],
        )
        invite_id = payload["invite"]["id"]
        data = await _mut(
            client,
            f"""mutation {{
              acceptInvite(workspaceId: "{test_workspace["id"]}",
                inviteId: "{invite_id}") {{
                userId role permissions {{ manageMembers }}
              }}
            }}""",
            second_user["auth_headers"],
        )
        role = data["acceptInvite"]
        assert role["userId"] == second_user["id"]
        assert role["role"] == "member"
        assert role["permissions"]["manageMembers"] is False

    async def test_decline_invite_as_own_user(
        self, client, auth_headers, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        payload = await self._create_invite(
            client,
            auth_headers,
            test_workspace["id"],
            second_user["email"],
        )
        invite_id = payload["invite"]["id"]
        data = await _mut(
            client,
            f"""mutation {{
              declineInvite(inviteId: "{invite_id}") {{
                id email status
              }}
            }}""",
            second_user["auth_headers"],
        )
        assert data["declineInvite"]["id"] == invite_id
        assert data["declineInvite"]["status"] == "declined"

    async def test_cancel_invite(
        self, client, auth_headers, test_workspace
    ):
        payload = await self._create_invite(
            client, auth_headers, test_workspace["id"], "cancel@example.com"
        )
        invite_id = payload["invite"]["id"]
        data = await _mut(
            client,
            f"""mutation {{
              cancelInvite(workspaceId: "{test_workspace["id"]}",
                inviteId: "{invite_id}") {{
                success invite {{ id status }}
              }}
            }}""",
            auth_headers,
        )
        assert data["cancelInvite"]["success"] is True
        assert data["cancelInvite"]["invite"]["status"] == "cancelled"

    async def test_update_member_role(
        self, client, auth_headers, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        token = await _admin_grant_token(client, auth_headers)
        data = await _mut(
            client,
            f"""mutation {{
              updateMemberRole(workspaceId: "{test_workspace["id"]}",
                userId: "{second_user['id']}", role: "admin",
                reauthToken: "{token}") {{
                userId role permissions {{ manageMembers }}
              }}
            }}""",
            auth_headers,
        )
        assert data["updateMemberRole"]["userId"] == second_user["id"]
        assert data["updateMemberRole"]["role"] == "admin"
        assert data["updateMemberRole"]["permissions"]["manageMembers"] is True

    async def test_update_member_role_member_is_forbidden(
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
              updateMemberRole(workspaceId: "{test_workspace["id"]}",
                userId: "{second_user['id']}", role: "admin") {{
                userId role
              }}
            }}""",
            second_user["auth_headers"],
        )
        assert _code(body) == "FORBIDDEN"


class TestProviderMutations:
    async def test_put_provider_config(
        self, client, auth_headers, test_workspace
    ):
        data = await _mut(
            client,
            """mutation {
              putProviderConfig(provider: "openai", input: {
                apiKey: "sk-test-gql-key-1234567890",
                defaultModel: "gpt-4o-mini"
              }) {
                provider defaultModel keyHint isConfigured baseUrl
              }
            }""",
            auth_headers,
        )
        config = data["putProviderConfig"]
        assert config["provider"] == "openai"
        assert config["defaultModel"] == "gpt-4o-mini"
        assert config["isConfigured"] is True
        assert config["keyHint"] == "sk***90"
        assert "sk-test-gql-key" not in str(data)

    async def test_put_provider_config_member_forbidden_when_keys_off(
        self, client, auth_headers, second_user, test_workspace, db_session
    ):
        """The instance write gate: with user keys off, only superusers pass."""
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        await _set_allow_user_provider_keys(db_session, False)
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        body = await _gql(
            client,
            """mutation {
              putProviderConfig(provider: "openai", input: {
                apiKey: "sk-member-key"
              }) { provider }
            }""",
            second_user["auth_headers"],
        )
        assert _code(body) == "FORBIDDEN"

    async def test_put_provider_config_bad_provider_is_bad_input(
        self, client, auth_headers
    ):
        body = await _gql(
            client,
            """mutation {
              putProviderConfig(provider: "no-such-provider", input: {
                apiKey: "sk-x"
              }) { provider }
            }""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_delete_provider_config(
        self, client, auth_headers, test_workspace
    ):
        await _mut(
            client,
            """mutation {
              putProviderConfig(provider: "openai", input: {
                apiKey: "sk-test-delete-me-1234567890"
              }) { provider }
            }""",
            auth_headers,
        )
        data = await _mut(
            client,
            """mutation {
              deleteProviderConfig(provider: "openai") {
                success provider
              }
            }""",
            auth_headers,
        )
        assert data["deleteProviderConfig"]["success"] is True
        assert data["deleteProviderConfig"]["provider"] == "openai"
        body = await _gql(
            client,
            """mutation {
              deleteProviderConfig(provider: "openai") { success }
            }""",
            auth_headers,
        )
        assert _code(body) == "NOT_FOUND"

    async def test_fetch_provider_models_no_config_is_bad_input(
        self, client, auth_headers
    ):
        body = await _gql(
            client,
            """mutation {
              fetchProviderModels(provider: "openai") {
                provider models
              }
            }""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_fetch_provider_models_bad_url_is_bad_input(
        self, client, auth_headers
    ):
        body = await _gql(
            client,
            """mutation {
              fetchProviderModels(provider: "custom", input: {
                apiKey: "x", baseUrl: "http://127.0.0.1:1"
              }) { provider models }
            }""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_test_provider_no_config(self, client, auth_headers):
        data = await _mut(
            client,
            """mutation {
              testProvider(provider: "openai") {
                provider success message
              }
            }""",
            auth_headers,
        )
        result = data["testProvider"]
        assert result["provider"] == "openai"
        assert result["success"] is False
        assert "not configured" in result["message"].lower()

    async def test_put_workspace_provider_override(
        self, client, auth_headers, test_workspace
    ):
        data = await _mut(
            client,
            f"""mutation {{
              putWorkspaceProviderOverride(
                workspaceId: "{test_workspace["id"]}",
                provider: "openai",
                input: {{
                  apiKey: "sk-test-ws-override-1234567890",
                  defaultModel: "gpt-4o"
                }}) {{
                provider workspaceId defaultModel keyHint
              }}
            }}""",
            auth_headers,
        )
        override = data["putWorkspaceProviderOverride"]
        assert override["provider"] == "openai"
        assert override["workspaceId"] == test_workspace["id"]
        assert override["defaultModel"] == "gpt-4o"
        assert override["keyHint"] == "sk***90"

    async def test_put_workspace_provider_override_member_is_forbidden(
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
              putWorkspaceProviderOverride(
                workspaceId: "{test_workspace["id"]}",
                provider: "openai",
                input: {{ apiKey: "sk-member-key" }}) {{
                provider
              }}
            }}""",
            second_user["auth_headers"],
        )
        assert _code(body) == "FORBIDDEN"

    async def test_delete_workspace_provider_override(
        self, client, auth_headers, test_workspace
    ):
        await _mut(
            client,
            f"""mutation {{
              putWorkspaceProviderOverride(
                workspaceId: "{test_workspace["id"]}",
                provider: "openai",
                input: {{ apiKey: "sk-test-ws-del-1234567890" }}) {{
                provider
              }}
            }}""",
            auth_headers,
        )
        data = await _mut(
            client,
            f"""mutation {{
              deleteWorkspaceProviderOverride(
                workspaceId: "{test_workspace["id"]}",
                provider: "openai") {{
                success provider
              }}
            }}""",
            auth_headers,
        )
        assert data["deleteWorkspaceProviderOverride"]["success"] is True
        body = await _gql(
            client,
            f"""mutation {{
              deleteWorkspaceProviderOverride(
                workspaceId: "{test_workspace["id"]}",
                provider: "openai") {{ success }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "NOT_FOUND"

    async def test_fetch_workspace_provider_models_no_config_is_bad_input(
        self, client, auth_headers, test_workspace
    ):
        body = await _gql(
            client,
            f"""mutation {{
              fetchWorkspaceProviderModels(
                workspaceId: "{test_workspace["id"]}",
                provider: "openai") {{ provider models }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_test_workspace_provider_no_config(
        self, client, auth_headers, test_workspace
    ):
        data = await _mut(
            client,
            f"""mutation {{
              testWorkspaceProvider(
                workspaceId: "{test_workspace["id"]}",
                provider: "openai") {{
                provider success message
              }}
            }}""",
            auth_headers,
        )
        result = data["testWorkspaceProvider"]
        assert result["success"] is False
        assert "no workspace override" in result["message"].lower()


class _FakeMCPResp:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.headers = {}
        self.text = ""

    def json(self):
        return self._payload


class _FakeMCPClient:
    """httpx.AsyncClient stand-in speaking JSON-RPC to a fake MCP server.

    Same shape as the one in test_mcp_usability.py: the probe only
    ever POSTs, so GET/stream raise. The URL is a public IP literal
    (example.com's address), so the SSRF guard allows it with no
    DNS lookup, and no real network is ever touched.
    """

    TOOLS = [
        {"name": "search", "description": "Search the web", "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}}},
        {"name": "fetch", "description": "Fetch a URL", "inputSchema": {"type": "object", "properties": {}}},
    ]

    def __init__(self, *args, **kwargs):
        self.posts = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, **kwargs):
        raise AssertionError("unexpected GET")

    async def post(self, url, **kwargs):
        self.posts.append((url, kwargs.get("json") or {}))
        body = kwargs.get("json") or {}
        method = body.get("method")
        if method == "initialize":
            return _FakeMCPResp(200, {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-03-26", "capabilities": {}, "serverInfo": {"name": "fake", "version": "1"}}})
        if method == "notifications/initialized":
            return _FakeMCPResp(200, {})
        if method == "tools/list":
            return _FakeMCPResp(200, {"jsonrpc": "2.0", "id": 2, "result": {"tools": list(self.TOOLS)}})
        return _FakeMCPResp(200, {"jsonrpc": "2.0", "id": 1, "result": {}})

    def stream(self, *args, **kwargs):
        raise AssertionError("unexpected stream")


MCP_URL = "https://93.184.216.34/mcp"


class TestMcpMutations:
    async def _create_server(
        self, client, headers, ws_id, monkeypatch, name="GQL MCP Server"
    ):
        import httpx

        monkeypatch.setattr(httpx, "AsyncClient", _FakeMCPClient)
        data = await _mut(
            client,
            f"""mutation {{
              createMcpServer(workspaceId: "{ws_id}", input: {{
                name: "{name}", url: "{MCP_URL}"
              }}) {{
                id workspaceId name url transport enabled
                toolCount lastError
                tools
              }}
            }}""",
            headers,
        )
        return data["createMcpServer"]

    async def test_create_mcp_server(
        self, client, auth_headers, test_workspace, monkeypatch
    ):
        server = await self._create_server(
            client, auth_headers, test_workspace["id"], monkeypatch
        )
        assert server["name"] == "GQL MCP Server"
        assert server["url"] == MCP_URL
        assert server["transport"] == "streamable-http"
        assert server["enabled"] is True
        assert server["toolCount"] == 2
        assert server["lastError"] is None
        assert {t["name"] for t in server["tools"]} == {"search", "fetch"}

    async def test_create_mcp_server_loopback_url_is_bad_input(
        self, client, auth_headers, test_workspace
    ):
        """The SSRF guard refuses loopback targets at validation time."""
        body = await _gql(
            client,
            f"""mutation {{
              createMcpServer(workspaceId: "{test_workspace["id"]}", input: {{
                name: "Loopback", url: "http://127.0.0.1:1"
              }}) {{ id }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_create_mcp_server_member_is_forbidden(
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
              createMcpServer(workspaceId: "{test_workspace["id"]}", input: {{
                name: "Member Server", url: "{MCP_URL}"
              }}) {{ id }}
            }}""",
            second_user["auth_headers"],
        )
        assert _code(body) == "FORBIDDEN"

    async def test_update_mcp_server(
        self, client, auth_headers, test_workspace, monkeypatch
    ):
        server = await self._create_server(
            client, auth_headers, test_workspace["id"], monkeypatch
        )
        # Name-only update does not retest the server: no network.
        data = await _mut(
            client,
            f"""mutation {{
              updateMcpServer(workspaceId: "{test_workspace["id"]}",
                id: "{server['id']}",
                input: {{name: "Renamed MCP Server"}}) {{
                id name url enabled
              }}
            }}""",
            auth_headers,
        )
        assert data["updateMcpServer"]["name"] == "Renamed MCP Server"
        assert data["updateMcpServer"]["url"] == MCP_URL

    async def test_delete_mcp_server(
        self, client, auth_headers, test_workspace, monkeypatch
    ):
        server = await self._create_server(
            client, auth_headers, test_workspace["id"], monkeypatch
        )
        data = await _mut(
            client,
            f"""mutation {{
              deleteMcpServer(workspaceId: "{test_workspace["id"]}",
                id: "{server['id']}") {{
                success mcpServer {{ id name }}
              }}
            }}""",
            auth_headers,
        )
        assert data["deleteMcpServer"]["success"] is True
        assert data["deleteMcpServer"]["mcpServer"]["id"] == server["id"]

    async def test_verify_mcp_server(
        self, client, auth_headers, test_workspace, monkeypatch
    ):
        import httpx

        monkeypatch.setattr(httpx, "AsyncClient", _FakeMCPClient)
        data = await _mut(
            client,
            f"""mutation {{
              verifyMcpServer(workspaceId: "{test_workspace["id"]}", input: {{
                name: "Verify Me", url: "{MCP_URL}"
              }}) {{
                serverId success message tools
              }}
            }}""",
            auth_headers,
        )
        result = data["verifyMcpServer"]
        assert result["serverId"] == "preview"
        assert result["success"] is True
        assert {t["name"] for t in result["tools"]} == {"search", "fetch"}

    async def test_test_mcp_server(
        self, client, auth_headers, test_workspace, monkeypatch
    ):
        import httpx

        server = await self._create_server(
            client, auth_headers, test_workspace["id"], monkeypatch
        )
        monkeypatch.setattr(httpx, "AsyncClient", _FakeMCPClient)
        data = await _mut(
            client,
            f"""mutation {{
              testMcpServer(workspaceId: "{test_workspace["id"]}",
                id: "{server['id']}") {{
                serverId success message tools
              }}
            }}""",
            auth_headers,
        )
        result = data["testMcpServer"]
        assert result["serverId"] == server["id"]
        assert result["success"] is True
        assert {t["name"] for t in result["tools"]} == {"search", "fetch"}

    async def test_refresh_mcp_server(
        self, client, auth_headers, test_workspace, monkeypatch
    ):
        import httpx

        server = await self._create_server(
            client, auth_headers, test_workspace["id"], monkeypatch
        )
        monkeypatch.setattr(httpx, "AsyncClient", _FakeMCPClient)
        data = await _mut(
            client,
            f"""mutation {{
              refreshMcpServer(workspaceId: "{test_workspace["id"]}",
                id: "{server['id']}") {{
                serverId added removed changed error refreshed tools
              }}
            }}""",
            auth_headers,
        )
        result = data["refreshMcpServer"]
        assert result["serverId"] == server["id"]
        assert result["refreshed"] is True
        assert result["error"] is None
        assert result["added"] == []
        assert result["removed"] == []

    async def test_enable_and_disable_mcp_server(
        self, client, auth_headers, test_workspace, monkeypatch
    ):
        server = await self._create_server(
            client, auth_headers, test_workspace["id"], monkeypatch
        )
        data = await _mut(
            client,
            f"""mutation {{
              disableMcpServer(workspaceId: "{test_workspace["id"]}",
                id: "{server['id']}") {{ id enabled }}
            }}""",
            auth_headers,
        )
        assert data["disableMcpServer"]["enabled"] is False
        data = await _mut(
            client,
            f"""mutation {{
              enableMcpServer(workspaceId: "{test_workspace["id"]}",
                id: "{server['id']}") {{ id enabled }}
            }}""",
            auth_headers,
        )
        assert data["enableMcpServer"]["enabled"] is True

    async def test_delete_mcp_marketplace_entry_non_superuser_is_forbidden(
        self, client, auth_headers
    ):
        body = await _gql(
            client,
            """mutation {
              deleteMcpMarketplaceEntry(id: "no-such-entry") { success }
            }""",
            auth_headers,
        )
        assert _code(body) == "FORBIDDEN"

    async def test_delete_mcp_marketplace_entry_missing_is_not_found(
        self, client, auth_headers, test_user, db_session
    ):
        await _make_superuser(db_session, test_user)
        body = await _gql(
            client,
            """mutation {
              deleteMcpMarketplaceEntry(id: "no-such-entry") { success }
            }""",
            auth_headers,
        )
        assert _code(body) == "NOT_FOUND"

    async def test_seed_mcp_models(self, client, auth_headers):
        data = await _mut(
            client,
            """mutation {
              seedMcpModels { seeded message }
            }""",
            auth_headers,
        )
        assert isinstance(data["seedMcpModels"]["seeded"], int)
        assert data["seedMcpModels"]["seeded"] >= 0
        assert "Seeded" in data["seedMcpModels"]["message"]


class TestWebhookMutations:
    async def _create_subscription(
        self, client, headers, ws_id, url="https://example.com/hook"
    ):
        data = await _mut(
            client,
            f"""mutation {{
              createWebhookSubscription(workspaceId: "{ws_id}", input: {{
                url: "{url}", events: ["run.completed"]
              }}) {{
                success secret
                subscription {{ id workspaceId url events active secretHint }}
              }}
            }}""",
            headers,
        )
        return data["createWebhookSubscription"]

    async def test_create_webhook_subscription(
        self, client, auth_headers, test_workspace
    ):
        payload = await self._create_subscription(
            client, auth_headers, test_workspace["id"]
        )
        assert payload["success"] is True
        assert payload["secret"]
        sub = payload["subscription"]
        assert sub["url"] == "https://example.com/hook"
        assert sub["events"] == ["run.completed"]
        assert sub["active"] is True
        assert payload["secret"] not in str(sub)

    async def test_create_webhook_subscription_member_is_forbidden(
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
              createWebhookSubscription(workspaceId: "{test_workspace["id"]}",
                input: {{
                  url: "https://example.com/hook", events: ["run.completed"]
                }}) {{ success }}
            }}""",
            second_user["auth_headers"],
        )
        assert _code(body) == "FORBIDDEN"

    async def test_create_webhook_subscription_bad_event_is_bad_input(
        self, client, auth_headers, test_workspace
    ):
        body = await _gql(
            client,
            f"""mutation {{
              createWebhookSubscription(workspaceId: "{test_workspace["id"]}",
                input: {{
                  url: "https://example.com/hook", events: ["nope"]
                }}) {{ success }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_delete_webhook_subscription(
        self, client, auth_headers, test_workspace
    ):
        payload = await self._create_subscription(
            client, auth_headers, test_workspace["id"]
        )
        sub_id = payload["subscription"]["id"]
        data = await _mut(
            client,
            f"""mutation {{
              deleteWebhookSubscription(workspaceId: "{test_workspace["id"]}",
                id: "{sub_id}") {{
                success subscription {{ id url }}
              }}
            }}""",
            auth_headers,
        )
        assert data["deleteWebhookSubscription"]["success"] is True
        assert data["deleteWebhookSubscription"]["subscription"]["id"] == sub_id

    async def test_rotate_webhook_secret(
        self, client, auth_headers, test_workspace
    ):
        payload = await self._create_subscription(
            client, auth_headers, test_workspace["id"]
        )
        sub_id = payload["subscription"]["id"]
        old_secret = payload["secret"]
        data = await _mut(
            client,
            f"""mutation {{
              rotateWebhookSecret(workspaceId: "{test_workspace["id"]}",
                id: "{sub_id}") {{
                success secret subscription {{ id }}
              }}
            }}""",
            auth_headers,
        )
        assert data["rotateWebhookSecret"]["success"] is True
        assert data["rotateWebhookSecret"]["secret"]
        assert data["rotateWebhookSecret"]["secret"] != old_secret

    async def test_retry_webhook_delivery(
        self, client, auth_headers, test_workspace, db_session
    ):
        """Seed a failed delivery against a blocked URL: the retry
        is answered by the SSRF guard, with no network call."""
        from app.services import outbound_webhooks

        payload = await self._create_subscription(
            client, auth_headers, test_workspace["id"]
        )
        sub_id = payload["subscription"]["id"]
        delivery = {
            "id": "gql-delivery-1",
            "workspace_id": test_workspace["id"],
            "subscription_id": sub_id,
            "event": "run.completed",
            "url": "http://127.0.0.1:1/hook",
            "payload": {"run_id": "x"},
            "status": "failed",
            "attempts": 0,
            "next_retry_at": None,
            "created_at": "2026-01-01T00:00:00Z",
        }
        db_session.set(outbound_webhooks.DELIVERIES, delivery["id"], delivery)
        # Point the subscription at the blocked URL too: the
        # retry posts to the subscription's URL, not the row's.
        sub = db_session.get(outbound_webhooks.SUBSCRIPTIONS, sub_id)
        sub["url"] = "http://127.0.0.1:1/hook"
        db_session.set(outbound_webhooks.SUBSCRIPTIONS, sub_id, sub)
        data = await _mut(
            client,
            f"""mutation {{
              retryWebhookDelivery(workspaceId: "{test_workspace["id"]}",
                deliveryId: "gql-delivery-1") {{
                id status attempts error
              }}
            }}""",
            auth_headers,
        )
        result = data["retryWebhookDelivery"]
        assert result["id"] == "gql-delivery-1"
        assert result["status"] == "failed"
        assert result["attempts"] == 1
        assert "Blocked" in result["error"]

    async def test_retry_failed_webhook_deliveries_empty(
        self, client, auth_headers, test_workspace
    ):
        data = await _mut(
            client,
            f"""mutation {{
              retryFailedWebhookDeliveries(
                workspaceId: "{test_workspace["id"]}") {{
                id status
              }}
            }}""",
            auth_headers,
        )
        assert data["retryFailedWebhookDeliveries"] == []

    async def test_test_webhook_debugger(
        self, client, auth_headers, test_workspace
    ):
        data = await _mut(
            client,
            f"""mutation {{
              testWebhookDebugger(workspaceId: "{test_workspace["id"]}",
                input: {{url: "http://127.0.0.1:1/hook"}}) {{
                id workspaceId url method statusCode error
              }}
            }}""",
            auth_headers,
        )
        log = data["testWebhookDebugger"]
        assert log["url"] == "http://127.0.0.1:1/hook"
        assert log["method"] == "POST"
        assert log["statusCode"] is None
        assert "Blocked" in log["error"]

    async def test_test_webhook_debugger_member_can_call(
        self, client, auth_headers, second_user, test_workspace
    ):
        """Debugger reads are member-level on REST, not admin: a
        member may test, exactly as the endpoint allows."""
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              testWebhookDebugger(workspaceId: "{test_workspace["id"]}",
                input: {{url: "http://127.0.0.1:1/hook"}}) {{
                id error
              }}
            }}""",
            second_user["auth_headers"],
        )
        assert "Blocked" in data["testWebhookDebugger"]["error"]

    async def test_retry_webhook_log(
        self, client, auth_headers, test_workspace, db_session
    ):
        from app.services import webhook_debugger

        log = {
            "id": "gql-log-1",
            "workspace_id": test_workspace["id"],
            "webhook_id": "test",
            "direction": "outbound",
            "method": "POST",
            "url": "http://127.0.0.1:1/hook",
            "headers": {},
            "body": None,
            "status_code": None,
            "response_body": None,
            "duration_ms": 0,
            "error": "Blocked: URL points to a private/internal network (SSRF protection)",
            "created_at": "2026-01-01T00:00:00Z",
        }
        db_session.set(webhook_debugger.WEBHOOK_LOGS, log["id"], log)
        data = await _mut(
            client,
            f"""mutation {{
              retryWebhookLog(workspaceId: "{test_workspace["id"]}",
                id: "gql-log-1") {{
                id url error
              }}
            }}""",
            auth_headers,
        )
        result = data["retryWebhookLog"]
        assert result["url"] == "http://127.0.0.1:1/hook"
        assert "Blocked" in result["error"]


class TestBudgetMutations:
    async def test_update_budget(
        self, client, auth_headers, test_workspace
    ):
        data = await _mut(
            client,
            f"""mutation {{
              updateBudget(workspaceId: "{test_workspace["id"]}", input: {{
                monthlyLimitUsd: 25.0, alertThresholdPct: 90, hardLimit: false
              }}) {{
                blocked
                budget {{ monthlyLimitUsd alertThresholdPct hardLimit }}
                monthly {{ totalCostUsd }}
              }}
            }}""",
            auth_headers,
        )
        budget = data["updateBudget"]
        assert budget["blocked"] is False
        assert budget["budget"]["monthlyLimitUsd"] == 25.0
        assert budget["budget"]["alertThresholdPct"] == 90
        assert budget["budget"]["hardLimit"] is False

    async def test_update_budget_member_is_forbidden(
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
              updateBudget(workspaceId: "{test_workspace["id"]}", input: {{
                monthlyLimitUsd: 25.0
              }}) {{ blocked }}
            }}""",
            second_user["auth_headers"],
        )
        assert _code(body) == "FORBIDDEN"


class TestEvaluationMutations:
    async def _create_suite(
        self, client, headers, ws_id, name="GQL Eval Suite"
    ):
        data = await _mut(
            client,
            f"""mutation {{
              createEvaluationSuite(workspaceId: "{ws_id}", input: {{
                name: "{name}",
                testCases: [{{input: "2+2", expectedOutput: "4"}}]
              }}) {{
                id workspaceId name testCases
              }}
            }}""",
            headers,
        )
        return data["createEvaluationSuite"]

    async def _create_run(self, client, headers, ws_id, suite_id):
        data = await _mut(
            client,
            f"""mutation {{
              createEvaluationRun(workspaceId: "{ws_id}", input: {{
                suiteId: "{suite_id}"
              }}) {{
                id workspaceId suiteId status
              }}
            }}""",
            headers,
        )
        return data["createEvaluationRun"]

    async def test_create_evaluation_suite(
        self, client, auth_headers, test_workspace
    ):
        suite = await self._create_suite(
            client, auth_headers, test_workspace["id"]
        )
        assert suite["name"] == "GQL Eval Suite"
        assert suite["workspaceId"] == test_workspace["id"]
        assert suite["testCases"][0]["input"] == "2+2"
        assert suite["testCases"][0]["expectedOutput"] == "4"

    async def test_add_evaluation_test_case(
        self, client, auth_headers, test_workspace
    ):
        suite = await self._create_suite(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              addEvaluationTestCase(workspaceId: "{test_workspace["id"]}",
                suiteId: "{suite['id']}",
                input: {{input: "3+3", expectedOutput: "6"}}) {{
                id input expectedOutput
              }}
            }}""",
            auth_headers,
        )
        case = data["addEvaluationTestCase"]
        assert case["input"] == "3+3"
        assert case["expectedOutput"] == "6"

    async def test_create_evaluation_run(
        self, client, auth_headers, test_workspace
    ):
        suite = await self._create_suite(
            client, auth_headers, test_workspace["id"]
        )
        run = await self._create_run(
            client, auth_headers, test_workspace["id"], suite["id"]
        )
        assert run["suiteId"] == suite["id"]
        assert run["status"] == "pending"

    async def test_add_evaluation_result(
        self, client, auth_headers, test_workspace
    ):
        suite = await self._create_suite(
            client, auth_headers, test_workspace["id"]
        )
        run = await self._create_run(
            client, auth_headers, test_workspace["id"], suite["id"]
        )
        case = await _mut(
            client,
            f"""mutation {{
              addEvaluationTestCase(workspaceId: "{test_workspace["id"]}",
                suiteId: "{suite['id']}",
                input: {{input: "2+2", expectedOutput: "4"}}) {{
                id input
              }}
            }}""",
            auth_headers,
        )
        case_id = case["addEvaluationTestCase"]["id"]
        data = await _mut(
            client,
            f"""mutation {{
              addEvaluationResult(workspaceId: "{test_workspace["id"]}",
                runId: "{run['id']}",
                input: {{
                  testCaseId: "{case_id}", input: "2+2",
                  actualOutput: "4", score: 1.0, passed: true
                }}) {{
                id runId testCaseId input actualOutput score passed
              }}
            }}""",
            auth_headers,
        )
        result = data["addEvaluationResult"]
        assert result["runId"] == run["id"]
        assert result["score"] == 1.0
        assert result["passed"] is True

    async def test_complete_evaluation_run(
        self, client, auth_headers, test_workspace
    ):
        suite = await self._create_suite(
            client, auth_headers, test_workspace["id"]
        )
        run = await self._create_run(
            client, auth_headers, test_workspace["id"], suite["id"]
        )
        case = await _mut(
            client,
            f"""mutation {{
              addEvaluationTestCase(workspaceId: "{test_workspace["id"]}",
                suiteId: "{suite['id']}",
                input: {{input: "2+2", expectedOutput: "4"}}) {{
                id input
              }}
            }}""",
            auth_headers,
        )
        case_id = case["addEvaluationTestCase"]["id"]
        await _mut(
            client,
            f"""mutation {{
              addEvaluationResult(workspaceId: "{test_workspace["id"]}",
                runId: "{run['id']}",
                input: {{
                  testCaseId: "{case_id}", input: "2+2",
                  actualOutput: "4", score: 1.0, passed: true
                }}) {{ id }}
            }}""",
            auth_headers,
        )
        data = await _mut(
            client,
            f"""mutation {{
              completeEvaluationRun(workspaceId: "{test_workspace["id"]}",
                runId: "{run['id']}") {{
                id status summary
              }}
            }}""",
            auth_headers,
        )
        completed = data["completeEvaluationRun"]
        assert completed["status"] == "completed"
        assert completed["summary"]["total"] == 1
        assert completed["summary"]["passed"] == 1
        assert completed["summary"]["avg_score"] == 1.0

    async def test_execute_evaluation_run(
        self, client, auth_headers, test_workspace
    ):
        # Empty suite: no agent calls, the run just completes.
        suite = await self._create_suite(
            client, auth_headers, test_workspace["id"]
        )
        # Clear the inline case by making a second, empty suite.
        data = await _mut(
            client,
            f"""mutation {{
              createEvaluationSuite(workspaceId: "{test_workspace["id"]}",
                input: {{name: "Empty Eval Suite"}}) {{
                id name testCases
              }}
            }}""",
            auth_headers,
        )
        empty_suite = data["createEvaluationSuite"]
        assert empty_suite["testCases"] == []
        run = await self._create_run(
            client, auth_headers, test_workspace["id"], empty_suite["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              executeEvaluationRun(workspaceId: "{test_workspace["id"]}",
                runId: "{run['id']}") {{
                id status summary
              }}
            }}""",
            auth_headers,
        )
        executed = data["executeEvaluationRun"]
        assert executed["status"] == "completed"
        assert executed["summary"]["total"] == 0

    async def test_member_can_create_evaluation_suite(
        self, client, auth_headers, second_user, test_workspace
    ):
        """REST has no role floor here: any member may write evals."""
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        suite = await self._create_suite(
            client, second_user["auth_headers"], test_workspace["id"]
        )
        assert suite["name"] == "GQL Eval Suite"


class TestAbTestMutations:
    async def _create_ab_test(
        self, client, headers, ws_id, name="GQL AB Test"
    ):
        data = await _mut(
            client,
            f"""mutation {{
              createAbTest(workspaceId: "{ws_id}", input: {{
                name: "{name}",
                variants: [
                  {{name: "A", content: "prompt A"}},
                  {{name: "B", content: "prompt B"}}
                ]
              }}) {{
                id workspaceId name status trafficSplit
              }}
            }}""",
            headers,
        )
        return data["createAbTest"]

    async def _variants(self, client, headers, ws_id, test_id):
        body = await _gql(
            client,
            f"""{{ abTestVariants(workspaceId: "{ws_id}",
              testId: "{test_id}", first: 10) {{
              edges {{ node {{ id name isControl }} }}
            }} }}""",
            headers,
        )
        assert "errors" not in body, body
        return [e["node"] for e in body["data"]["abTestVariants"]["edges"]]

    async def test_create_ab_test(
        self, client, auth_headers, test_workspace
    ):
        test = await self._create_ab_test(
            client, auth_headers, test_workspace["id"]
        )
        assert test["name"] == "GQL AB Test"
        assert test["status"] == "draft"
        assert test["trafficSplit"] == 50
        variants = await self._variants(
            client, auth_headers, test_workspace["id"], test["id"]
        )
        assert len(variants) == 2
        assert variants[0]["isControl"] is True
        assert variants[1]["isControl"] is False

    async def test_start_and_stop_ab_test(
        self, client, auth_headers, test_workspace
    ):
        test = await self._create_ab_test(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              startAbTest(workspaceId: "{test_workspace["id"]}",
                id: "{test['id']}") {{ id status }}
            }}""",
            auth_headers,
        )
        assert data["startAbTest"]["status"] == "running"
        data = await _mut(
            client,
            f"""mutation {{
              stopAbTest(workspaceId: "{test_workspace["id"]}",
                id: "{test['id']}") {{ id status }}
            }}""",
            auth_headers,
        )
        assert data["stopAbTest"]["status"] == "completed"

    async def test_record_ab_test_result(
        self, client, auth_headers, test_workspace
    ):
        test = await self._create_ab_test(
            client, auth_headers, test_workspace["id"]
        )
        variants = await self._variants(
            client, auth_headers, test_workspace["id"], test["id"]
        )
        variant_id = variants[0]["id"]
        data = await _mut(
            client,
            f"""mutation {{
              recordAbTestResult(workspaceId: "{test_workspace["id"]}",
                testId: "{test['id']}",
                input: {{
                  variantId: "{variant_id}", input: "hello",
                  output: "hi", score: 0.9, latencyMs: 120
                }}) {{
                id testId variantId input output score latencyMs
              }}
            }}""",
            auth_headers,
        )
        result = data["recordAbTestResult"]
        assert result["testId"] == test["id"]
        assert result["variantId"] == variant_id
        assert result["score"] == 0.9
        assert result["latencyMs"] == 120

    async def test_update_ab_test_variant(
        self, client, auth_headers, test_workspace
    ):
        test = await self._create_ab_test(
            client, auth_headers, test_workspace["id"]
        )
        variants = await self._variants(
            client, auth_headers, test_workspace["id"], test["id"]
        )
        variant_id = variants[1]["id"]
        data = await _mut(
            client,
            f"""mutation {{
              updateAbTestVariant(workspaceId: "{test_workspace["id"]}",
                testId: "{test['id']}", variantId: "{variant_id}",
                input: {{content: "prompt B revised"}}) {{
                id testId name content isControl
              }}
            }}""",
            auth_headers,
        )
        variant = data["updateAbTestVariant"]
        assert variant["id"] == variant_id
        assert variant["content"] == "prompt B revised"
        assert variant["isControl"] is False


class TestWorkflowMutations:
    DAG = '{nodes: [{id: "n1", type: "agent", config: {}}], edges: []}'

    async def _create_workflow(
        self, client, headers, ws_id, name="GQL Workflow"
    ):
        data = await _mut(
            client,
            f"""mutation {{
              createWorkflow(workspaceId: "{ws_id}", input: {{
                name: "{name}", dagDefinition: {self.DAG}
              }}) {{
                id workspaceId name status version dagDefinition
              }}
            }}""",
            headers,
        )
        return data["createWorkflow"]

    async def _activate_workflow(self, client, headers, ws_id, workflow_id):
        data = await _mut(
            client,
            f"""mutation {{
              updateWorkflow(workspaceId: "{ws_id}", id: "{workflow_id}",
                input: {{status: ACTIVE}}) {{ id status }}
            }}""",
            headers,
        )
        assert data["updateWorkflow"]["status"] == "ACTIVE"

    async def _execute(self, client, headers, ws_id, workflow_id):
        data = await _mut(
            client,
            f"""mutation {{
              executeWorkflow(workspaceId: "{ws_id}", id: "{workflow_id}") {{
                id workflowId status
              }}
            }}""",
            headers,
        )
        return data["executeWorkflow"]

    async def test_create_workflow(
        self, client, auth_headers, test_workspace
    ):
        workflow = await self._create_workflow(
            client, auth_headers, test_workspace["id"]
        )
        assert workflow["name"] == "GQL Workflow"
        assert workflow["status"] == "DRAFT"
        assert workflow["version"] == 1
        assert workflow["dagDefinition"]["nodes"][0]["id"] == "n1"

    async def test_create_workflow_bad_dag_is_bad_input(
        self, client, auth_headers, test_workspace
    ):
        body = await _gql(
            client,
            f"""mutation {{
              createWorkflow(workspaceId: "{test_workspace["id"]}", input: {{
                name: "Bad DAG", dagDefinition: {{nodes: [], edges: []}}
              }}) {{ id }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_update_workflow(
        self, client, auth_headers, test_workspace
    ):
        workflow = await self._create_workflow(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              updateWorkflow(workspaceId: "{test_workspace["id"]}",
                id: "{workflow['id']}",
                input: {{name: "Renamed Workflow", status: ACTIVE}}) {{
                id name status
              }}
            }}""",
            auth_headers,
        )
        assert data["updateWorkflow"]["name"] == "Renamed Workflow"
        assert data["updateWorkflow"]["status"] == "ACTIVE"

    async def test_delete_workflow(
        self, client, auth_headers, test_workspace
    ):
        workflow = await self._create_workflow(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              deleteWorkflow(workspaceId: "{test_workspace["id"]}",
                id: "{workflow['id']}") {{
                success workflow {{ id name }}
              }}
            }}""",
            auth_headers,
        )
        assert data["deleteWorkflow"]["success"] is True
        assert data["deleteWorkflow"]["workflow"]["id"] == workflow["id"]
        body = await _gql(
            client,
            f"""{{ workflow(workspaceId: "{test_workspace["id"]}",
              id: "{workflow['id']}") {{ id }} }}""",
            auth_headers,
        )
        assert _code(body) == "NOT_FOUND"

    async def test_delete_workflow_member_is_forbidden(
        self, client, auth_headers, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        workflow = await self._create_workflow(
            client, auth_headers, test_workspace["id"]
        )
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              deleteWorkflow(workspaceId: "{test_workspace["id"]}",
                id: "{workflow['id']}") {{ success }}
            }}""",
            second_user["auth_headers"],
        )
        assert _code(body) == "FORBIDDEN"

    async def test_execute_workflow(
        self, client, auth_headers, test_workspace
    ):
        workflow = await self._create_workflow(
            client, auth_headers, test_workspace["id"]
        )
        await self._activate_workflow(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        execution = await self._execute(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        assert execution["workflowId"] == workflow["id"]
        assert execution["status"] == "PENDING"

    async def test_execute_draft_workflow_is_bad_input(
        self, client, auth_headers, test_workspace
    ):
        workflow = await self._create_workflow(
            client, auth_headers, test_workspace["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              executeWorkflow(workspaceId: "{test_workspace["id"]}",
                id: "{workflow['id']}") {{ id }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_start_workflow_execution(
        self, client, auth_headers, test_workspace
    ):
        workflow = await self._create_workflow(
            client, auth_headers, test_workspace["id"]
        )
        await self._activate_workflow(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        execution = await self._execute(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              startWorkflowExecution(workspaceId: "{test_workspace["id"]}",
                id: "{execution['id']}", autoRun: false) {{
                id status
              }}
            }}""",
            auth_headers,
        )
        assert data["startWorkflowExecution"]["status"] == "RUNNING"

    async def test_pause_workflow_execution(
        self, client, auth_headers, test_workspace
    ):
        workflow = await self._create_workflow(
            client, auth_headers, test_workspace["id"]
        )
        await self._activate_workflow(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        execution = await self._execute(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        await _mut(
            client,
            f"""mutation {{
              startWorkflowExecution(workspaceId: "{test_workspace["id"]}",
                id: "{execution['id']}", autoRun: false) {{ id }}
            }}""",
            auth_headers,
        )
        data = await _mut(
            client,
            f"""mutation {{
              pauseWorkflowExecution(workspaceId: "{test_workspace["id"]}",
                id: "{execution['id']}") {{ id status }}
            }}""",
            auth_headers,
        )
        assert data["pauseWorkflowExecution"]["status"] == "PAUSED"

    async def test_resume_workflow_execution(
        self, client, auth_headers, test_workspace
    ):
        workflow = await self._create_workflow(
            client, auth_headers, test_workspace["id"]
        )
        await self._activate_workflow(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        execution = await self._execute(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        await _mut(
            client,
            f"""mutation {{
              startWorkflowExecution(workspaceId: "{test_workspace["id"]}",
                id: "{execution['id']}", autoRun: false) {{ id }}
            }}""",
            auth_headers,
        )
        await _mut(
            client,
            f"""mutation {{
              pauseWorkflowExecution(workspaceId: "{test_workspace["id"]}",
                id: "{execution['id']}") {{ id }}
            }}""",
            auth_headers,
        )
        data = await _mut(
            client,
            f"""mutation {{
              resumeWorkflowExecution(workspaceId: "{test_workspace["id"]}",
                id: "{execution['id']}", autoRun: false) {{
                id status
              }}
            }}""",
            auth_headers,
        )
        assert data["resumeWorkflowExecution"]["status"] == "RUNNING"

    async def test_cancel_workflow_execution(
        self, client, auth_headers, test_workspace
    ):
        workflow = await self._create_workflow(
            client, auth_headers, test_workspace["id"]
        )
        await self._activate_workflow(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        execution = await self._execute(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              cancelWorkflowExecution(workspaceId: "{test_workspace["id"]}",
                id: "{execution['id']}") {{ id status }}
            }}""",
            auth_headers,
        )
        assert data["cancelWorkflowExecution"]["status"] == "CANCELLED"

    async def test_approve_workflow_execution(
        self, client, auth_headers, test_workspace, db_session
    ):
        from app.services import workflow_service

        workflow = await self._create_workflow(
            client, auth_headers, test_workspace["id"]
        )
        await self._activate_workflow(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        execution = await self._execute(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        # Park the execution at the approval gate, as the engine
        # does when a node asks a human.
        row = await workflow_service.get_execution(
            db_session, execution["id"]
        )
        await workflow_service.request_approval(db_session, row)
        data = await _mut(
            client,
            f"""mutation {{
              approveWorkflowExecution(workspaceId: "{test_workspace["id"]}",
                id: "{execution['id']}", autoRun: false) {{
                id status
              }}
            }}""",
            auth_headers,
        )
        assert data["approveWorkflowExecution"]["status"] == "RUNNING"

    async def test_approve_workflow_execution_not_waiting_is_bad_input(
        self, client, auth_headers, test_workspace
    ):
        workflow = await self._create_workflow(
            client, auth_headers, test_workspace["id"]
        )
        await self._activate_workflow(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        execution = await self._execute(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              approveWorkflowExecution(workspaceId: "{test_workspace["id"]}",
                id: "{execution['id']}", autoRun: false) {{ id }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_create_workflow_webhook_token(
        self, client, auth_headers, test_workspace
    ):
        workflow = await self._create_workflow(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              createWorkflowWebhookToken(workspaceId: "{test_workspace["id"]}",
                id: "{workflow['id']}") {{
                success token workflowId
              }}
            }}""",
            auth_headers,
        )
        payload = data["createWorkflowWebhookToken"]
        assert payload["success"] is True
        assert payload["token"]
        assert payload["workflowId"] == workflow["id"]
        # Same token on a second call: it is minted once, not rotated.
        again = await _mut(
            client,
            f"""mutation {{
              createWorkflowWebhookToken(workspaceId: "{test_workspace["id"]}",
                id: "{workflow['id']}") {{ token }}
            }}""",
            auth_headers,
        )
        assert again["createWorkflowWebhookToken"]["token"] == payload["token"]

    async def test_create_workflow_webhook_token_member_is_forbidden(
        self, client, auth_headers, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        workflow = await self._create_workflow(
            client, auth_headers, test_workspace["id"]
        )
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              createWorkflowWebhookToken(workspaceId: "{test_workspace["id"]}",
                id: "{workflow['id']}") {{ token }}
            }}""",
            second_user["auth_headers"],
        )
        assert _code(body) == "FORBIDDEN"


    TRANSFORM_DAG = (
        '{nodes: ['
        '{id: "n1", type: "transform", config: {fields: [{key: "greeting", value: "hello"}]}}, '
        '{id: "n2", type: "transform", config: {fields: [{key: "echo", value: "{{input.name}} says {{n1.greeting}}"}]}}'
        '], edges: [{source: "n1", target: "n2"}]}'
    )

    async def _create_transform_workflow(
        self, client, headers, ws_id, name="GQL Transform Flow"
    ):
        data = await _mut(
            client,
            f"""mutation {{
              createWorkflow(workspaceId: "{ws_id}", input: {{
                name: "{name}", dagDefinition: {self.TRANSFORM_DAG}
              }}) {{
                id workspaceId name status version dagDefinition
              }}
            }}""",
            headers,
        )
        return data["createWorkflow"]

    async def _run_to_completion(
        self, client, headers, db_session, ws_id, execution_id
    ):
        """Start a pending execution without auto-run and drive the engine directly."""
        from app.services import execution_engine as ee
        from app.services import workflow_service

        data = await _mut(
            client,
            f"""mutation {{
              startWorkflowExecution(workspaceId: "{ws_id}",
                id: "{execution_id}", autoRun: false) {{
                id status
              }}
            }}""",
            headers,
        )
        assert data["startWorkflowExecution"]["status"] == "RUNNING"
        await ee.run_workflow_execution(db_session, execution_id)
        done = await workflow_service.get_execution(db_session, execution_id)
        from app.core.enums import WorkflowExecutionStatus

        assert (
            done["status"] == WorkflowExecutionStatus.COMPLETED.value
        ), done.get("error_message")
        return done

    async def test_execute_workflow_is_test(
        self, client, auth_headers, test_workspace
    ):
        workflow = await self._create_transform_workflow(
            client, auth_headers, test_workspace["id"]
        )
        await self._activate_workflow(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              executeWorkflow(workspaceId: "{test_workspace['id']}",
                id: "{workflow['id']}", isTest: true) {{
                id workflowId status isTest
              }}
            }}""",
            auth_headers,
        )
        execution = data["executeWorkflow"]
        assert execution["workflowId"] == workflow["id"]
        assert execution["status"] == "PENDING"
        assert execution["isTest"] is True

    async def test_workflow_executions_is_test_filter(
        self, client, auth_headers, test_workspace
    ):
        workflow = await self._create_transform_workflow(
            client, auth_headers, test_workspace["id"]
        )
        await self._activate_workflow(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        await self._execute(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              executeWorkflow(workspaceId: "{test_workspace['id']}",
                id: "{workflow['id']}", isTest: true) {{
                id
              }}
            }}""",
            auth_headers,
        )
        assert data["executeWorkflow"]["id"]
        body = await _gql(
            client,
            f"""{{ workflowExecutions(workspaceId: "{test_workspace['id']}",
              workflowId: "{workflow['id']}", isTest: true) {{
              totalCount edges {{ node {{ id isTest }} }}
            }} }}""",
            auth_headers,
        )
        test_runs = body["data"]["workflowExecutions"]
        assert test_runs["totalCount"] == 1
        assert test_runs["edges"][0]["node"]["isTest"] is True
        body = await _gql(
            client,
            f"""{{ workflowExecutions(workspaceId: "{test_workspace['id']}",
              workflowId: "{workflow['id']}", isTest: false) {{
              totalCount edges {{ node {{ id isTest }} }}
            }} }}""",
            auth_headers,
        )
        live_runs = body["data"]["workflowExecutions"]
        assert live_runs["totalCount"] == 1
        assert live_runs["edges"][0]["node"]["isTest"] is False

    async def test_run_single_node(
        self, client, auth_headers, db_session, test_workspace
    ):
        import asyncio

        from app.services import execution_graph_service, workflow_service

        ws_id = test_workspace["id"]
        workflow = await self._create_transform_workflow(
            client, auth_headers, ws_id
        )
        await self._activate_workflow(
            client, auth_headers, ws_id, workflow["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              executeWorkflow(workspaceId: "{ws_id}",
                id: "{workflow['id']}", inputData: {{name: "first"}}) {{
                id status
              }}
            }}""",
            auth_headers,
        )
        execution = data["executeWorkflow"]
        original = await self._run_to_completion(
            client, auth_headers, db_session, ws_id, execution["id"]
        )
        assert original["output_data"]["results"]["n2"]["echo"] == (
            "first says hello"
        )
        original_nodes = await execution_graph_service.list_execution_nodes(
            db_session, execution["id"]
        )
        assert len(original_nodes) == 2
        assert {n["node_id"] for n in original_nodes} == {"n1", "n2"}

        data = await _mut(
            client,
            f"""mutation {{
              runSingleNode(workspaceId: "{ws_id}",
                workflowId: "{workflow['id']}",
                executionId: "{execution['id']}", nodeId: "n2",
                inputOverride: {{name: "second"}}) {{
                id status isTest rerunOf fromNode
              }}
            }}""",
            auth_headers,
        )
        rerun = data["runSingleNode"]
        assert rerun["status"] == "RUNNING"
        assert rerun["isTest"] is True
        assert rerun["rerunOf"] == execution["id"]
        assert rerun["fromNode"] == "n2"

        # The service schedules the re-run in the background: poll
        # until it lands, instead of driving the engine twice.
        for _ in range(100):
            body = await _gql(
                client,
                f"""{{ workflowExecution(workspaceId: "{ws_id}",
                  workflowId: "{workflow['id']}",
                  executionId: "{rerun['id']}") {{
                  status outputData
                  nodes {{ nodeId status outputData }}
                }} }}""",
                auth_headers,
            )
            rerun_row = body["data"]["workflowExecution"]
            if rerun_row["status"] == "COMPLETED":
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("re-run did not complete")
        # Only n2 ran again: n1's stored output was injected, and the
        # input override reached the node instead of the original input.
        assert len(rerun_row["nodes"]) == 1
        assert rerun_row["nodes"][0]["nodeId"] == "n2"
        assert rerun_row["nodes"][0]["status"] == "completed"
        assert rerun_row["outputData"]["results"]["n2"]["echo"] == (
            "second says hello"
        )
        assert rerun_row["outputData"]["results"]["n1"]["greeting"] == "hello"
        rerun_db = await workflow_service.get_execution(
            db_session, rerun["id"]
        )
        assert rerun_db["is_test"] is True
        assert rerun_db["rerun_of"] == execution["id"]
        assert rerun_db["from_node"] == "n2"

    async def test_run_single_node_unknown_node_is_bad_input(
        self, client, auth_headers, db_session, test_workspace
    ):
        workflow = await self._create_transform_workflow(
            client, auth_headers, test_workspace["id"]
        )
        await self._activate_workflow(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        execution = await self._execute(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        await self._run_to_completion(
            client, auth_headers, db_session, test_workspace["id"], execution["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              runSingleNode(workspaceId: "{test_workspace['id']}",
                workflowId: "{workflow['id']}",
                executionId: "{execution['id']}", nodeId: "nope") {{
                id
              }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_run_single_node_pending_is_bad_input(
        self, client, auth_headers, test_workspace
    ):
        workflow = await self._create_transform_workflow(
            client, auth_headers, test_workspace["id"]
        )
        await self._activate_workflow(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        execution = await self._execute(
            client, auth_headers, test_workspace["id"], workflow["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              runSingleNode(workspaceId: "{test_workspace['id']}",
                workflowId: "{workflow['id']}",
                executionId: "{execution['id']}", nodeId: "n2") {{
                id
              }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"


class TestArtifactMutations:
    async def _create_artifact(
        self, client, headers, ws_id, name="GQL Artifact"
    ):
        data = await _mut(
            client,
            f"""mutation {{
              createArtifact(workspaceId: "{ws_id}", input: {{
                name: "{name}", contentType: "text/plain"
              }}) {{
                id workspaceId name contentType sizeBytes version
                hasStoredBytes
              }}
            }}""",
            headers,
        )
        return data["createArtifact"]

    async def test_create_artifact(
        self, client, auth_headers, test_workspace
    ):
        artifact = await self._create_artifact(
            client, auth_headers, test_workspace["id"]
        )
        assert artifact["name"] == "GQL Artifact"
        assert artifact["contentType"] == "text/plain"
        assert artifact["version"] == 1
        assert artifact["hasStoredBytes"] is False

    async def test_update_artifact(
        self, client, auth_headers, test_workspace
    ):
        artifact = await self._create_artifact(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              updateArtifact(workspaceId: "{test_workspace["id"]}",
                id: "{artifact['id']}",
                input: {{name: "Renamed Artifact"}}) {{
                id name version
              }}
            }}""",
            auth_headers,
        )
        assert data["updateArtifact"]["name"] == "Renamed Artifact"
        assert data["updateArtifact"]["version"] == 1

    async def test_delete_artifact(
        self, client, auth_headers, test_workspace
    ):
        artifact = await self._create_artifact(
            client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              deleteArtifact(workspaceId: "{test_workspace["id"]}",
                id: "{artifact['id']}") {{
                success artifact {{ id name }}
              }}
            }}""",
            auth_headers,
        )
        assert data["deleteArtifact"]["success"] is True
        assert data["deleteArtifact"]["artifact"]["id"] == artifact["id"]
        body = await _gql(
            client,
            f"""{{ artifact(workspaceId: "{test_workspace["id"]}",
              id: "{artifact['id']}") {{ id }} }}""",
            auth_headers,
        )
        assert _code(body) == "NOT_FOUND"

    async def test_delete_artifact_member_is_forbidden(
        self, client, auth_headers, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        artifact = await self._create_artifact(
            client, auth_headers, test_workspace["id"]
        )
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              deleteArtifact(workspaceId: "{test_workspace["id"]}",
                id: "{artifact['id']}") {{ success }}
            }}""",
            second_user["auth_headers"],
        )
        assert _code(body) == "FORBIDDEN"


class TestGalleryMutations:
    async def test_clone_gallery_agent(
        self, client, auth_headers, test_workspace
    ):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        await _activate_agent(
            client, auth_headers, test_workspace["id"], agent["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              publishAgent(workspaceId: "{test_workspace["id"]}",
                id: "{agent['id']}") {{ id published }}
            }}""",
            auth_headers,
        )
        assert data["publishAgent"]["published"] is True
        data = await _mut(
            client,
            f"""mutation {{
              cloneGalleryAgent(id: "{agent['id']}") {{
                id workspaceId name modelName
              }}
            }}""",
            auth_headers,
        )
        clone = data["cloneGalleryAgent"]
        assert clone["name"] == agent["name"]
        assert clone["id"] != agent["id"]
        # The clone lands in Personal, the signed-in default workspace.
        listing = await client.get("/api/v1/workspaces/", headers=auth_headers)
        personal = next(w for w in listing.json() if w["name"] == "Personal")
        assert clone["workspaceId"] == personal["id"]
        # Cloning twice into the same workspace returns the same clone.
        again = await _mut(
            client,
            f"""mutation {{
              cloneGalleryAgent(id: "{agent['id']}") {{ id }}
            }}""",
            auth_headers,
        )
        assert again["cloneGalleryAgent"]["id"] == clone["id"]

    async def test_clone_gallery_agent_not_gallery_is_not_found(
        self, client, auth_headers, test_workspace
    ):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              cloneGalleryAgent(id: "{agent['id']}") {{ id }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "NOT_FOUND"


class TestRunMutations:
    async def _seed_run(self, db_session, client, headers, ws_id):
        from app.services import agent_service, run_store

        agent = await _create_agent_rest(client, headers, ws_id)
        agent_row = await agent_service.get_agent_by_id(db_session, agent["id"])
        return await run_store.create_run(db_session, agent_row, "hello")

    async def test_cancel_run(
        self, client, auth_headers, db_session, test_workspace
    ):
        run = await self._seed_run(
            db_session, client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              cancelRun(workspaceId: "{test_workspace['id']}", id: "{run['id']}") {{
                id status
              }}
            }}""",
            auth_headers,
        )
        assert data["cancelRun"]["id"] == run["id"]
        assert data["cancelRun"]["status"] == "CANCELLED"

    async def test_cancel_run_finished_is_bad_input(
        self, client, auth_headers, db_session, test_workspace
    ):
        from app.services import run_store

        run = await self._seed_run(
            db_session, client, auth_headers, test_workspace["id"]
        )
        run_store.finish_run(db_session, run, "completed", output="done")
        body = await _gql(
            client,
            f"""mutation {{
              cancelRun(workspaceId: "{test_workspace['id']}", id: "{run['id']}") {{
                id
              }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_cancel_run_member_can_cancel(
        self, client, auth_headers, db_session, test_workspace, second_user
    ):
        if is_local_mode():
            pytest.skip("no second user in local mode")
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        run = await self._seed_run(
            db_session, client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              cancelRun(workspaceId: "{test_workspace['id']}", id: "{run['id']}") {{
                id status
              }}
            }}""",
            second_user["auth_headers"],
        )
        assert data["cancelRun"]["status"] == "CANCELLED"

    async def test_continue_run_pending_returns_error(
        self, client, auth_headers, db_session, test_workspace
    ):
        run = await self._seed_run(
            db_session, client, auth_headers, test_workspace["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              continueRun(workspaceId: "{test_workspace['id']}", id: "{run['id']}",
                input: {{decision: "approve"}}) {{
                runId status error
              }}
            }}""",
            auth_headers,
        )
        payload = data["continueRun"]
        assert payload["runId"] == run["id"]
        assert payload["status"] == "pending"
        assert "only paused runs can continue" in (payload["error"] or "")

    async def test_cancel_run_other_workspace_is_not_found(
        self, client, auth_headers, db_session, test_workspace
    ):
        run = await self._seed_run(
            db_session, client, auth_headers, test_workspace["id"]
        )
        other = await _make_workspace(client, auth_headers, "Other WS")
        body = await _gql(
            client,
            f"""mutation {{
              cancelRun(workspaceId: "{other['id']}", id: "{run['id']}") {{
                id
              }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "NOT_FOUND"


class TestAgentExecutionMutations:
    async def _active_agent(self, client, headers, ws_id):
        agent = await _create_agent_rest(client, headers, ws_id)
        await _activate_agent(client, headers, ws_id, agent["id"])
        return agent

    async def _create_execution(
        self, client, headers, ws_id, agent_id, auto_start=False
    ):
        return await _mut(
            client,
            f"""mutation {{
              createAgentExecution(workspaceId: "{ws_id}", agentId: "{agent_id}",
                input: {{sessionId: "exec-s1"}}, autoStart: {str(auto_start).lower()}) {{
                id agentId status sessionId
              }}
            }}""",
            headers,
        )

    async def test_create_agent_execution(
        self, client, auth_headers, test_workspace
    ):
        agent = await self._active_agent(
            client, auth_headers, test_workspace["id"]
        )
        data = await self._create_execution(
            client,
            auth_headers,
            test_workspace["id"],
            agent["id"],
            auto_start=False,
        )
        execution = data["createAgentExecution"]
        assert execution["agentId"] == agent["id"]
        assert execution["status"] == "PENDING"
        assert execution["sessionId"] == "exec-s1"

    async def test_create_agent_execution_draft_agent_is_bad_input(
        self, client, auth_headers, test_workspace
    ):
        agent = await _create_agent_rest(
            client, auth_headers, test_workspace["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              createAgentExecution(workspaceId: "{test_workspace['id']}",
                agentId: "{agent['id']}", autoStart: false) {{
                id
              }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_create_agent_execution_auto_start_runs(
        self, client, auth_headers, test_workspace
    ):
        agent = await self._active_agent(
            client, auth_headers, test_workspace["id"]
        )
        data = await self._create_execution(
            client,
            auth_headers,
            test_workspace["id"],
            agent["id"],
            auto_start=True,
        )
        assert data["createAgentExecution"]["status"] == "RUNNING"

    async def test_start_agent_execution(
        self, client, auth_headers, test_workspace
    ):
        agent = await self._active_agent(
            client, auth_headers, test_workspace["id"]
        )
        created = await self._create_execution(
            client,
            auth_headers,
            test_workspace["id"],
            agent["id"],
            auto_start=False,
        )
        execution_id = created["createAgentExecution"]["id"]
        data = await _mut(
            client,
            f"""mutation {{
              startAgentExecution(workspaceId: "{test_workspace['id']}",
                id: "{execution_id}", autoRun: false) {{
                id status
              }}
            }}""",
            auth_headers,
        )
        assert data["startAgentExecution"]["status"] == "RUNNING"

    async def test_pause_agent_execution(
        self, client, auth_headers, test_workspace
    ):
        agent = await self._active_agent(
            client, auth_headers, test_workspace["id"]
        )
        created = await self._create_execution(
            client,
            auth_headers,
            test_workspace["id"],
            agent["id"],
            auto_start=False,
        )
        execution_id = created["createAgentExecution"]["id"]
        await _mut(
            client,
            f"""mutation {{
              startAgentExecution(workspaceId: "{test_workspace['id']}",
                id: "{execution_id}", autoRun: false) {{ id }}
            }}""",
            auth_headers,
        )
        data = await _mut(
            client,
            f"""mutation {{
              pauseAgentExecution(workspaceId: "{test_workspace['id']}",
                id: "{execution_id}") {{ id status }}
            }}""",
            auth_headers,
        )
        assert data["pauseAgentExecution"]["status"] == "PAUSED"

    async def test_pause_agent_execution_pending_is_bad_input(
        self, client, auth_headers, test_workspace
    ):
        agent = await self._active_agent(
            client, auth_headers, test_workspace["id"]
        )
        created = await self._create_execution(
            client,
            auth_headers,
            test_workspace["id"],
            agent["id"],
            auto_start=False,
        )
        execution_id = created["createAgentExecution"]["id"]
        body = await _gql(
            client,
            f"""mutation {{
              pauseAgentExecution(workspaceId: "{test_workspace['id']}",
                id: "{execution_id}") {{ id }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_resume_agent_execution(
        self, client, auth_headers, test_workspace
    ):
        agent = await self._active_agent(
            client, auth_headers, test_workspace["id"]
        )
        created = await self._create_execution(
            client,
            auth_headers,
            test_workspace["id"],
            agent["id"],
            auto_start=False,
        )
        execution_id = created["createAgentExecution"]["id"]
        ws_id = test_workspace["id"]
        await _mut(
            client,
            f"""mutation {{
              startAgentExecution(workspaceId: "{ws_id}",
                id: "{execution_id}", autoRun: false) {{ id }}
            }}""",
            auth_headers,
        )
        await _mut(
            client,
            f"""mutation {{
              pauseAgentExecution(workspaceId: "{ws_id}",
                id: "{execution_id}") {{ id }}
            }}""",
            auth_headers,
        )
        data = await _mut(
            client,
            f"""mutation {{
              resumeAgentExecution(workspaceId: "{ws_id}",
                id: "{execution_id}", autoRun: false) {{ id status }}
            }}""",
            auth_headers,
        )
        assert data["resumeAgentExecution"]["status"] == "RUNNING"

    async def test_cancel_agent_execution(
        self, client, auth_headers, test_workspace
    ):
        agent = await self._active_agent(
            client, auth_headers, test_workspace["id"]
        )
        created = await self._create_execution(
            client,
            auth_headers,
            test_workspace["id"],
            agent["id"],
            auto_start=False,
        )
        execution_id = created["createAgentExecution"]["id"]
        data = await _mut(
            client,
            f"""mutation {{
              cancelAgentExecution(workspaceId: "{test_workspace['id']}",
                id: "{execution_id}") {{ id status }}
            }}""",
            auth_headers,
        )
        assert data["cancelAgentExecution"]["status"] == "CANCELLED"


class TestMemoryMutations:
    async def _store(
        self, client, headers, ws_id, content, session_id="s1"
    ):
        return await _mut(
            client,
            f"""mutation {{
              storeMemory(workspaceId: "{ws_id}",
                input: {{content: "{content}", sessionId: "{session_id}"}}) {{
                id workspaceId sessionId content memoryType
              }}
            }}""",
            headers,
        )

    async def test_store_memory(self, client, auth_headers, test_workspace):
        data = await self._store(
            client, auth_headers, test_workspace["id"], "prefers tea"
        )
        entry = data["storeMemory"]
        assert entry["content"] == "prefers tea"
        assert entry["workspaceId"] == test_workspace["id"]
        assert entry["sessionId"] == "s1"
        assert entry["memoryType"] == "conversation"

    async def test_store_memory_member_can_store(
        self, client, auth_headers, test_workspace, second_user
    ):
        if is_local_mode():
            pytest.skip("no second user in local mode")
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        data = await self._store(
            client,
            second_user["auth_headers"],
            test_workspace["id"],
            "member note",
        )
        assert data["storeMemory"]["content"] == "member note"

    async def test_clear_session_memory(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        await self._store(client, auth_headers, ws_id, "first", "s1")
        await self._store(client, auth_headers, ws_id, "second", "s1")
        await self._store(client, auth_headers, ws_id, "other", "s2")
        data = await _mut(
            client,
            f"""mutation {{
              clearSessionMemory(workspaceId: "{ws_id}", sessionId: "s1") {{
                success deleted sessionId
              }}
            }}""",
            auth_headers,
        )
        payload = data["clearSessionMemory"]
        assert payload["success"] is True
        assert payload["deleted"] == 2
        assert payload["sessionId"] == "s1"

    async def test_consolidate_memory(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        await self._store(client, auth_headers, ws_id, "to summarize", "s1")
        data = await _mut(
            client,
            f"""mutation {{
              consolidateMemory(workspaceId: "{ws_id}", sessionId: "s1") {{
                success deleted summarized summaryEntryId
              }}
            }}""",
            auth_headers,
        )
        payload = data["consolidateMemory"]
        assert payload["success"] is True
        assert isinstance(payload["deleted"], int)
        assert isinstance(payload["summarized"], int)

    async def test_consolidate_memory_member_is_forbidden(
        self, client, auth_headers, test_workspace, second_user
    ):
        if is_local_mode():
            pytest.skip("no second user in local mode")
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        body = await _gql(
            client,
            f"""mutation {{
              consolidateMemory(workspaceId: "{test_workspace['id']}",
                sessionId: "s1") {{ success }}
            }}""",
            second_user["auth_headers"],
        )
        assert _code(body) == "FORBIDDEN"

    async def test_delete_memory_entry(
        self, client, auth_headers, test_workspace
    ):
        data = await self._store(
            client, auth_headers, test_workspace["id"], "to delete"
        )
        entry_id = data["storeMemory"]["id"]
        data = await _mut(
            client,
            f"""mutation {{
              deleteMemoryEntry(id: "{entry_id}") {{
                success memoryEntry {{ id }}
              }}
            }}""",
            auth_headers,
        )
        assert data["deleteMemoryEntry"]["success"] is True
        assert data["deleteMemoryEntry"]["memoryEntry"]["id"] == entry_id

    async def test_delete_memory_entry_non_member_is_forbidden(
        self, client, auth_headers, test_workspace, second_user
    ):
        if is_local_mode():
            pytest.skip("no second user in local mode")
        data = await self._store(
            client, auth_headers, test_workspace["id"], "private note"
        )
        entry_id = data["storeMemory"]["id"]
        body = await _gql(
            client,
            f"""mutation {{
              deleteMemoryEntry(id: "{entry_id}") {{ success }}
            }}""",
            second_user["auth_headers"],
        )
        assert _code(body) == "FORBIDDEN"


class TestTelemetryMutations:
    async def test_record_telemetry_event(
        self, client, auth_headers, test_workspace
    ):
        data = await _mut(
            client,
            f"""mutation {{
              recordTelemetryEvent(workspaceId: "{test_workspace['id']}",
                input: {{eventName: "run.started", eventType: "run",
                  severity: INFO}}) {{
                id eventName eventType severity
              }}
            }}""",
            auth_headers,
        )
        event = data["recordTelemetryEvent"]
        assert event["eventName"] == "run.started"
        assert event["eventType"] == "run"
        assert event["severity"] == "INFO"

    async def test_record_telemetry_event_member_can_record(
        self, client, auth_headers, test_workspace, second_user
    ):
        if is_local_mode():
            pytest.skip("no second user in local mode")
        await _add_member(
            client, auth_headers, test_workspace["id"], second_user["id"]
        )
        data = await _mut(
            client,
            f"""mutation {{
              recordTelemetryEvent(workspaceId: "{test_workspace['id']}",
                input: {{eventName: "run.finished", eventType: "run"}}) {{
                id eventName
              }}
            }}""",
            second_user["auth_headers"],
        )
        assert data["recordTelemetryEvent"]["eventName"] == "run.finished"


class TestAdminMutations:
    async def test_update_admin_settings(
        self, client, auth_headers, db_session, test_user
    ):
        await _make_superuser(db_session, test_user)
        data = await _mut(
            client,
            """mutation {
              updateAdminSettings(input: {instanceName: "GQL Test Instance"}) {
                settings
              }
            }""",
            auth_headers,
        )
        settings = data["updateAdminSettings"]["settings"]
        assert settings["instance_name"]["value"] == "GQL Test Instance"

    async def test_update_admin_settings_non_superuser_is_forbidden(
        self, client, auth_headers
    ):
        body = await _gql(
            client,
            """mutation {
              updateAdminSettings(input: {instanceName: "Nope"}) {
                settings
              }
            }""",
            auth_headers,
        )
        assert _code(body) == "FORBIDDEN"

    async def test_update_admin_settings_empty_is_bad_input(
        self, client, auth_headers, db_session, test_user
    ):
        await _make_superuser(db_session, test_user)
        body = await _gql(
            client,
            """mutation {
              updateAdminSettings(input: {}) { settings }
            }""",
            auth_headers,
        )
        assert _code(body) == "BAD_USER_INPUT"

    async def test_reset_user_two_factor(
        self, client, auth_headers, db_session, test_user
    ):
        await _make_superuser(db_session, test_user)
        data = await _mut(
            client,
            f"""mutation {{
              resetUserTwoFactor(userId: "{test_user['id']}") {{
                success userId
              }}
            }}""",
            auth_headers,
        )
        assert data["resetUserTwoFactor"]["success"] is True
        assert data["resetUserTwoFactor"]["userId"] == test_user["id"]

    async def test_reset_user_two_factor_non_superuser_is_forbidden(
        self, client, auth_headers, second_user
    ):
        if is_local_mode():
            pytest.skip("no second user in local mode")
        body = await _gql(
            client,
            f"""mutation {{
              resetUserTwoFactor(userId: "{second_user['id']}") {{ success }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "FORBIDDEN"

    async def test_update_storage_settings(
        self, client, auth_headers, db_session, test_user
    ):
        await _make_superuser(db_session, test_user)
        data = await _mut(
            client,
            """mutation {
              updateStorageSettings(input: {bucket: "gql-test-bucket"}) {
                provider bucket secretConfigured
              }
            }""",
            auth_headers,
        )
        settings = data["updateStorageSettings"]
        assert settings["provider"] == "local"
        assert settings["bucket"] == "gql-test-bucket"

    async def test_update_storage_settings_non_superuser_is_forbidden(
        self, client, auth_headers
    ):
        body = await _gql(
            client,
            """mutation {
              updateStorageSettings(input: {provider: "local"}) { provider }
            }""",
            auth_headers,
        )
        assert _code(body) == "FORBIDDEN"

    async def test_test_storage_settings(
        self, client, auth_headers, db_session, test_user
    ):
        await _make_superuser(db_session, test_user)
        data = await _mut(
            client,
            """mutation {
              testStorageSettings { ok backend detail }
            }""",
            auth_headers,
        )
        result = data["testStorageSettings"]
        assert result["ok"] is True
        assert result["backend"] == "local"


class TestUserMutations:
    async def test_update_user_self(self, client, auth_headers, test_user):
        data = await _mut(
            client,
            f"""mutation {{
              updateUser(id: "{test_user['id']}",
                input: {{fullName: "Renamed User"}}) {{
                id fullName
              }}
            }}""",
            auth_headers,
        )
        assert data["updateUser"]["id"] == test_user["id"]
        assert data["updateUser"]["fullName"] == "Renamed User"

    async def test_update_user_other_as_non_superuser_is_forbidden(
        self, client, auth_headers, second_user
    ):
        if is_local_mode():
            pytest.skip("no second user in local mode")
        body = await _gql(
            client,
            f"""mutation {{
              updateUser(id: "{second_user['id']}",
                input: {{fullName: "Hacked"}}) {{ id }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "FORBIDDEN"

    async def test_update_user_other_as_superuser(
        self, client, auth_headers, db_session, test_user, second_user
    ):
        if is_local_mode():
            pytest.skip("no second user in local mode")
        await _make_superuser(db_session, test_user)
        data = await _mut(
            client,
            f"""mutation {{
              updateUser(id: "{second_user['id']}",
                input: {{fullName: "Super Renamed"}}) {{
                id fullName
              }}
            }}""",
            auth_headers,
        )
        assert data["updateUser"]["fullName"] == "Super Renamed"

    async def test_delete_user_superuser(
        self, client, auth_headers, db_session, test_user, second_user
    ):
        if is_local_mode():
            pytest.skip("no second user in local mode")
        await _make_superuser(db_session, test_user)
        data = await _mut(
            client,
            f"""mutation {{
              deleteUser(id: "{second_user['id']}") {{
                success userId
              }}
            }}""",
            auth_headers,
        )
        assert data["deleteUser"]["success"] is True
        assert data["deleteUser"]["userId"] == second_user["id"]

    async def test_delete_user_non_superuser_is_forbidden(
        self, client, auth_headers, second_user
    ):
        if is_local_mode():
            pytest.skip("no second user in local mode")
        body = await _gql(
            client,
            f"""mutation {{
              deleteUser(id: "{second_user['id']}") {{ success }}
            }}""",
            auth_headers,
        )
        assert _code(body) == "FORBIDDEN"

    async def test_delete_current_user(self, client, auth_headers, test_user):
        # One-call deletion is disabled: it needs reauth, typed
        # confirmation and a grace period via REST. GraphQL must not
        # be a bypass around that gate.
        body = await _gql(
            client,
            """mutation {
              deleteCurrentUser { success userId }
            }""",
            auth_headers,
        )
        assert _code(body) == "FORBIDDEN"
