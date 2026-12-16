"""Create-tool flow tests (PR 1): an HTTP tool authored from the UI shape,
an MCP-server tool bound as a first-class workspace row, edit + enable /
disable, and the interconnection test that matters: create an HTTP tool,
bind it to an agent, run the agent, assert the tool was called and the
result came back in the trace.

Everything runs against the in-memory FakeFirestore with stubbed HTTP
clients; no real LLM or network call is made.
"""

import json

import httpx
import pytest

from app.core.db import FirestoreDB
from app.core.enums import AgentStatus, ToolAuthType, ToolType
from app.schemas.agent import AgentCreate
from app.schemas.secret import SecretCreate
from app.schemas.tool import ToolCreate, ToolUpdate
from app.schemas.workspace import WorkspaceCreate
from app.services import (
    agent_runtime,
    agent_service,
    custom_mcp_service,
    execution_engine,
    run_store,
    secret_service,
    tool_service,
    workspace_service,
)

# ─── Fake HTTP client (records what the executor sends) ─────────────


class _FakeHTTPResp:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text or ""

    def json(self):
        if self._payload is None:
            raise ValueError("no JSON body")
        return self._payload


class FakeHTTPClient:
    """httpx.AsyncClient stand-in: records requests, answers canned JSON."""

    calls: list = []

    def __init__(self, *args, **kwargs):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def request(self, method, url, **kwargs):
        self.calls.append({
            "method": method,
            "url": url,
            "headers": dict(kwargs.get("headers") or {}),
            "json": kwargs.get("json"),
            "params": kwargs.get("params"),
        })
        FakeHTTPClient.calls.append(self.calls[-1])
        return _FakeHTTPResp(200, {"echo": url, "method": method})

    async def get(self, url, **kwargs):
        return await self.request("GET", url, **kwargs)

    async def post(self, url, **kwargs):
        return await self.request("POST", url, **kwargs)


@pytest.fixture(autouse=True)
def _reset_fake_calls():
    FakeHTTPClient.calls = []


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Create Tool WS", description="create-tool tests"),
        owner=test_user,
    )


def _http_tool_create(**overrides):
    data = {
        "name": "Echo Tool",
        "slug": "echo-tool",
        "description": "Echoes the word back.",
        "tool_type": ToolType.HTTP,
        "source": "https://api.example.com",
        "schema_definition": {
            "type": "object",
            "properties": {"word": {"type": "string", "description": "Word to echo"}},
            "required": ["word"],
        },
        "parameters": {
            "url_template": "/echo/{word}",
            "method": "GET",
            "headers": {"X-Tenant": "acme"},
            "timeout_seconds": 30,
        },
        "auth_type": ToolAuthType.NONE,
    }
    data.update(overrides)
    return ToolCreate(**data)


# ─── API: create an HTTP tool ────────────────────────────────────────


