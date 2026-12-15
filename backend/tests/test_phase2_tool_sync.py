"""Phase 2 tool sync tests: one tool registry, fresh resolution at run
start, retry + circuit breaker, native Anthropic/Google tool calling,
outbound MCP workspace scoping, tool execute endpoint, provider
validation, DB-backed marketplace, refresh diff.

Covers the plan items T-3, T-4, T-5, T-6, T-10, T-11, T-22, T-24, T-25
and T-29. Everything runs against the in-memory FakeFirestore with
stubbed HTTP clients; no real LLM or network call is made.
"""

import httpx
import pytest

from app.core.db import FirestoreDB
from app.core.enums import AgentStatus, ToolAuthType, ToolType
from app.schemas.agent import AgentCreate
from app.schemas.mcp import ChatCompletionRequest, ChatMessage, CustomMCPServerCreate
from app.schemas.tool import ToolCreate, ToolUpdate
from app.schemas.workspace import WorkspaceCreate
from app.services import (
    agent_runtime,
    agent_service,
    circuit_breaker,
    custom_mcp_service,
    execution_engine,
    mcp_server,
    mcp_service,
    tool_service,
    workspace_service,
)
from app.services.agent_runtime import ToolUnavailableError
from app.services.agent_service import AgentError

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
    # direct-execute endpoint and workflow tool nodes refuse / park
    # these calls instead of running them.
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


class PagingFakeMCPClient(FakeMCPClient):
    """tools/list returns one tool per page with a nextCursor (T-24)."""

    async def post(self, url, **kwargs):
        body = kwargs.get("json") or {}
        if body.get("method") == "tools/list":
            cursor = (body.get("params") or {}).get("cursor")
            if cursor is None:
                return _FakeResp(200, {"jsonrpc": "2.0", "id": 2, "result": {"tools": [self.TOOLS[0]], "nextCursor": "page-2"}})
            return _FakeResp(200, {"jsonrpc": "2.0", "id": 2, "result": {"tools": [self.TOOLS[1]]}})
        return await super().post(url, **kwargs)


class FailingMCPClient:
    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, **kwargs):
        raise httpx.ConnectError("boom")

    async def post(self, url, **kwargs):
        raise httpx.ConnectError("boom")


def _mcp_create(**overrides):
    data = {
        "name": "Fake Search",
        "url": MCP_URL,
        "transport": "streamable-http",
        "auth_type": "none",
    }
    data.update(overrides)
    return CustomMCPServerCreate(**data)


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Phase2 WS", description="phase 2 tests"),
        owner=test_user,
    )


@pytest.fixture
async def calculator(db_session: FirestoreDB, ws: dict):
    return await tool_service.create_tool(
        db_session,
        ToolCreate(
            name="Calculator",
            slug="calculator",
            description="Evaluate an arithmetic expression.",
            tool_type=ToolType.BUILTIN,
            source="builtin",
            schema_definition={
                "type": "object",
                "properties": {"expression": {"type": "string"}},
                "required": ["expression"],
            },
            auth_type=ToolAuthType.NONE,
            is_public=False,
        ),
        workspace_id=ws["id"],
    )


def _http_tool_kwargs(**overrides):
    data = {
        "name": "Echo Tool",
        "slug": "echo-tool",
        "description": "echoes params",
        "tool_type": ToolType.CUSTOM,
        "source": "https://93.184.216.34/api",
        "parameters": {
            "method": "GET",
            "url_template": "/echo/{msg}",
            "retry_config": {"max_retries": 1, "backoff_seconds": 0.01, "max_backoff_seconds": 0.05},
        },
        "auth_type": ToolAuthType.NONE,
        "is_public": False,
    }
    data.update(overrides)
    return data


# ─── T-24: refresh diff + cursor paging ────────────────────────


