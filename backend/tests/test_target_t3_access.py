"""T3 (G3, G4, G13 B5): one access check, scopes enforced, MCP fallback.

- A workspace is refused identically from every REST router, from
  GraphQL, and from MCP tools.
- API key scopes cap the key, never the user, on the external
  GraphQL surface (keys never authenticate on internal REST): a key
  without ``write`` is FORBIDDEN on a write, a key without ``read``
  is FORBIDDEN on a read, and a superuser-owned key is still capped
  by its scopes. JWT callers are never scope-checked.
- The MCP middleware tries the shared token first, then falls back to
  ``agos_`` verification, whether or not the shared secret is set.
- Guest rules are unchanged: guests read the demo workspace and
  nothing else, and cannot run or mutate.
"""

import pytest

import app.main as main_module
from app.core.config import settings
from app.core.db import FirestoreDB


async def _make_key(client, auth_headers, scopes):
    """Create a key through the API and return (full_key, response)."""
    resp = await client.post(
        "/api/v1/api-keys/",
        json={"name": "t3-key", "scopes": scopes},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["scopes"] == ",".join(scopes), data
    return data["full_key"], data


async def _gql(client, query, headers):
    resp = await client.post("/graphql", json={"query": query}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _agents_query(ws_id):
    return f'{{ agents(workspaceId: "{ws_id}") {{ totalCount }} }}'


def _create_agent_mutation(ws_id, name):
    return (
        "mutation { createAgent(workspaceId: \"%s\", input: "
        '{name: "%s", modelProvider: "openai", modelName: "gpt-4o-mini"}) '
        "{ id } }" % (ws_id, name)
    )


async def _make_superuser(db_session, test_user):
    from app.services import auth_service

    user = db_session.get_first(auth_service.USERS, "email", test_user["email"])
    assert user is not None
    user["is_superuser"] = True
    db_session.set(auth_service.USERS, user["id"], user)


async def _demo_workspace_id(client):
    resp = await client.get("/api/v1/demo/workspace")
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


class TestWorkspaceRefusedEverywhere:
    async def test_rest_routers_refuse_non_member(
        self, client, auth_headers, test_workspace, second_user
    ):
        ws_id = test_workspace["id"]
        other = second_user["auth_headers"]
        for path in (
            f"/api/v1/workspaces/{ws_id}/agents",
            f"/api/v1/workspaces/{ws_id}/workflows",
            f"/api/v1/workspaces/{ws_id}/tools",
            f"/api/v1/workspaces/{ws_id}/prompts",
            f"/api/v1/workspaces/{ws_id}/artifacts",
            f"/api/v1/workspaces/{ws_id}/budget",
            f"/api/v1/workspaces/{ws_id}/events",
        ):
            resp = await client.get(path, headers=other)
            assert resp.status_code == 403, f"{path}: {resp.status_code} {resp.text}"

    async def test_rest_writes_refuse_non_member(
        self, client, auth_headers, test_workspace, second_user
    ):
        ws_id = test_workspace["id"]
        other = second_user["auth_headers"]
        create = await client.post(
            f"/api/v1/workspaces/{ws_id}/agents",
            json={"name": "Nope"},
            headers=other,
        )
        assert create.status_code == 403, create.text
        run = await client.post(
            f"/api/v1/workspaces/{ws_id}/agents/00000000-0000-0000-0000-000000000000/runs",
            json={"input": "hi"},
            headers=other,
        )
        assert run.status_code == 403, run.text

    async def test_graphql_refuses_non_member(
        self, client, auth_headers, test_workspace, second_user
    ):
        ws_id = test_workspace["id"]
        resp = await client.post(
            "/graphql",
            json={"query": f'{{ workspace(id: "{ws_id}") {{ id name }} }}'},
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "FORBIDDEN"

    async def test_mcp_tools_refuse_non_member(
        self, db_session, test_workspace, second_user, monkeypatch
    ):
        from app.services import mcp_server

        monkeypatch.setattr(mcp_server, "make_db", lambda: db_session)
        ws_id = test_workspace["id"]
        token = mcp_server.current_mcp_user_id.set(second_user["id"])
        try:
            with pytest.raises(ValueError, match="no access"):
                await mcp_server.list_agents(ws_id)
            with pytest.raises(ValueError, match="no access"):
                await mcp_server.memory_search(ws_id, "hello")
            assert all(
                str(w["id"]) != ws_id for w in await mcp_server.list_workspaces()
            )
        finally:
            mcp_server.current_mcp_user_id.reset(token)


class TestApiKeyScopes:
    async def test_read_only_key_reads_but_cannot_write(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        full_key, _ = await _make_key(client, auth_headers, ["read"])
        headers = {"X-API-Key": full_key}

        read = await _gql(client, _agents_query(ws_id), headers)
        assert "errors" not in read, read

        write = await _gql(client, _create_agent_mutation(ws_id, "Nope"), headers)
        assert write.get("errors"), write

        # A read-only key cannot mint itself a better key either.
        mint = await _gql(
            client,
            'mutation { createApiKey(input: {name: "escalate", '
            'scopes: ["read", "write", "admin"]}) { apiKey { id } } }',
            headers,
        )
        assert mint.get("errors"), mint

    async def test_scope_less_key_cannot_read(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        full_key, _ = await _make_key(client, auth_headers, [])
        headers = {"X-API-Key": full_key}

        read = await _gql(client, _agents_query(ws_id), headers)
        assert read.get("errors"), read
        write = await _gql(client, _create_agent_mutation(ws_id, "Nope"), headers)
        assert write.get("errors"), write

    async def test_write_key_implies_read_and_can_write(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        full_key, _ = await _make_key(client, auth_headers, ["write"])
        headers = {"X-API-Key": full_key}

        read = await _gql(client, _agents_query(ws_id), headers)
        assert "errors" not in read, read
        write = await _gql(client, _create_agent_mutation(ws_id, "Writer"), headers)
        assert "errors" not in write, write
        assert write["data"]["createAgent"]["id"]

    async def test_superuser_owned_key_still_capped(
        self, client, auth_headers, test_workspace, test_user, db_session
    ):
        ws_id = test_workspace["id"]
        await _make_superuser(db_session, test_user)
        full_key, _ = await _make_key(client, auth_headers, ["read"])
        headers = {"X-API-Key": full_key}

        read = await _gql(client, _agents_query(ws_id), headers)
        assert "errors" not in read, read
        write = await _gql(client, _create_agent_mutation(ws_id, "Nope"), headers)
        assert write.get("errors"), write

    async def test_jwt_caller_is_never_scope_checked(
        self, client, auth_headers, test_workspace
    ):
        # The same write a read-only key cannot do works fine over the
        # owner's JWT: scopes cap the key, never the user.
        ws_id = test_workspace["id"]
        write = await client.post(
            f"/api/v1/workspaces/{ws_id}/agents",
            json={"name": "JwtWriter"},
            headers=auth_headers,
        )
        assert write.status_code == 201, write.text

    async def test_unknown_scope_rejected_at_creation(self, client, auth_headers):
        resp = await client.post(
            "/api/v1/api-keys/",
            json={"name": "bad", "scopes": ["fly"]},
            headers=auth_headers,
        )
        assert resp.status_code == 422, resp.text

    async def test_mcp_tool_scope_caps_run(
        self, db_session, test_workspace, test_user, client, auth_headers, monkeypatch
    ):
        from app.services import mcp_server

        full_key, _ = await _make_key(client, auth_headers, ["read"])
        from app.services import api_key_service

        record = api_key_service.verify_api_key(db_session, full_key)
        assert record is not None
        monkeypatch.setattr(mcp_server, "make_db", lambda: db_session)
        user_token = mcp_server.current_mcp_user_id.set(test_user["id"])
        scope_token = mcp_server.current_mcp_key_scopes.set(record)
        try:
            # Read tools work with a read-only key.
            assert await mcp_server.list_agents(test_workspace["id"]) == []
            # Running needs write: refused without ever starting a run.
            result = await mcp_server.run_agent(
                test_workspace["id"], "anything", "hello"
            )
            assert result["ok"] is False
            assert "no access" in result["error"]
        finally:
            mcp_server.current_mcp_user_id.reset(user_token)
            mcp_server.current_mcp_key_scopes.reset(scope_token)


INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


async def _run_middleware(monkeypatch, firestore_client, token):
    """Drive the real MCP auth middleware with a fake inner app.

    Returns (passed_through, status). A TestClient cannot be used
    here: the mounted MCP server's session manager starts once per
    process, so a second TestClient context in the same run 500s
    ("Task group is not initialized") no matter what token is sent.
    The mount itself is already proven by test_mcp_server_mount.py;
    this harness proves the auth decision, which is the new behaviour.
    """
    monkeypatch.setattr(
        main_module, "make_db", lambda: FirestoreDB(client=firestore_client)
    )
    called = {}

    async def fake_app(scope, receive, send):
        called["hit"] = True
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    wrapped = main_module._mcp_auth_middleware(fake_app)
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    headers = [(b"accept", b"application/json")]
    if token is not None:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/mcp/",
        "headers": headers,
        "query_string": b"",
    }
    await wrapped(scope, receive, send)
    status = next(
        (m["status"] for m in messages if m["type"] == "http.response.start"),
        None,
    )
    return called.get("hit", False), status


class TestMcpAuthFallback:
    async def test_shared_token_accepted(
        self, monkeypatch, firestore_client, client, auth_headers
    ):
        monkeypatch.setattr(settings, "MCP_ACCESS_TOKEN", "shared-secret")
        passed, status = await _run_middleware(
            monkeypatch, firestore_client, "shared-secret"
        )
        assert passed is True
        assert status == 200

    async def test_wrong_shared_token_falls_back_to_valid_key(
        self, monkeypatch, firestore_client, client, auth_headers
    ):
        monkeypatch.setattr(settings, "MCP_ACCESS_TOKEN", "shared-secret")
        full_key, _ = await _make_key(client, auth_headers, ["read", "write", "admin"])
        passed, status = await _run_middleware(monkeypatch, firestore_client, full_key)
        assert passed is True
        assert status == 200

    async def test_key_accepted_with_no_shared_token_set(
        self, monkeypatch, firestore_client, client, auth_headers
    ):
        monkeypatch.setattr(settings, "MCP_ACCESS_TOKEN", "")
        full_key, _ = await _make_key(client, auth_headers, ["read", "write", "admin"])
        passed, status = await _run_middleware(monkeypatch, firestore_client, full_key)
        assert passed is True
        assert status == 200

    async def test_garbage_token_rejected(
        self, monkeypatch, firestore_client, client, auth_headers
    ):
        monkeypatch.setattr(settings, "MCP_ACCESS_TOKEN", "shared-secret")
        passed, status = await _run_middleware(monkeypatch, firestore_client, "garbage")
        assert passed is False
        assert status == 401
        passed, status = await _run_middleware(monkeypatch, firestore_client, None)
        assert passed is False
        assert status == 401

    async def test_wrong_shared_token_and_bad_key_rejected(
        self, monkeypatch, firestore_client, client, auth_headers
    ):
        monkeypatch.setattr(settings, "MCP_ACCESS_TOKEN", "shared-secret")
        passed, status = await _run_middleware(
            monkeypatch, firestore_client, "agos_0000_bad"
        )
        assert passed is False
        assert status == 401


class TestGuestRulesUnchanged:
    async def test_guest_reads_demo_and_nothing_else(self, client, test_workspace):
        demo_id = await _demo_workspace_id(client)
        agents = await client.get(f"/api/v1/workspaces/{demo_id}/agents")
        assert agents.status_code == 200, agents.text
        other = await client.get(f"/api/v1/workspaces/{test_workspace['id']}/agents")
        assert other.status_code == 403, other.text

    async def test_guest_cannot_run_or_mutate(self, client):
        demo_id = await _demo_workspace_id(client)
        run = await client.post(
            f"/api/v1/workspaces/{demo_id}/agents/00000000-0000-0000-0000-000000000000/runs",
            json={"input": "hi"},
        )
        assert run.status_code == 401, run.text
        create = await client.post(
            f"/api/v1/workspaces/{demo_id}/agents", json={"name": "Nope"}
        )
        assert create.status_code == 401, create.text
        secrets = await client.get(f"/api/v1/workspaces/{demo_id}/secrets")
        assert secrets.status_code == 401, secrets.text
