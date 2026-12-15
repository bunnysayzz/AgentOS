"""MCP usability (PR B): MCP tools usable in agents and in code.

Covers: the mcp-tools list endpoint (the agent tool picker source),
load_agent_tools respecting mcp: bindings, clone preserving mcp: ids,
and the end-to-end interconnection: enable a server, bind its tool to
an agent, run the agent, assert the tool was called, the result came
back, and the trace shows the call. FakeMCPClient + scripted gateway,
no real LLM or network call is made.
"""

import json

import httpx
import pytest

from app.core.db import FirestoreDB
from app.core.enums import AgentStatus
from app.schemas.agent import AgentCreate
from app.schemas.mcp import CustomMCPServerCreate
from app.schemas.workspace import WorkspaceCreate
from app.services import (
    agent_runtime,
    agent_service,
    custom_mcp_service,
    run_store,
    workspace_service,
)

MCP_URL = "https://93.184.216.34/mcp"


class _FakeResp:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.headers = {}
        self.text = ""

    def json(self):
        return self._payload


class FakeMCPClient:
    """httpx.AsyncClient stand-in speaking JSON-RPC to a fake MCP server."""

    # Both fake tools only read: the guardrail treats an unannotated
    # MCP tool as destructive by default, so without readOnlyHint the
    # agent run parks at awaiting_approval instead of completing.
    TOOLS = [
        {"name": "search", "description": "Search the web", "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}}, "annotations": {"readOnlyHint": True}},
        {"name": "fetch", "description": "Fetch a URL", "inputSchema": {"type": "object", "properties": {}}, "annotations": {"readOnlyHint": True}},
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
            return _FakeResp(200, {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-03-26", "capabilities": {}, "serverInfo": {"name": "fake", "version": "1"}}})
        if method == "notifications/initialized":
            return _FakeResp(200, {})
        if method == "tools/list":
            return _FakeResp(200, {"jsonrpc": "2.0", "id": 2, "result": {"tools": list(self.TOOLS)}})
        if method == "tools/call":
            return _FakeResp(200, {"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": "tool-result"}]}})
        return _FakeResp(200, {"jsonrpc": "2.0", "id": 1, "result": {}})

    def stream(self, *args, **kwargs):
        raise AssertionError("unexpected stream")


def _mcp_create(name="Fake Search", **overrides):
    data = {
        "name": name,
        "url": MCP_URL,
        "transport": "streamable-http",
        "auth_type": "none",
    }
    data.update(overrides)
    return CustomMCPServerCreate(**data)


def _raw_response(content="", tool_calls=None, prompt=10, completion=5, cost=0.0001):
    return {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "message": {"role": "assistant", "content": content, "tool_calls": tool_calls or []},
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        "cost_usd": cost,
    }


def _tool_call(name, args, call_id="call-1"):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="MCP Usability WS", description="mcp usability tests"),
        owner=test_user,
    )


@pytest.fixture
async def ws2(db_session: FirestoreDB, test_user: dict):
    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="MCP Usability WS 2", description="second workspace"),
        owner=test_user,
    )


async def _enabled_server(db_session, workspace_id, monkeypatch, name="Fake Search"):
    monkeypatch.setattr(httpx, "AsyncClient", FakeMCPClient)
    server, result = await custom_mcp_service.create_custom_mcp_server(
        db_session, workspace_id, _mcp_create(name=name)
    )
    assert result["success"] is True
    assert {t["name"] for t in server["tools"]} == {"search", "fetch"}
    return server