class TestRefreshAndPaging:
    async def test_tools_list_pagination_follows_cursor(
        self, db_session: FirestoreDB, ws: dict, monkeypatch
    ):
        monkeypatch.setattr(httpx, "AsyncClient", PagingFakeMCPClient)
        server, result = await custom_mcp_service.create_custom_mcp_server(
            db_session, ws["id"], _mcp_create()
        )
        assert result["success"] is True
        assert server["tool_count"] == 2
        assert {t["name"] for t in server["tools"]} == {"search", "fetch"}

    async def test_refresh_diff_adds_and_removes_tools(
        self, db_session: FirestoreDB, ws: dict, monkeypatch
    ):
        monkeypatch.setattr(httpx, "AsyncClient", FakeMCPClient)
        server, _ = await custom_mcp_service.create_custom_mcp_server(
            db_session, ws["id"], _mcp_create()
        )

        class ChangedClient(FakeMCPClient):
            TOOLS = [
                {"name": "search", "description": "Search the web", "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}}},
                {"name": "summarize", "description": "Summarize text", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
            ]

        monkeypatch.setattr(httpx, "AsyncClient", ChangedClient)
        diff = await custom_mcp_service.refresh_server_tools(db_session, server, force=True)
        assert diff["added"] == ["summarize"]
        assert diff["removed"] == ["fetch"]
        assert diff["changed"] == []
        fresh = await custom_mcp_service.get_custom_mcp_server(db_session, server["id"])
        assert {t["name"] for t in fresh["tools"]} == {"search", "summarize"}

    async def test_refresh_failure_keeps_old_snapshot(
        self, db_session: FirestoreDB, ws: dict, monkeypatch
    ):
        monkeypatch.setattr(httpx, "AsyncClient", FakeMCPClient)
        server, _ = await custom_mcp_service.create_custom_mcp_server(
            db_session, ws["id"], _mcp_create()
        )
        monkeypatch.setattr(httpx, "AsyncClient", FailingMCPClient)
        diff = await custom_mcp_service.refresh_server_tools(db_session, server, force=True)
        assert diff["error"]
        fresh = await custom_mcp_service.get_custom_mcp_server(db_session, server["id"])
        assert fresh["tool_count"] == 2
        assert {t["name"] for t in fresh["tools"]} == {"search", "fetch"}


# ─── T-10: dead server isolation + bound-tool fail-fast ────────


class TestDeadServerIsolation:
    async def test_dead_server_isolated_but_named(
        self, db_session: FirestoreDB, ws: dict, monkeypatch
    ):
        monkeypatch.setattr(httpx, "AsyncClient", FailingMCPClient)
        server, result = await custom_mcp_service.create_custom_mcp_server(
            db_session, ws["id"], _mcp_create()
        )
        assert result["success"] is False
        tools, unavailable = await custom_mcp_service.list_enabled_mcp_tools(
            db_session, ws["id"]
        )
        assert tools == []
        assert len(unavailable) == 1
        assert unavailable[0]["server_name"] == "Fake Search"

    async def test_bound_tool_on_dead_server_fails_fast(
        self, db_session: FirestoreDB, ws: dict, monkeypatch
    ):
        monkeypatch.setattr(httpx, "AsyncClient", FailingMCPClient)
        server, _ = await custom_mcp_service.create_custom_mcp_server(
            db_session, ws["id"], _mcp_create()
        )
        agent = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(
                name="Bound Agent",
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
                tool_ids=[f"mcp:{server['id']}:search"],
            ),
        )
        with pytest.raises(ToolUnavailableError, match="Fake Search"):
            await agent_runtime.load_agent_tools(db_session, agent)


# ─── T-3: workflow tool node calling an MCP synthetic tool ─────


class TestWorkflowMcpToolNode:
    async def test_workflow_tool_node_calls_mcp_tool(
        self, db_session: FirestoreDB, ws: dict, monkeypatch
    ):
        from app.core.enums import WorkflowStatus
        from app.schemas.workflow import WorkflowCreate
        from app.services import workflow_service

        monkeypatch.setattr(httpx, "AsyncClient", FakeMCPClient)
        server, _ = await custom_mcp_service.create_custom_mcp_server(
            db_session, ws["id"], _mcp_create()
        )
        workflow = await workflow_service.create_workflow(
            db_session,
            ws["id"],
            WorkflowCreate(
                name="MCP Pipeline",
                description="tool node bound to a synthetic MCP tool id",
                trigger_type="manual",
                dag_definition={
                    "nodes": [
                        {
                            "id": "t1",
                            "type": "tool",
                            "name": "search",
                            "config": {
                                "tool_id": f"mcp:{server['id']}:search",
                                "input": {"q": "cats"},
                            },
                        },
                    ],
                    "edges": [],
                },
            ),
        )
        workflow["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, workflow["id"], workflow)
        execution = await workflow_service.create_execution(
            db_session, workflow, input_data={}, triggered_by="tester"
        )
        execution = await workflow_service.start_execution(db_session, execution)
        await execution_engine.run_workflow_execution(db_session, execution["id"])
        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == "completed"
        assert done["output_data"]["results"]["t1"]["data"]["content"][0]["text"] == "tool-result"


# ─── T-4/T-6: outbound MCP workspace scoping ──────────────────


class TestOutboundMcpScoping:
    async def test_non_member_gets_nothing(
        self, db_session: FirestoreDB, ws: dict, test_user: dict, monkeypatch
    ):
        monkeypatch.setattr(mcp_server, "make_db", lambda: db_session)
        token = mcp_server.current_mcp_user_id.set("some-other-user")
        try:
            assert await mcp_server.list_workspaces() == []
            with pytest.raises(ValueError, match="no access"):
                await mcp_server.list_agents(ws["id"])
            result = await mcp_server.execute_tool(ws["id"], "calculator", {})
            assert result["ok"] is False
            assert "no access" in (result["error"] or "")
        finally:
            mcp_server.current_mcp_user_id.reset(token)

    async def test_member_sees_mcp_tools(
        self, db_session: FirestoreDB, ws: dict, test_user: dict, monkeypatch
    ):
        monkeypatch.setattr(mcp_server, "make_db", lambda: db_session)
        monkeypatch.setattr(httpx, "AsyncClient", FakeMCPClient)
        server, _ = await custom_mcp_service.create_custom_mcp_server(
            db_session, ws["id"], _mcp_create()
        )
        token = mcp_server.current_mcp_user_id.set(test_user["id"])
        try:
            tools = await mcp_server.list_tools(ws["id"])
            ids = {t["id"] for t in tools}
            assert f"mcp:{server['id']}:search" in ids
            assert f"mcp:{server['id']}:fetch" in ids
        finally:
            mcp_server.current_mcp_user_id.reset(token)


# ─── T-5: tool execute endpoint ───────────────────────────────


class TestToolExecuteEndpoint:
    async def test_execute_builtin_returns_envelope(
        self, client, auth_headers, db_session, ws, calculator
    ):
        resp = await client.post(
            f"/api/v1/workspaces/{ws['id']}/tools/{calculator['id']}/execute",
            json={"args": {"expression": "2+2"}},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["ok"] is True
        assert body["result"]["data"]["result"] == 4
        assert body["attempts"] == 1
        assert body["tool_id"] == calculator["id"]
        assert body["duration_ms"] >= 0

    async def test_execute_bad_args_is_400(
        self, client, auth_headers, db_session, ws, calculator
    ):
        resp = await client.post(
            f"/api/v1/workspaces/{ws['id']}/tools/{calculator['id']}/execute",
            json={"args": {}},
            headers=auth_headers,
        )
        assert resp.status_code == 400

    async def test_execute_unknown_tool_is_404(self, client, auth_headers, ws):
        resp = await client.post(
            f"/api/v1/workspaces/{ws['id']}/tools/nope/execute",
            json={"args": {}},
            headers=auth_headers,
        )
        assert resp.status_code == 404

    async def test_execute_mcp_synthetic_tool(
        self, client, auth_headers, db_session, ws, monkeypatch
    ):
        monkeypatch.setattr(httpx, "AsyncClient", FakeMCPClient)
        server, _ = await custom_mcp_service.create_custom_mcp_server(
            db_session, ws["id"], _mcp_create()
        )
        resp = await client.post(
            f"/api/v1/workspaces/{ws['id']}/tools/mcp:{server['id']}:search/execute",
            json={"args": {"q": "cats"}},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["ok"] is True
        assert body["result"]["data"]["content"][0]["text"] == "tool-result"


# ─── T-11: retry + circuit breaker ────────────────────────────


class TestRetryAndBreaker:
    async def _http_tool(self, db_session, ws, **overrides):
        kwargs = _http_tool_kwargs(**overrides)
        return await tool_service.create_tool(
            db_session, ToolCreate(**kwargs), workspace_id=ws["id"]
        )

    async def test_transient_failure_retried_once(
        self, db_session: FirestoreDB, ws: dict, monkeypatch
    ):
        tool = await self._http_tool(db_session, ws)

        class FlakyClient:
            calls = 0

            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def request(self, *a, **kw):
                FlakyClient.calls += 1
                if FlakyClient.calls == 1:
                    return _FakeResp(500, {"error": "boom"})
                return _FakeResp(200, {"echo": "ok"})

        monkeypatch.setattr(httpx, "AsyncClient", FlakyClient)
        monkeypatch.setattr(
            "app.services.execution_engine.check_url_allowed", lambda url: url
        )
        result, attempts = await execution_engine.run_tool(
            db_session, tool, {"msg": "hi"}
        )
        assert result["ok"] is True
        assert attempts == 2

    async def test_breaker_opens_after_three_failures(
        self, db_session: FirestoreDB, ws: dict, monkeypatch
    ):
        tool = await self._http_tool(db_session, ws)

        class DeadClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def request(self, *a, **kw):
                return _FakeResp(500, {"error": "boom"})

        monkeypatch.setattr(httpx, "AsyncClient", DeadClient)
        monkeypatch.setattr(
            "app.services.execution_engine.check_url_allowed", lambda url: url
        )
        for _ in range(3):
            result, attempts = await execution_engine.run_tool(
                db_session, tool, {"msg": "hi"}
            )
            assert result["ok"] is False
            assert attempts == 2
        result, attempts = await execution_engine.run_tool(
            db_session, tool, {"msg": "hi"}
        )
        assert result["ok"] is False
        assert attempts == 0
        assert "circuit open" in (result["error"] or "")

    def test_breaker_half_opens_after_cooldown(self):
        import time as _time

        circuit_breaker.reset_breaker("t1")
        for _ in range(3):
            circuit_breaker.record_failure("t1")
        assert circuit_breaker.check_breaker("t1")
        circuit_breaker._breakers["t1"]["opened_at"] = _time.monotonic() - 61
        assert circuit_breaker.check_breaker("t1") is None
        assert circuit_breaker._breakers["t1"]["state"] == "half-open"


# ─── T-11b: the workflow path gets the same retry ─────────────
#
# Before B2 the workflow tool node called run_tool directly and
# skipped the retry policy and the breaker, so the same flaky tool
# succeeded from chat and failed from a workflow. This test pins
# the workflow path to the same behaviour: a transient 500 is
# retried and the workflow completes.


class TestWorkflowToolRetries:
    async def test_workflow_tool_node_retries_transient_failure(
        self, db_session: FirestoreDB, ws: dict, monkeypatch
    ):
        from app.core.enums import WorkflowStatus
        from app.schemas.workflow import WorkflowCreate
        from app.services import workflow_service

        tool = await tool_service.create_tool(
            db_session, ToolCreate(**_http_tool_kwargs()), workspace_id=ws["id"]
        )

        class FlakyClient:
            calls = 0

            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def request(self, *a, **kw):
                FlakyClient.calls += 1
                if FlakyClient.calls == 1:
                    return _FakeResp(500, {"error": "boom"})
                return _FakeResp(200, {"echo": "ok"})

        monkeypatch.setattr(httpx, "AsyncClient", FlakyClient)
        monkeypatch.setattr(
            "app.services.execution_engine.check_url_allowed", lambda url: url
        )
        workflow = await workflow_service.create_workflow(
            db_session,
            ws["id"],
            WorkflowCreate(
                name="Flaky Pipeline",
                description="tool node bound to a flaky HTTP tool",
                trigger_type="manual",
                dag_definition={
                    "nodes": [
                        {
                            "id": "t1",
                            "type": "tool",
                            "name": "echo",
                            "config": {
                                "tool_id": str(tool["id"]),
                                "input": {"msg": "hi"},
                                # Retry lives in the node policy, not in a
                                # hidden default inside run_tool: the node
                                # asks for 2 attempts, the flaky tool uses
                                # both, and the run completes.
                                "retry": {"max_attempts": 2, "backoff_ms": 0},
                            },
                        },
                    ],
                    "edges": [],
                },
            ),
        )
        workflow["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, workflow["id"], workflow)
        execution = await workflow_service.create_execution(
            db_session, workflow, input_data={}, triggered_by="tester"
        )
        execution = await workflow_service.start_execution(db_session, execution)
        await execution_engine.run_workflow_execution(db_session, execution["id"])
        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == "completed"
        assert FlakyClient.calls == 2
        assert "t1" in (done.get("output_data") or {}).get("results", {})
        circuit_breaker.record_success("t1")
        assert circuit_breaker.check_breaker("t1") is None
        assert circuit_breaker._breakers["t1"]["state"] == "closed"


# ─── T-22: native Anthropic + Google tool calling ─────────────


class TestNativeProviderTools:
    def _openai_tools(self):
        return [
            {
                "type": "function",
                "function": {
                    "name": "calculator",
                    "description": "Evaluate an arithmetic expression.",
                    "parameters": {
                        "type": "object",
                        "properties": {"expression": {"type": "string"}},
                        "required": ["expression"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "weird",
                    "description": "Unmappable schema: not an object.",
                    "parameters": {"type": "array", "items": {"type": "string"}},
                },
            },
        ]

    async def test_anthropic_tool_use_round_trip(
        self, db_session: FirestoreDB, monkeypatch
    ):
        seen = {}

        class AnthropicClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, **kwargs):
                seen["url"] = url
                seen["payload"] = kwargs.get("json") or {}
                return _FakeResp(
                    200,
                    {
                        "id": "msg_1",
                        "type": "message",
                        "role": "assistant",
                        "model": "claude-sonnet-4-5",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "toolu_1",
                                "name": "calculator",
                                "input": {"expression": "2+2"},
                            }
                        ],
                        "stop_reason": "tool_use",
                        "usage": {"input_tokens": 5, "output_tokens": 3},
                    },
                )

        monkeypatch.setattr(httpx, "AsyncClient", AnthropicClient)
        result = await mcp_service.route_chat_completion_raw(
            db_session,
            ChatCompletionRequest(
                model="claude-sonnet-4-5",
                messages=[ChatMessage(role="user", content="what is 2+2")],
            ),
            preferred_provider=mcp_service.LLMProvider.ANTHROPIC,
            tools=self._openai_tools(),
            api_key_override="sk-ant-test",
        )
        assert result["provider"] == "anthropic"
        tool_calls = result["message"]["tool_calls"]
        assert len(tool_calls) == 1
        assert tool_calls[0]["function"]["name"] == "calculator"
        assert tool_calls[0]["function"]["arguments"] == '{"expression": "2+2"}'
        assert result["usage"]["total_tokens"] == 8
        # The unmappable tool was skipped, not silently dropped.
        assert any("weird" in w for w in result["tool_warnings"])
        # The translated payload carried the mappable tool only.
        assert [t["name"] for t in seen["payload"]["tools"]] == ["calculator"]
        assert seen["payload"]["tools"][0]["input_schema"]["properties"]["expression"]["type"] == "string"

    async def test_gemini_function_call_round_trip(
        self, db_session: FirestoreDB, monkeypatch
    ):
        seen = {}

        class GeminiClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, **kwargs):
                seen["url"] = url
                seen["payload"] = kwargs.get("json") or {}
                return _FakeResp(
                    200,
                    {
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [
                                        {
                                            "functionCall": {
                                                "name": "calculator",
                                                "args": {"expression": "2+2"},
                                            }
                                        }
                                    ],
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 6,
                            "candidatesTokenCount": 4,
                            "totalTokenCount": 10,
                        },
                    },
                )

        monkeypatch.setattr(httpx, "AsyncClient", GeminiClient)
        result = await mcp_service.route_chat_completion_raw(
            db_session,
            ChatCompletionRequest(
                model="gemini-2.5-flash",
                messages=[ChatMessage(role="user", content="what is 2+2")],
            ),
            preferred_provider=mcp_service.LLMProvider.GOOGLE,
            tools=self._openai_tools(),
            api_key_override="google-test-key",
        )
        assert result["provider"] == "google"
        tool_calls = result["message"]["tool_calls"]
        assert len(tool_calls) == 1
        assert tool_calls[0]["function"]["name"] == "calculator"
        assert result["usage"]["total_tokens"] == 10
        assert any("weird" in w for w in result["tool_warnings"])
        assert "gemini-2.5-flash" in seen["url"]


# ─── T-25: slug scoping, provider validation, clone ───────────


class TestProviderValidationAndSlugScope:
    async def test_same_slug_allowed_in_two_workspaces(
        self, db_session: FirestoreDB, ws: dict
    ):
        ws2 = await workspace_service.create_workspace(
            db_session, WorkspaceCreate(name="Phase2 WS 2"), owner={"id": "owner-2"}
        )
        kwargs = dict(
            name="Calculator",
            slug="calculator",
            description="calc",
            tool_type=ToolType.BUILTIN,
            source="builtin",
            schema_definition={"type": "object", "properties": {}},
            auth_type=ToolAuthType.NONE,
            is_public=False,
        )
        t1 = await tool_service.create_tool(db_session, ToolCreate(**kwargs), workspace_id=ws["id"])
        t2 = await tool_service.create_tool(db_session, ToolCreate(**kwargs), workspace_id=ws2["id"])
        assert t1["id"] != t2["id"]
        with pytest.raises(tool_service.ToolSlugTakenError, match="already exists"):
            await tool_service.create_tool(db_session, ToolCreate(**kwargs), workspace_id=ws["id"])

    async def test_unknown_provider_rejected_at_create(
        self, db_session: FirestoreDB, ws: dict
    ):
        with pytest.raises(AgentError) as exc:
            await agent_service.create_agent(
                db_session,
                ws["id"],
                AgentCreate(name="Bad", model_provider="not-a-provider", model_name="x"),
            )
        assert exc.value.status_code == 400

    async def test_unknown_provider_rejected_at_update(
        self, db_session: FirestoreDB, ws: dict
    ):
        from app.schemas.agent import AgentUpdate

        agent = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(name="Ok", model_provider="groq", model_name="llama-3.3-70b-versatile"),
        )
        with pytest.raises(AgentError) as exc:
            await agent_service.update_agent(
                db_session, agent, AgentUpdate(model_provider="nope")
            )
        assert exc.value.status_code == 400

    async def test_provider_warning_when_no_key(
        self, client, auth_headers, db_session, ws
    ):
        resp = await client.post(
            f"/api/v1/workspaces/{ws['id']}/agents",
            json={
                "name": "Warn Agent",
                "model_provider": "groq",
                "model_name": "llama-3.3-70b-versatile",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert len(body["warnings"]) == 1
        assert "groq" in body["warnings"][0]
        assert "no API key" in body["warnings"][0]

    async def test_clone_copies_tools_that_exist_in_target(
        self, db_session: FirestoreDB, ws: dict, calculator: dict
    ):
        ws2 = await workspace_service.create_workspace(
            db_session, WorkspaceCreate(name="Phase2 WS 2"), owner={"id": "owner-2"}
        )
        target_tool = await tool_service.create_tool(
            db_session,
            ToolCreate(
                name="Calculator",
                slug="calculator",
                description="calc",
                tool_type=ToolType.BUILTIN,
                source="builtin",
                schema_definition={"type": "object", "properties": {}},
                auth_type=ToolAuthType.NONE,
                is_public=False,
            ),
            workspace_id=ws2["id"],
        )
        source = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(
                name="Source",
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
                tool_ids=[calculator["id"]],
            ),
        )
        clone = await agent_service.clone_agent(
            db_session, source, str(ws2["id"])
        )
        assert clone["tool_ids"] == [target_tool["id"]]
        assert all("was not copied" not in w for w in clone["clone_warnings"])

    async def test_clone_warns_about_missing_tools(
        self, db_session: FirestoreDB, ws: dict, calculator: dict
    ):
        ws2 = await workspace_service.create_workspace(
            db_session, WorkspaceCreate(name="Phase2 WS 2"), owner={"id": "owner-2"}
        )
        source = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(
                name="Source",
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
                tool_ids=[calculator["id"]],
            ),
        )
        clone = await agent_service.clone_agent(
            db_session, source, str(ws2["id"])
        )
        assert clone["tool_ids"] == []
        assert any('was not copied' in w for w in clone["clone_warnings"])
        assert "Calculator" in clone["clone_warnings"][0]

    async def test_workflow_node_bound_by_id_survives_rename(
        self, db_session: FirestoreDB, ws: dict, calculator: dict, monkeypatch
    ):
        # Rename the tool: the node is bound by id, so the rename must
        # not break it (name fallback only runs when no id is bound).
        await tool_service.update_tool(
            db_session, calculator, ToolUpdate(name="Renamed Calculator")
        )
        node = {"id": "t1", "type": "tool", "name": "Calculator", "config": {"tool_id": calculator["id"], "input": {"expression": "2+2"}}}
        out = await execution_engine._execute_workflow_node(
            db_session,
            {"workspace_id": ws["id"]},
            {"id": "exec-x"},
            node,
            {},
            {"t1": node},
        )
        assert out["ok"] is True
        assert out["data"]["result"] == 4


# ─── T-29: DB-backed marketplace ──────────────────────────────


class TestMarketplaceDbBacked:
    def test_seed_add_delete(self, db_session: FirestoreDB):
        items = mcp_service.list_marketplace(db_session)
        assert len(items) == 11
        added = mcp_service.add_marketplace_entry(
            db_session,
            {
                "id": "test-entry",
                "name": "Test Server",
                "description": "test",
                "url": "https://example.com/mcp",
                "transport": "streamable-http",
                "category": "test",
                "featured": False,
            },
        )
        assert added["id"] == "test-entry"
        assert len(mcp_service.list_marketplace(db_session)) == 12
        assert mcp_service.delete_marketplace_entry(db_session, "test-entry") is True
        assert len(mcp_service.list_marketplace(db_session)) == 11
        assert mcp_service.delete_marketplace_entry(db_session, "test-entry") is False

    async def test_marketplace_api_lists_seeded(self, client):
        resp = await client.get("/api/v1/mcp/marketplace")
        assert resp.status_code == 200
        assert len(resp.json()) == 11
