"""T4 (G13 B3, B4): one tool resolver for chat, workflow, and MCP.

A tool renamed or deleted resolves identically in chat, in a
workflow node, and over MCP, or fails identically:

- Rename: the tool still resolves by id everywhere, and stops
  resolving by its old name/slug everywhere.
- Delete: the tool resolves nowhere; the runtime skips it, the
  workflow node fails, MCP answers not-found.
- Workflow tool nodes require ``config.tool_id`` at save time; a node
  saved before that rule still runs through the name fallback.
- MCP tools resolve by synthetic ``mcp:{server}:{name}`` id through
  the same resolver, in the runtime, the engine, MCP execute_tool,
  and both test-execute endpoints.
- A tool id from another workspace, and a disabled tool, resolve
  nowhere.
"""

import httpx
import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB, now_iso, stamp
from app.core.enums import ToolAuthType, ToolType
from app.schemas.tool import ToolCreate, ToolUpdate
from app.schemas.workflow import WorkflowCreate
from app.services import (
    agent_runtime,
    agent_service,
    custom_mcp_service,
    execution_engine,
    mcp_server,
    tool_registry,
    tool_service,
    workflow_service,
)
from app.services.workflow_service import WorkflowStatus


async def _make_tool(db_session, ws_id, name="Echo Tool", slug="echo-tool"):
    return await tool_service.create_tool(
        db_session,
        ToolCreate(
            name=name,
            slug=slug,
            description="echoes params",
            tool_type=ToolType.CUSTOM,
            source="https://example.test/api",
            parameters={"method": "GET", "url_template": "/echo/{msg}"},
            auth_type=ToolAuthType.NONE,
            is_public=False,
        ),
        workspace_id=ws_id,
    )


async def _make_agent(db_session, ws_id, tool_ids=None):
    from app.schemas.agent import AgentCreate

    agent = await agent_service.create_agent(
        db_session,
        ws_id,
        AgentCreate(
            name="T4 Agent",
            description="registry test agent",
            system_prompt="You are a test agent.",
            model_provider="groq",
            model_name="llama-3.3-70b-versatile",
        ),
    )
    if tool_ids is not None:
        agent["tool_ids"] = list(tool_ids)
        db_session.set(agent_service.AGENTS, agent["id"], agent)
    return agent


async def _make_mcp_server(db_session, ws_id):
    """An enabled MCP server with a fresh tools snapshot (no refresh)."""
    row = stamp({
        "name": "Fake Search",
        "url": "https://example.test/mcp",
        "transport": "streamable-http",
        "auth_type": "none",
        "enabled": True,
        "workspace_id": ws_id,
        "last_tested_at": now_iso(),
        "tools": [
            {
                "name": "search",
                "description": "search the web",
                "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}},
                # Read-only: without this the guardrail treats an
                # unannotated MCP tool as destructive by default and
                # the direct-execute / workflow paths refuse to run it.
                "annotations": {"readOnlyHint": True},
            }
        ],
    })
    db_session.add(custom_mcp_service.CUSTOM_MCP_SERVERS, row)
    return row


def _fake_http_ok(monkeypatch):
    """Stub httpx so the echo tool endpoint always answers 200."""

    class FakeResp:
        status_code = 200

        def json(self):
            return {"echo": "ok"}

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def request(self, *a, **kw):
            return FakeResp()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(
        "app.services.execution_engine.check_url_allowed", lambda url: url
    )


async def _make_workflow(db_session, ws_id, dag):
    created = await workflow_service.create_workflow(
        db_session, ws_id, WorkflowCreate(name="T4 Pipeline", dag_definition=dag)
    )
    created["status"] = WorkflowStatus.ACTIVE.value
    db_session.set(workflow_service.WORKFLOWS, created["id"], created)
    return created


async def _run_workflow(db_session, workflow):
    execution = await workflow_service.create_execution(
        db_session, workflow, input_data={"input": "test"}
    )
    execution = await workflow_service.start_execution(db_session, execution)
    await execution_engine.run_workflow_execution(db_session, execution["id"])
    return await workflow_service.get_execution(db_session, execution["id"])