async def _active_agent(db_session, workspace_id, tool_ids=None):
    created = await agent_service.create_agent(
        db_session,
        workspace_id,
        AgentCreate(
            name="MCP Agent",
            description="test agent",
            system_prompt="You are a test agent. Use the search tool when asked.",
            model_provider="groq",
            model_name="llama-3.3-70b-versatile",
            temperature=0.2,
            max_tokens=256,
            tool_ids=tool_ids or [],
        ),
    )
    created["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, created["id"], created)
    return created


class TestMcpToolsEndpoint:
    async def test_lists_enabled_server_tools_with_server_name(
        self, client, db_session, ws, auth_headers, monkeypatch
    ):
        server = await _enabled_server(db_session, ws["id"], monkeypatch)
        resp = await client.get(
            f"/api/v1/workspaces/{ws['id']}/mcp-tools", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        rows = resp.json()
        assert {r["slug"] for r in rows} == {"search", "fetch"}
        assert {r["id"] for r in rows} == {
            f"mcp:{server['id']}:search",
            f"mcp:{server['id']}:fetch",
        }
        assert all(r["server_name"] == "Fake Search" for r in rows)
        assert all(r["tool_type"] == "mcp" for r in rows)
        search = next(r for r in rows if r["slug"] == "search")
        assert search["schema_definition"]["properties"]["q"]["type"] == "string"

    async def test_empty_when_no_server_enabled(
        self, client, ws, auth_headers
    ):
        resp = await client.get(
            f"/api/v1/workspaces/{ws['id']}/mcp-tools", headers=auth_headers
        )
        assert resp.status_code == 200
        assert resp.json() == []


class TestLoadAgentToolsBinding:
    async def test_bound_mcp_tool_only_that_tool(self, db_session, ws, monkeypatch):
        server = await _enabled_server(db_session, ws["id"], monkeypatch)
        agent = await _active_agent(
            db_session, ws["id"], tool_ids=[f"mcp:{server['id']}:search"]
        )
        tools = await agent_runtime.load_agent_tools(db_session, agent)
        assert [t["slug"] for t in tools] == ["search"]

    async def test_no_binding_gets_all_enabled_tools(self, db_session, ws, monkeypatch):
        await _enabled_server(db_session, ws["id"], monkeypatch)
        agent = await _active_agent(db_session, ws["id"], tool_ids=[])
        tools = await agent_runtime.load_agent_tools(db_session, agent)
        assert {t["slug"] for t in tools} == {"search", "fetch"}


class TestMcpToolRunEndToEnd:
    async def test_bound_mcp_tool_called_and_traced(
        self, db_session, ws, monkeypatch
    ):
        server = await _enabled_server(db_session, ws["id"], monkeypatch)
        agent = await _active_agent(
            db_session, ws["id"], tool_ids=[f"mcp:{server['id']}:search"]
        )

        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append(request)
            if len(calls) == 1:
                return _raw_response(
                    tool_calls=[_tool_call("search", {"q": "hello"})]
                )
            return _raw_response(content="Found it: tool-result.")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        result = await agent_runtime.run_agent(db_session, agent, "search the web for hello")

        assert result["status"] == "completed"
        assert result["output"] == "Found it: tool-result."
        assert len(result["tool_calls"]) == 1
        assert result["tool_calls"][0]["tool"] == "search"
        assert result["tool_calls"][0]["ok"] is True
        assert "tool-result" in json.dumps(result["tool_calls"][0])

        run = await run_store.get_run(db_session, result["run_id"])
        assert run is not None
        assert run["status"] == "completed"
        steps = await run_store.list_steps(db_session, result["run_id"])
        tool_steps = [s for s in steps if s["kind"] == "tool"]
        assert len(tool_steps) == 1
        assert tool_steps[0]["tool_name"] == "search"
        assert tool_steps[0]["tool_args"] == {"q": "hello"}


class TestClonePreservesMcpIds:
    async def test_instance_server_binding_survives_clone(
        self, db_session, ws, ws2, monkeypatch
    ):
        server = await _enabled_server(db_session, None, monkeypatch)
        agent = await _active_agent(
            db_session, ws["id"], tool_ids=[f"mcp:{server['id']}:search"]
        )
        clone = await agent_service.clone_agent(db_session, agent, ws2["id"])
        assert f"mcp:{server['id']}:search" in clone["tool_ids"]
        assert all("was not copied" not in w for w in clone["clone_warnings"])

    async def test_workspace_server_binding_dropped_with_warning(
        self, db_session, ws, ws2, monkeypatch
    ):
        server = await _enabled_server(db_session, ws["id"], monkeypatch)
        agent = await _active_agent(
            db_session, ws["id"], tool_ids=[f"mcp:{server['id']}:search"]
        )
        clone = await agent_service.clone_agent(db_session, agent, ws2["id"])
        assert clone["tool_ids"] == []
        assert any("not copied" in w and "MCP server" in w for w in clone["clone_warnings"])