class TestCreateHttpToolAPI:
    async def test_create_http_tool_returns_201(self, client, auth_headers, test_workspace):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/tools",
            json={
                "name": "Echo Tool",
                "slug": "echo-tool",
                "description": "Echoes the word back.",
                "tool_type": "http",
                "source": "https://api.example.com",
                "schema_definition": {
                    "type": "object",
                    "properties": {"word": {"type": "string"}},
                    "required": ["word"],
                },
                "parameters": {
                    "url_template": "/echo/{word}",
                    "method": "GET",
                    "headers": {"X-Tenant": "acme"},
                    "timeout_seconds": 30,
                },
                "auth_type": "none",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["tool_type"] == "http"
        assert data["source"] == "https://api.example.com"
        assert data["parameters"]["url_template"] == "/echo/{word}"
        assert data["parameters"]["headers"] == {"X-Tenant": "acme"}
        assert data["schema_definition"]["required"] == ["word"]

    async def test_create_invalid_schema_400(self, client, auth_headers, test_workspace):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/tools",
            json={
                "name": "Bad Schema Tool",
                "tool_type": "http",
                "source": "https://api.example.com",
                "schema_definition": {
                    "type": "object",
                    "properties": {"word": {"type": "not-a-type"}},
                },
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400

    async def test_create_duplicate_slug_409(self, client, auth_headers, test_workspace):
        payload = {
            "name": "Echo Tool",
            "slug": "echo-tool",
            "tool_type": "http",
            "source": "https://api.example.com",
        }
        r1 = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/tools", json=payload, headers=auth_headers
        )
        assert r1.status_code == 201
        r2 = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/tools", json=payload, headers=auth_headers
        )
        assert r2.status_code == 409

    async def test_update_source_via_patch(self, client, auth_headers, test_workspace):
        tool = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/tools",
                json={
                    "name": "Echo Tool",
                    "tool_type": "http",
                    "source": "https://api.example.com",
                },
                headers=auth_headers,
            )
        ).json()
        resp = await client.patch(
            f"/api/v1/tools/{tool['id']}",
            json={"source": "https://api2.example.com"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["source"] == "https://api2.example.com"


# ─── Enable / disable ───────────────────────────────────────────────


class TestToggleActive:
    async def test_disabled_tool_hidden_then_shown_with_flag(self, db_session, ws):
        tool = await tool_service.create_tool(db_session, _http_tool_create(), workspace_id=ws["id"])
        await tool_service.update_tool(db_session, tool, ToolUpdate(is_active=False))
        rows, _ = await tool_service.list_workspace_tools(db_session, ws["id"])
        assert all(str(r["id"]) != str(tool["id"]) for r in rows)
        rows, _ = await tool_service.list_workspace_tools(db_session, ws["id"], include_inactive=True)
        assert any(str(r["id"]) == str(tool["id"]) for r in rows)

    async def test_disabled_tool_hidden_from_agent_run(self, db_session, ws):
        tool = await tool_service.create_tool(db_session, _http_tool_create(), workspace_id=ws["id"])
        agent = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(
                name="Bound Agent",
                description="",
                system_prompt="x",
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
                tool_ids=[tool["id"]],
            ),
        )
        await tool_service.update_tool(db_session, tool, ToolUpdate(is_active=False))
        tools = await agent_runtime.load_agent_tools(db_session, agent)
        assert all(str(t["id"]) != str(tool["id"]) for t in tools)


# ─── HTTP execution ─────────────────────────────────────────────────


class TestHttpExecution:
    async def test_url_template_fills_and_headers_sent(self, db_session, ws, monkeypatch):
        monkeypatch.setattr(httpx, "AsyncClient", FakeHTTPClient)
        monkeypatch.setattr(
            "app.services.execution_engine.check_url_allowed", lambda url: url
        )
        tool = await tool_service.create_tool(db_session, _http_tool_create(), workspace_id=ws["id"])
        out, _attempts = await execution_engine.run_tool(
            db_session, tool, params={"word": "hello"}, workspace_id=str(ws["id"])
        )
        assert out["ok"] is True
        assert out["data"]["echo"] == "https://api.example.com/echo/hello?word=hello"
        call = FakeHTTPClient.calls[-1]
        assert call["method"] == "GET"
        assert call["headers"]["X-Tenant"] == "acme"

    async def test_baked_in_query_params_survive_get(self, db_session, ws, monkeypatch):
        """Open-Meteo regression (launch-squad issue 8): a tool whose
        source URL carries baked-in query params lost them on every
        GET, because httpx replaces a URL's own query string with the
        `params` argument. The Open-Meteo tool's source URL ends in
        `current=temperature_2m,...`, the test run passed latitude /
        longitude as `params`, httpx dropped `current`, and the API
        answered with metadata only, so the test result showed no
        `current` object and no temperature / humidity / wind. The
        fake upstream below answers like the real API: it returns
        `current` only when the request URL actually carries the
        `current` param. A real httpx client (MockTransport) is used
        on purpose: the FakeHTTPClient above records url and params
        separately and never applies httpx's replacement, which is
        exactly how this bug slipped past the other tests.
        """
        captured = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            if "current=" in str(request.url):
                return httpx.Response(200, json={
                    "latitude": 52.52, "longitude": 13.41, "elevation": 38,
                    "timezone": "GMT",
                    "current": {
                        "temperature_2m": 21.5,
                        "relative_humidity_2m": 60,
                        "wind_speed_10m": 12.3,
                    },
                })
            return httpx.Response(200, json={
                "latitude": 52.52, "longitude": 13.41,
                "elevation": 38, "timezone": "GMT",
            })

        transport = httpx.MockTransport(handler)
        real_client = httpx.AsyncClient
        monkeypatch.setattr(
            httpx, "AsyncClient",
            lambda *args, **kwargs: real_client(transport=transport),
        )
        monkeypatch.setattr(
            "app.services.execution_engine.check_url_allowed", lambda url: url
        )
        tool = await tool_service.create_tool(
            db_session,
            _http_tool_create(
                source=(
                    "https://api.open-meteo.com/v1/forecast"
                    "?latitude={latitude}&longitude={longitude}"
                    "&current=temperature_2m,relative_humidity_2m,wind_speed_10m"
                ),
                parameters={"method": "GET"},
            ),
            workspace_id=ws["id"],
        )
        out, _attempts = await execution_engine.run_tool(
            db_session, tool,
            params={"latitude": 52.52, "longitude": 13.41},
            workspace_id=str(ws["id"]),
        )
        assert out["ok"] is True
        assert "current=temperature_2m" in captured["url"]
        assert out["data"]["current"]["temperature_2m"] == 21.5
        assert out["data"]["current"]["relative_humidity_2m"] == 60
        assert out["data"]["current"]["wind_speed_10m"] == 12.3

    async def test_bearer_secret_ref_resolved_at_call_time(self, db_session, ws, monkeypatch):
        monkeypatch.setattr(httpx, "AsyncClient", FakeHTTPClient)
        monkeypatch.setattr(
            "app.services.execution_engine.check_url_allowed", lambda url: url
        )
        await secret_service.create_secret(
            db_session, str(ws["id"]), SecretCreate(name="API Key", slug="my_api_key", value="sekrit")
        )
        tool = await tool_service.create_tool(
            db_session,
            _http_tool_create(
                auth_type=ToolAuthType.BEARER,
                auth_config={"token": "{{secrets.my_api_key}}"},
            ),
            workspace_id=ws["id"],
        )
        out, _attempts = await execution_engine.run_tool(
            db_session, tool, params={"word": "hi"}, workspace_id=str(ws["id"])
        )
        assert out["ok"] is True
        call = FakeHTTPClient.calls[-1]
        assert call["headers"]["Authorization"] == "Bearer sekrit"

    async def test_header_secret_ref_resolved(self, db_session, ws, monkeypatch):
        monkeypatch.setattr(httpx, "AsyncClient", FakeHTTPClient)
        monkeypatch.setattr(
            "app.services.execution_engine.check_url_allowed", lambda url: url
        )
        await secret_service.create_secret(
            db_session, str(ws["id"]), SecretCreate(name="Tenant", slug="tenant_key", value="t-123")
        )
        tool = await tool_service.create_tool(
            db_session,
            _http_tool_create(
                parameters={
                    "url_template": "/echo/{word}",
                    "method": "GET",
                    "headers": {"X-Tenant-Key": "{{secrets.tenant_key}}"},
                },
            ),
            workspace_id=ws["id"],
        )
        out, _attempts = await execution_engine.run_tool(
            db_session, tool, params={"word": "hi"}, workspace_id=str(ws["id"])
        )
        assert out["ok"] is True
        assert FakeHTTPClient.calls[-1]["headers"]["X-Tenant-Key"] == "t-123"

    async def test_private_ip_blocked_by_ssrf_guard(self, db_session, ws, monkeypatch):
        monkeypatch.setattr(httpx, "AsyncClient", FakeHTTPClient)
        tool = await tool_service.create_tool(
            db_session,
            _http_tool_create(source="http://127.0.0.1:9000", parameters={"url_template": "/echo/{word}", "method": "GET"}),
            workspace_id=ws["id"],
        )
        out, _attempts = await execution_engine.run_tool(
            db_session, tool, params={"word": "hi"}, workspace_id=str(ws["id"])
        )
        assert out["ok"] is False
        assert "SSRF" in out["error"]
        assert FakeHTTPClient.calls == []


# ─── MCP server tool as a first-class row ───────────────────────────


class TestMcpToolBinding:
    async def test_mcp_row_routes_through_mcp_client(self, db_session, ws, monkeypatch):
        calls = []

        async def fake_call(db, workspace_id, server_id, tool_name, args):
            calls.append((server_id, tool_name, args))
            return {"ok": True, "data": {"result": "mcp-ok"}}

        monkeypatch.setattr(custom_mcp_service, "call_custom_mcp_tool", fake_call)
        tool = await tool_service.create_tool(
            db_session,
            ToolCreate(
                name="Remote Search",
                slug="remote-search",
                description="Search on the remote server.",
                tool_type=ToolType.MCP,
                source="mcp:Fake Server",
                schema_definition={
                    "type": "object",
                    "properties": {"q": {"type": "string"}},
                    "required": ["q"],
                },
                parameters={
                    "mcp_server_id": "server-1",
                    "mcp_tool_name": "search",
                    "mcp_server_name": "Fake Server",
                },
            ),
            workspace_id=ws["id"],
        )
        out, _attempts = await execution_engine.run_tool(
            db_session, tool, params={"q": "hello"}, workspace_id=str(ws["id"])
        )
        assert out["ok"] is True
        assert out["data"]["result"] == "mcp-ok"
        assert calls == [("server-1", "search", {"q": "hello"})]


# ─── Interconnection: HTTP tool inside an agent run ─────────────────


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


class TestHttpToolInAgentRun:
    async def test_create_bind_run_tool_called(self, db_session, ws, monkeypatch):
        monkeypatch.setattr(httpx, "AsyncClient", FakeHTTPClient)
        monkeypatch.setattr(
            "app.services.execution_engine.check_url_allowed", lambda url: url
        )
        tool = await tool_service.create_tool(db_session, _http_tool_create(), workspace_id=ws["id"])
        agent = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(
                name="Echo Agent",
                description="",
                system_prompt="You are a test agent. Use the echo tool.",
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
                temperature=0.2,
                max_tokens=256,
                tool_ids=[tool["id"]],
            ),
        )
        agent["status"] = AgentStatus.ACTIVE.value
        db_session.set(agent_service.AGENTS, agent["id"], agent)

        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append(request)
            if len(calls) == 1:
                return _raw_response(tool_calls=[_tool_call("echo-tool", {"word": "hello"})])
            return _raw_response(content="The echo said hello.")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        result = await agent_runtime.run_agent(db_session, agent, "Echo hello for me.")

        assert result["status"] == "completed"
        assert result["output"] == "The echo said hello."
        assert len(result["tool_calls"]) == 1
        assert result["tool_calls"][0]["tool"] == "echo-tool"
        assert result["tool_calls"][0]["ok"] is True
        # The HTTP call really went out with the filled URL. The
        # call-time arg rides in the query string (see the baked-in
        # query-params test above), so the URL carries ?word=hello.
        assert FakeHTTPClient.calls[-1]["url"] == "https://93.184.216.34/echo/hello?word=hello"
        assert FakeHTTPClient.calls[-1]["headers"]["Host"] == "api.example.com"

        steps = await run_store.list_steps(db_session, result["run_id"])
        tool_steps = [s for s in steps if s["kind"] == "tool"]
        assert len(tool_steps) == 1
        assert tool_steps[0]["tool_name"] == "echo-tool"
        assert tool_steps[0]["tool_args"] == {"word": "hello"}
