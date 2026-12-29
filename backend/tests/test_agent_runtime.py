"""Tests for the agent runtime: one ReAct loop, durable trace store.

Uses the in-memory FakeFirestore + monkeypatched MCP gateway so no real
LLM or HTTP call is made (except the builtin web-search test, which is
not run here).
"""

import json

import pytest

from app.core.db import FirestoreDB
from app.core.enums import AgentStatus, ToolAuthType, ToolType
from app.schemas.agent import AgentCreate
from app.schemas.tool import ToolCreate
from app.services import agent_runtime, agent_service, run_store, tool_service
from tests.gateway_fake import record_ledger_row


def _raw_response(content="", tool_calls=None, prompt=10, completion=5, cost=0.0001, model="llama-3.3-70b-versatile"):
    return {
        "provider": "groq",
        "model": model,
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
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Runtime WS", description="runtime tests"),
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


@pytest.fixture
async def agent(db_session: FirestoreDB, ws: dict, calculator: dict):
    created = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name="Runtime Agent",
            description="test agent",
            system_prompt="You are a test agent. Use the calculator for math.",
            model_provider="groq",
            model_name="llama-3.3-70b-versatile",
            temperature=0.2,
            max_tokens=256,
            tool_ids=[calculator["id"]],
        ),
    )
    created["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, created["id"], created)
    return created


@pytest.fixture
async def plain_agent(db_session: FirestoreDB, ws: dict):
    created = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name="Plain Agent",
            description="test agent with no tools",
            system_prompt="You are a test agent.",
            model_provider="groq",
            model_name="llama-3.3-70b-versatile",
            temperature=0.2,
            max_tokens=256,
        ),
    )
    created["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, created["id"], created)
    return created


class TestTwoStepToolRun:
    async def test_read_then_act_end_to_end(self, db_session, agent, monkeypatch):
        """The booking-style test: one call, tool used, final answer, trace."""
        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append(request)
            if len(calls) == 1:
                resp = _raw_response(tool_calls=[_tool_call("calculator", {"expression": "2+3"})])
            else:
                resp = _raw_response(content="The answer is 5.")
            record_ledger_row(db, request, resp, kwargs)
            return resp

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        result = await agent_runtime.run_agent(db_session, agent, "What is 2+3?")

        assert result["status"] == "completed"
        assert result["output"] == "The answer is 5."
        assert len(result["tool_calls"]) == 1
        assert result["tool_calls"][0]["tool"] == "calculator"
        assert result["tool_calls"][0]["ok"] is True
        assert result["usage"]["total_tokens"] == 30
        assert result["usage"]["cost_usd"] == pytest.approx(0.0002)

        run = await run_store.get_run(db_session, result["run_id"])
        assert run is not None
        assert run["status"] == "completed"
        assert run["tool_versions"] == [{"name": "calculator", "version": 1}]
        assert run["checkpoint"] is not None
        assert len(run["checkpoint"]["messages"]) >= 3

        steps = await run_store.list_steps(db_session, result["run_id"])
        assert [s["seq"] for s in steps] == [1, 2, 3]
        assert steps[0]["kind"] == "model"
        assert steps[1]["kind"] == "tool"
        assert steps[1]["tool_name"] == "calculator"
        assert steps[1]["tool_version"] == 1
        assert steps[1]["tool_args"] == {"expression": "2+3"}
        assert steps[2]["kind"] == "model"

    async def test_plain_agent_single_call(self, db_session, plain_agent, monkeypatch):
        async def fake_plain(db, request, **kwargs):
            from datetime import datetime, timezone

            from app.core.enums import LLMProvider
            from app.schemas.mcp import ChatCompletionResponse

            return ChatCompletionResponse(
                id="chatcmpl-fake",
                model=request.model,
                provider=LLMProvider.GROQ,
                choices=[{"index": 0, "message": {"role": "assistant", "content": "Hello"}, "finish_reason": "stop"}],
                usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                cost_usd=0.0001,
                created=datetime.now(timezone.utc),
            )

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)

        result = await agent_runtime.run_agent(db_session, plain_agent, "Hi")
        assert result["status"] == "completed"
        assert result["output"] == "Hello"
        steps = await run_store.list_steps(db_session, result["run_id"])
        assert len(steps) == 1
        assert steps[0]["kind"] == "model"


