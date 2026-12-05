"""MCP server mount tests - the /mcp endpoint really serves MCP clients.

Regression coverage for the mount bugs fixed with #40:
1. The MCPServer app has its own lifespan (session_manager.run()), but
   FastAPI's custom lifespan replaced the router lifespan that would have
   run it, so every /mcp request 500d with "Task group is not initialized".
2. The Streamable HTTP route lives at /mcp inside the mounted app, so
   mounting at /mcp served it at /mcp/mcp. streamable_http_path="/"
   puts it at /mcp, and a small middleware rewrites bare /mcp (Starlette
   mounts only match /mcp/*).
3. The tools opened FirestoreDB() directly, so in local mode they failed
   with "FIREBASE_PROJECT_ID is not set" instead of using SQLite.

Runs the REAL lifespan via TestClient (ASGITransport never runs it).
Base URL is 127.0.0.1: the MCP transport security only allows localhost
hosts, and TestClient's default testserver host is rejected.
"""

import json

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.core.config import settings

TOKEN = "test-mcp-token"
HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "Authorization": f"Bearer {TOKEN}",
}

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


def _sse_payloads(resp):
    """Yield the JSON payloads of an SSE response body."""
    out = []
    for line in resp.text.splitlines():
        if line.startswith("data:"):
            out.append(json.loads(line[5:].strip()))
    return out


@pytest.fixture
def mcp_client(monkeypatch):
    """TestClient with a shared MCP token and SQLite storage enabled."""
    monkeypatch.setattr(settings, "MCP_ACCESS_TOKEN", TOKEN)
    monkeypatch.setattr(settings, "STORAGE_BACKEND", "sqlite")
    monkeypatch.setattr(main_module, "_warm_certs_sync", lambda: None)
    monkeypatch.setattr(main_module, "_reap_sync", lambda: None)
    return TestClient(main_module.app, base_url="http://127.0.0.1:8000")


def test_mcp_initialize_lists_tools_and_calls_one(mcp_client):
    with mcp_client as client:
        # A browser GET gets the 200 landing page, not a bare 401.
        resp = client.get("/mcp", headers={"Accept": "text/html"})
        assert resp.status_code == 200
        assert "AgentOS MCP Server" in resp.text
        assert "Settings" in resp.text and "API Keys" in resp.text
        # The config snippet points at this deployment, not a hardcoded host.
        assert "http://127.0.0.1:8000/mcp" in resp.text
        assert "herokuapp.com" not in resp.text

        # A machine GET gets a 405 JSON-RPC error per the MCP spec.
        resp = client.get("/mcp", headers={"Accept": "application/json"})
        assert resp.status_code == 405
        assert resp.headers["allow"] == "POST, OPTIONS"
        assert resp.json()["error"]["code"] == -32600

        # POST without auth still 401s, with an actionable message.
        resp = client.post("/mcp", json=INIT, headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        })
        assert resp.status_code == 401
        assert "Settings > API Keys" in resp.json()["detail"]
        assert resp.headers.get("www-authenticate") == "Bearer"

        # No token -> 401, never reaches the MCP app.
        resp = client.post("/mcp", json=INIT, headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        })
        assert resp.status_code == 401

        # Initialize handshake.
        resp = client.post("/mcp", json=INIT, headers=HEADERS)
        assert resp.status_code == 200
        session_id = resp.headers.get("mcp-session-id")
        assert session_id
        init = _sse_payloads(resp)
        assert init[0]["result"]["serverInfo"]["name"] == "agentos"

        headers = {**HEADERS, "Mcp-Session-Id": session_id}
        resp = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=headers)
        assert resp.status_code == 202

        # Tools list: the 8 documented tools.
        resp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, headers=headers)
        assert resp.status_code == 200
        tools = [t["name"] for t in _sse_payloads(resp)[0]["result"]["tools"]]
        assert tools == [
            "list_workspaces", "list_agents", "run_agent", "list_tools",
            "execute_tool", "chat", "memory_search", "memory_store",
        ]

        # A real tool call works (empty SQLite store, no error).
        resp = client.post("/mcp", json={
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "list_workspaces", "arguments": {}},
        }, headers=headers)
        assert resp.status_code == 200
        result = _sse_payloads(resp)[0]["result"]
        assert result["isError"] is False
        assert result["structuredContent"] == {"result": []}


def test_mcp_landing_page_uses_forwarded_proto(mcp_client):
    """Behind a proxy the landing page shows the public https URL, not
    the plain-http URL the app itself sees."""
    with mcp_client as client:
        resp = client.get("/mcp", headers={
            "Accept": "text/html",
            "X-Forwarded-Proto": "https",
        })
        assert resp.status_code == 200
        assert "https://127.0.0.1:8000/mcp" in resp.text
        assert "http://127.0.0.1:8000/mcp" not in resp.text
        assert "herokuapp.com" not in resp.text


def test_mcp_tools_rest_lists_live_server_tools(mcp_client):
    """GET /api/v1/mcp/tools reads the live server object, so the API
    Keys guide renders the real tool list without hardcoding it."""
    with mcp_client as client:
        resp = client.get("/api/v1/mcp/tools")
        assert resp.status_code == 200
        tools = resp.json()
        names = [t["name"] for t in tools]
        assert names == [
            "list_workspaces", "list_agents", "run_agent", "list_tools",
            "execute_tool", "chat", "memory_search", "memory_store",
        ]
        # Every tool carries a description - the guide renders it.
        assert all(t["description"] for t in tools)