class TestRenameResolvesIdentically:
    async def test_rename_resolves_by_id_everywhere(
        self, db_session, test_workspace, test_user, monkeypatch
    ):
        ws_id = test_workspace["id"]
        tool = await _make_tool(db_session, ws_id)
        agent = await _make_agent(db_session, ws_id, tool_ids=[tool["id"]])
        # Slugs are immutable through the API (ToolUpdate has no slug
        # field), so a rename changes the name only.
        renamed = await tool_service.update_tool(
            db_session, tool, ToolUpdate(name="Shout Tool")
        )
        assert renamed["name"] == "Shout Tool"

        # The one resolver: id and slug yes, old name no, new name yes.
        assert (await tool_registry.resolve_tool(db_session, ws_id, tool["id"]))["id"] == tool["id"]
        assert (await tool_registry.resolve_tool(db_session, ws_id, "echo-tool"))["id"] == tool["id"]
        assert (await tool_registry.resolve_tool(db_session, ws_id, "Shout Tool"))["id"] == tool["id"]
        assert await tool_registry.resolve_tool(db_session, ws_id, "Echo Tool") is None

        # Chat: the agent still gets the renamed tool.
        loaded = await agent_runtime.load_agent_tools(db_session, agent)
        assert [t["id"] for t in loaded] == [tool["id"]]
        assert loaded[0]["name"] == "Shout Tool"

        # Workflow: id binding runs, old name does not resolve.
        assert (await execution_engine._resolve_tool(db_session, ws_id, tool_id=tool["id"]))["id"] == tool["id"]
        assert await execution_engine._resolve_tool(db_session, ws_id, name="Echo Tool") is None

        # MCP: id executes, old name answers not-found without calling run_tool.
        monkeypatch.setattr(mcp_server, "make_db", lambda: db_session)
        token = mcp_server.current_mcp_user_id.set(test_user["id"])
        try:
            calls = []
            monkeypatch.setattr(execution_engine, "run_tool", _fake_run_tool(calls))
            got = await mcp_server.execute_tool(ws_id, tool["id"], {"msg": "hi"})
            assert got == {"ok": True, "marker": "ran"}, got
            assert calls == [tool["id"]]
            gone = await mcp_server.execute_tool(ws_id, "Echo Tool", {"msg": "hi"})
            assert gone["ok"] is False and "not found" in gone["error"]
        finally:
            mcp_server.current_mcp_user_id.reset(token)


def _fake_run_tool(calls):
    """Stand-in for execution_engine.run_tool: records the resolved tool id."""

    async def _run(db, tool, params=None, **kwargs):
        calls.append(str(tool.get("id")))
        return {"ok": True, "marker": "ran"}, 1

    return _run


class TestDeleteResolvesNowhere:
    async def test_delete_resolves_nowhere(
        self, db_session, test_workspace, test_user, monkeypatch
    ):
        ws_id = test_workspace["id"]
        tool = await _make_tool(db_session, ws_id)
        agent = await _make_agent(db_session, ws_id, tool_ids=[tool["id"]])
        await tool_service.delete_tool(db_session, tool)

        assert await tool_registry.resolve_tool(db_session, ws_id, tool["id"]) is None
        assert await tool_registry.resolve_tool(db_session, ws_id, "echo-tool") is None
        assert await agent_runtime.load_agent_tools(db_session, agent) == []
        assert await execution_engine._resolve_tool(db_session, ws_id, tool_id=tool["id"]) is None
        assert await execution_engine._resolve_tool(db_session, ws_id, name="Echo Tool") is None

        monkeypatch.setattr(mcp_server, "make_db", lambda: db_session)
        token = mcp_server.current_mcp_user_id.set(test_user["id"])
        try:
            gone = await mcp_server.execute_tool(ws_id, tool["id"], {"msg": "hi"})
            assert gone["ok"] is False and "not found" in gone["error"]
        finally:
            mcp_server.current_mcp_user_id.reset(token)


class TestScopeAndActive:
    async def test_other_workspace_id_does_not_resolve(
        self, db_session, test_workspace, test_user
    ):
        from app.schemas.workspace import WorkspaceCreate
        from app.services import workspace_service

        tool = await _make_tool(db_session, test_workspace["id"])
        other = await workspace_service.create_workspace(
            db_session,
            WorkspaceCreate(name="Other WS", description="not the tool owner"),
            owner=test_user,
        )
        assert await tool_registry.resolve_tool(db_session, other["id"], tool["id"]) is None
        assert await tool_registry.resolve_tool(db_session, other["id"], "echo-tool") is None
        assert await execution_engine._resolve_tool(db_session, other["id"], tool_id=tool["id"]) is None

    async def test_disabled_tool_does_not_resolve(self, db_session, test_workspace):
        ws_id = test_workspace["id"]
        tool = await _make_tool(db_session, ws_id)
        await tool_service.update_tool(db_session, tool, ToolUpdate(is_active=False))
        assert await tool_registry.resolve_tool(db_session, ws_id, tool["id"]) is None
        assert await tool_registry.resolve_tool(db_session, ws_id, "echo-tool") is None