class TestToolFailures:
    async def test_failing_tool_retried_once_then_reported(self, db_session, ws, agent, monkeypatch):
        """A 500 tool is retried once, then the error goes back to the model."""
        from app.services import execution_engine as ee

        http_calls = []

        class FakeResp:
            status_code = 500

            def json(self):
                return {"error": "boom"}

        class FakeClient:
            def __init__(self, timeout=60, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def request(self, *a, **kw):
                http_calls.append(1)
                return FakeResp()

        monkeypatch.setattr("httpx.AsyncClient", FakeClient)
        # example.test is a fake host for the stubbed HTTP client:
        # let it past the SSRF guard (covered by test_guardrails.py).
        monkeypatch.setattr(
            "app.services.execution_engine.check_url_allowed", lambda url: url
        )

        # Point the agent at an HTTP tool instead of the calculator.
        http_tool = await tool_service.create_tool(
            db_session,
            ToolCreate(
                name="Flaky Tool",
                slug="flaky-tool",
                description="always 500s",
                tool_type=ToolType.CUSTOM,
                source="https://example.test/api",
                parameters={"method": "GET", "url_template": "/flaky"},
                auth_type=ToolAuthType.NONE,
            ),
            workspace_id=ws["id"],
        )
        agent["tool_ids"] = [http_tool["id"]]
        db_session.set(agent_service.AGENTS, agent["id"], agent)

        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                return _raw_response(tool_calls=[_tool_call("flaky-tool", {})])
            return _raw_response(content="The tool is down, I cannot proceed.")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        result = await agent_runtime.run_agent(db_session, agent, "Call the flaky tool.")
        assert result["status"] == "completed"
        assert len(http_calls) == 2, "transient tool failure must be retried exactly once"
        assert result["tool_calls"][0]["ok"] is False
        assert result["tool_calls"][0]["attempts"] == 2
        assert len(calls) == 2, "the run must not loop forever on a failing tool"

    async def test_repeated_tool_call_stops_after_three(self, db_session, agent, monkeypatch):
        async def fake_raw(db, request, **kwargs):
            return _raw_response(tool_calls=[_tool_call("calculator", {"expression": "1+1"})])

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        result = await agent_runtime.run_agent(db_session, agent, "Add 1+1 forever.")
        assert result["status"] == "failed"
        assert "3 identical" in (result["error"] or "")
        execs, total = await tool_service.list_tool_executions(db_session, agent["tool_ids"][0])
        assert total == 3, "the loop detector must stop after 3 identical calls"

    async def test_invalid_tool_args_rejected_before_execution(self, db_session, agent, monkeypatch):
        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                return _raw_response(tool_calls=[_tool_call("calculator", {"expression": 123})])
            return _raw_response(content="I need a text expression.")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        result = await agent_runtime.run_agent(db_session, agent, "Compute it.")
        assert result["status"] == "completed"
        assert result["tool_calls"][0]["ok"] is False
        steps = await run_store.list_steps(db_session, result["run_id"])
        tool_step = next(s for s in steps if s["kind"] == "tool")
        assert "must be string" in (tool_step["error_message"] or "")


class TestFailFastAndBudget:
    async def test_missing_tool_fails_before_first_model_call(self, db_session, plain_agent, monkeypatch):
        plain_agent["tool_ids"] = ["no-such-tool"]
        db_session.set(agent_service.AGENTS, plain_agent["id"], plain_agent)
        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append(1)
            return _raw_response(content="should not happen")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        result = await agent_runtime.run_agent(db_session, plain_agent, "Hi")
        assert result["status"] == "failed"
        assert "unavailable" in (result["error"] or "")
        assert calls == []
        run = await run_store.get_run(db_session, result["run_id"])
        assert run["status"] == "failed"

    async def test_token_budget_stops_before_second_call(self, db_session, agent, monkeypatch):
        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append(1)
            resp = _raw_response(tool_calls=[_tool_call("calculator", {"expression": "1+1"})])
            record_ledger_row(db, request, resp, kwargs)
            return resp

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        result = await agent_runtime.run_agent(
            db_session, agent, "Hi", budget_overrides={"max_tokens_total": 5}
        )
        assert result["status"] == "failed"
        assert "token budget" in (result["error"] or "")
        assert len(calls) == 1

    async def test_max_turns_hard_cap(self, db_session, agent, monkeypatch):
        agent["config"] = {"max_turns": 99}
        db_session.set(agent_service.AGENTS, agent["id"], agent)
        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append(1)
            return _raw_response(tool_calls=[_tool_call("calculator", {"expression": f"{len(calls)}+1"})])

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        result = await agent_runtime.run_agent(db_session, agent, "Count up.")
        assert result["status"] == "completed"
        assert len(calls) == 25, "max_turns hard cap is 25 even when config asks for 99"


class TestBuiltinTools:
    async def test_calculator_and_utilities_execute(self):
        from app.services import builtin_tools

        assert (await builtin_tools.execute_builtin({"slug": "calculator"}, {"expression": "(12 + 8) * 3"}))["data"]["result"] == 60
        assert (await builtin_tools.execute_builtin({"slug": "calculator"}, {"expression": "1/0"}))["ok"] is False
        assert (await builtin_tools.execute_builtin({"slug": "uuid-generator"}, {"count": 2}))["data"]["uuids"].__len__() == 2
        assert (await builtin_tools.execute_builtin({"slug": "word-counter"}, {"text": "hello world"}))["data"]["words"] == 2
        assert (await builtin_tools.execute_builtin({"slug": "json-formatter"}, {"text": '{"a": 1}'}))["data"]["formatted"] == '{\n  "a": 1\n}'
        assert (await builtin_tools.execute_builtin({"slug": "current-datetime"}, {"timezone": "Asia/Kolkata"}))["ok"] is True
        assert (await builtin_tools.execute_builtin({"slug": "current-datetime"}, {"timezone": "Mars/Olympus"}))["ok"] is False
        assert (await builtin_tools.execute_builtin({"slug": "nope"}, {}))["ok"] is False

    async def test_builtin_tool_via_run_tool(self, db_session, calculator):
        from app.services.execution_engine import run_tool

        output, _attempts = await run_tool(db_session, calculator, params={"expression": "6*7"})
        assert output["ok"] is True
        assert output["data"]["result"] == 42

    async def test_tool_schema_validated_at_registration(self, db_session, ws):
        with pytest.raises(tool_service.ToolError, match="Invalid tool schema"):
            await tool_service.create_tool(
                db_session,
                ToolCreate(
                    name="Bad Schema Tool",
                    slug="bad-schema-tool",
                    description="bad",
                    tool_type=ToolType.CUSTOM,
                    source="https://example.test/api",
                    schema_definition={
                        "parameters": {
                            "type": "object",
                            "properties": {"a": {"type": "string"}},
                            "required": ["missing"],
                        }
                    },
                    auth_type=ToolAuthType.NONE,
                ),
                workspace_id=ws["id"],
            )

    async def test_tool_schema_both_shapes_accepted(self, db_session, ws):
        wrapped = await tool_service.create_tool(
            db_session,
            ToolCreate(
                name="Wrapped",
                slug="wrapped-tool",
                description="wrapped shape",
                tool_type=ToolType.CUSTOM,
                source="https://example.test/api",
                schema_definition={"parameters": {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}},
                auth_type=ToolAuthType.NONE,
            ),
            workspace_id=ws["id"],
        )
        assert agent_runtime.tool_to_openai_schema(wrapped)["function"]["parameters"]["properties"]["q"]["type"] == "string"
        bare = await tool_service.create_tool(
            db_session,
            ToolCreate(
                name="Bare",
                slug="bare-tool",
                description="bare shape",
                tool_type=ToolType.CUSTOM,
                source="https://example.test/api",
                schema_definition={"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]},
                auth_type=ToolAuthType.NONE,
            ),
            workspace_id=ws["id"],
        )
        assert agent_runtime.tool_to_openai_schema(bare)["function"]["parameters"]["properties"]["q"]["type"] == "string"


class TestPauseResume:
    async def test_pause_then_continue_resumes_from_checkpoint(self, db_session, agent, monkeypatch):
        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                return _raw_response(tool_calls=[_tool_call("calculator", {"expression": "2+2"})])
            return _raw_response(content="Done, it is 4.")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        events = []
        async for event in agent_runtime.run_agent_stream(db_session, agent, "What is 2+2?"):
            events.append(event)
            if event["type"] == "tool_call_completed":
                run = await run_store.get_run(db_session, event["run_id"])
                run["pause_requested"] = True
                run_store.save_run(db_session, run)

        assert events[-1]["type"] == "run_paused"
        run = await run_store.get_run(db_session, events[0]["run_id"])
        assert run["status"] == "paused"

        result = await agent_runtime.continue_run(db_session, run, agent)
        assert result["status"] == "completed"
        assert result["output"] == "Done, it is 4."


def test_run_usage_carries_duration_ms():
    """#431: the signed-in chat receipt reads duration from the
    terminal usage block, so _run_usage must carry the stored run's
    duration_ms (and None when there is no run yet)."""
    usage = agent_runtime._run_usage(
        {
            "prompt_tokens": 700,
            "completion_tokens": 129,
            "total_tokens": 829,
            "cost_usd": 0.000412,
            "duration_ms": 2400,
        }
    )
    assert usage["duration_ms"] == 2400
    assert usage["total_tokens"] == 829
    assert agent_runtime._run_usage(None)["duration_ms"] is None
    assert agent_runtime._run_usage({})["duration_ms"] is None