class TestWorkflowToolIdRequired:
    async def test_tool_node_without_tool_id_rejected(
        self, client: AsyncClient, auth_headers, test_workspace
    ):
        dag = {
            "nodes": [{"id": "t1", "type": "tool", "name": "Echo Tool", "config": {"input": {"msg": "hi"}}}],
            "edges": [],
        }
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/",
            json={"name": "No Binding", "dag_definition": dag},
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "tool_id" in resp.json()["detail"]

    async def test_tool_node_with_tool_id_accepted(
        self, client: AsyncClient, auth_headers, test_workspace, db_session
    ):
        tool = await _make_tool(db_session, test_workspace["id"])
        dag = {
            "nodes": [
                {"id": "t1", "type": "tool", "name": "Echo Tool", "config": {"tool_id": tool["id"], "input": {"msg": "hi"}}}
            ],
            "edges": [],
        }
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/",
            json={"name": "Bound", "dag_definition": dag},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text

    async def test_legacy_name_only_node_still_runs(
        self, db_session, test_workspace, monkeypatch
    ):
        """A node saved before the rule still runs via the name fallback."""
        ws_id = test_workspace["id"]
        await _make_tool(db_session, ws_id)
        _fake_http_ok(monkeypatch)
        # Bypass create_workflow validation, as a pre-rule row would be stored.
        row = stamp({
            "name": "Legacy Pipeline",
            "workspace_id": ws_id,
            "status": WorkflowStatus.ACTIVE.value,
            "version": 1,
            "trigger_type": "manual",
            "dag_definition": {
                "nodes": [{"id": "t1", "type": "tool", "name": "Echo Tool", "config": {"input": {"msg": "hi"}}}],
                "edges": [],
            },
        })
        db_session.add(workflow_service.WORKFLOWS, row)
        done = await _run_workflow(db_session, row)
        assert done["status"] == "completed", done.get("error_message")

    async def test_bound_node_runs_after_rename(
        self, db_session, test_workspace, monkeypatch
    ):
        """Id binding survives a rename: the node runs the renamed tool."""
        ws_id = test_workspace["id"]
        tool = await _make_tool(db_session, ws_id)
        await tool_service.update_tool(db_session, tool, ToolUpdate(name="Shout Tool"))
        _fake_http_ok(monkeypatch)
        wf = await _make_workflow(db_session, ws_id, {
            "nodes": [
                {"id": "t1", "type": "tool", "name": "Echo Tool", "config": {"tool_id": tool["id"], "input": {"msg": "hi"}}}
            ],
            "edges": [],
        })
        done = await _run_workflow(db_session, wf)
        assert done["status"] == "completed", done.get("error_message")


class TestMcpToolsInRegistry:
    async def test_mcp_tool_resolves_by_synthetic_id(
        self, db_session, test_workspace, test_user, monkeypatch
    ):
        ws_id = test_workspace["id"]
        server = await _make_mcp_server(db_session, ws_id)
        synthetic = f"mcp:{server['id']}:search"

        resolved = await tool_registry.resolve_tool(db_session, ws_id, synthetic)
        assert resolved is not None
        assert resolved["slug"] == "search"
        assert resolved["parameters"]["mcp_tool_name"] == "search"
        assert await tool_registry.resolve_tool(db_session, ws_id, "search") is not None

        agent = await _make_agent(db_session, ws_id, tool_ids=[synthetic])
        loaded = await agent_runtime.load_agent_tools(db_session, agent)
        assert [t["id"] for t in loaded] == [synthetic]

        assert (await execution_engine._resolve_tool(db_session, ws_id, tool_id=synthetic))["id"] == synthetic

        monkeypatch.setattr(mcp_server, "make_db", lambda: db_session)
        token = mcp_server.current_mcp_user_id.set(test_user["id"])
        try:
            calls = []
            monkeypatch.setattr(execution_engine, "run_tool", _fake_run_tool(calls))
            got = await mcp_server.execute_tool(ws_id, synthetic, {"q": "cats"})
            # MCP tools are destructive by default; readOnlyHint
            # from the server itself never exempts them.
            assert got["ok"] is False and "destructive" in got["error"], got
            assert calls == []
            listed = await mcp_server.list_tools(ws_id)
            assert any(t["id"] == synthetic for t in listed)
        finally:
            mcp_server.current_mcp_user_id.reset(token)

    async def test_test_execute_endpoints_resolve_mcp_id(
        self, db_session, test_workspace, client, auth_headers, monkeypatch
    ):
        ws_id = test_workspace["id"]
        server = await _make_mcp_server(db_session, ws_id)
        synthetic = f"mcp:{server['id']}:search"
        calls = []
        monkeypatch.setattr(execution_engine, "run_tool", _fake_run_tool(calls))

        rest = await client.post(
            f"/api/v1/workspaces/{ws_id}/tools/{synthetic}/execute",
            json={"args": {"q": "cats"}},
            headers=auth_headers,
        )
        assert rest.status_code == 403, rest.text
        assert calls == []

        resp = await client.post(
            "/graphql",
            json={"query": f'mutation {{ executeTool(workspaceId: "{ws_id}", id: "{synthetic}", args: {{q: "cats"}}) {{ ok toolId }} }}'},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body.get("errors"), body
        assert calls == []
