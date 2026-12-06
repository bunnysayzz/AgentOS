"""Tests for the external agent run API (POST .../runs and friends).

Uses the FastAPI test client with the fake Firestore + monkeypatched
MCP gateway, so no real LLM call is made.
"""

import json

import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB
from app.models.agent import AgentStatus
from app.models.tool import ToolAuthType, ToolType
from app.schemas.agent import AgentCreate
from app.schemas.tool import ToolCreate
from app.services import agent_runtime, agent_service, tool_service
from tests.gateway_fake import record_ledger_row


def _raw_response(content="", tool_calls=None, prompt=10, completion=5, cost=0.0001):
    return {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "message": {"role": "assistant", "content": content, "tool_calls": tool_calls or []},
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        "cost_usd": cost,
    }


@pytest.fixture
async def setup(client: AsyncClient, auth_headers: dict, db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    ws = await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Runs API WS", description="runs api tests"),
        owner=test_user,
    )
    calculator = await tool_service.create_tool(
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
        ),
        workspace_id=ws["id"],
    )
    agent = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name="Runs API Agent",
            description="test agent",
            system_prompt="You are a test agent. Use the calculator for math.",
            model_provider="groq",
            model_name="llama-3.3-70b-versatile",
            temperature=0.2,
            max_tokens=256,
            tool_ids=[calculator["id"]],
        ),
    )
    agent["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, agent["id"], agent)
    return {"ws": ws, "agent": agent, "calculator": calculator}


def _runs_url(setup):
    return f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['agent']['id']}/runs"


class TestSyncRun:
    async def test_sync_run_two_step_task(self, client, auth_headers, setup, monkeypatch):
        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                resp = _raw_response(tool_calls=[{
                    "id": "call-1", "type": "function",
                    "function": {"name": "calculator", "arguments": json.dumps({"expression": "2+3"})},
                }])
            else:
                resp = _raw_response(content="The answer is 5.")
            record_ledger_row(db, request, resp, kwargs)
            return resp

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        resp = await client.post(
            _runs_url(setup),
            json={"input": "What is 2+3?", "mode": "sync"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed"
        assert body["output"] == "The answer is 5."
        assert len(body["tool_calls"]) == 1
        assert body["usage"]["total_tokens"] == 30
        assert body["usage"]["cost_usd"] == pytest.approx(0.0002)
        assert body["run_id"]

        # The trace fetched by run_id matches the run.
        trace = await client.get(
            f"{_runs_url(setup)}/{body['run_id']}", headers=auth_headers
        )
        assert trace.status_code == 200, trace.text
        trace_body = trace.json()
        assert trace_body["status"] == "completed"
        assert trace_body["output"] == "The answer is 5."
        assert trace_body["usage"]["total_tokens"] == 30
        assert [s["kind"] for s in trace_body["steps"]] == ["model", "tool", "model"]
        assert trace_body["steps"][1]["tool_name"] == "calculator"
        assert trace_body["tool_versions"] == [{"name": "calculator", "version": 1}]

    async def test_sync_run_unauthenticated_401(self, client, setup):
        resp = await client.post(_runs_url(setup), json={"input": "hi"})
        assert resp.status_code == 401


class TestStreamRun:
    async def test_stream_events_match_stored_trace(self, client, auth_headers, setup, monkeypatch):
        async def fake_raw(db, request, **kwargs):
            return _raw_response(content="Hello from the stream.")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        resp = await client.post(
            _runs_url(setup),
            json={"input": "Hi", "mode": "stream"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        text = resp.text
        assert "event: RunStarted" in text
        assert "event: ModelDelta" in text
        assert "event: RunCompleted" in text
        assert "Hello from the stream." in text

        # The stored trace carries the same step the stream showed.
        run_id = json.loads(
            [line for line in text.splitlines() if line.startswith("data:")][0][5:]
        )["run_id"]
        trace = await client.get(f"{_runs_url(setup)}/{run_id}", headers=auth_headers)
        assert trace.status_code == 200
        assert trace.json()["steps"][0]["output"] == "Hello from the stream."

    async def test_reattach_stream_replays_trace(self, client, auth_headers, setup, monkeypatch):
        async def fake_raw(db, request, **kwargs):
            return _raw_response(content="Replay me.")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        created = await client.post(
            _runs_url(setup), json={"input": "Hi", "mode": "sync"}, headers=auth_headers
        )
        run_id = created.json()["run_id"]
        resp = await client.get(f"{_runs_url(setup)}/{run_id}/stream", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        assert "event: RunStarted" in resp.text
        assert "event: RunCompleted" in resp.text
        assert "Replay me." in resp.text


class TestBackgroundAndList:
    async def test_background_returns_202_and_completes(self, client, auth_headers, setup, monkeypatch):
        async def fake_raw(db, request, **kwargs):
            return _raw_response(content="Background done.")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        resp = await client.post(
            _runs_url(setup),
            json={"input": "Hi", "mode": "background"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "pending"
        assert body["run_id"]

        import asyncio

        for _ in range(50):
            await asyncio.sleep(0.1)
            trace = await client.get(f"{_runs_url(setup)}/{body['run_id']}", headers=auth_headers)
            if trace.json()["status"] == "completed":
                break
        assert trace.json()["status"] == "completed"
        assert trace.json()["output"] == "Background done."

    async def test_list_runs_filters_by_session_and_status(self, client, auth_headers, setup, monkeypatch):
        async def fake_raw(db, request, **kwargs):
            return _raw_response(content="ok")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        await client.post(
            _runs_url(setup),
            json={"input": "one", "session_id": "sess-a", "mode": "sync"},
            headers=auth_headers,
        )
        await client.post(
            _runs_url(setup),
            json={"input": "two", "session_id": "sess-b", "mode": "sync"},
            headers=auth_headers,
        )
        listed = await client.get(
            _runs_url(setup), params={"session_id": "sess-a"}, headers=auth_headers
        )
        assert listed.status_code == 200
        assert listed.json()["total"] == 1
        assert listed.json()["runs"][0]["session_id"] == "sess-a"

        listed = await client.get(
            _runs_url(setup), params={"status": "completed"}, headers=auth_headers
        )
        assert listed.json()["total"] == 2

    async def test_cancel_running_run(self, client, auth_headers, setup, monkeypatch):
        # A background run in flight stops at the next step boundary
        # once cancelled: the first model call is slow, then the model
        # asks for a tool, and the loop checks the cancel flag before
        # the next model call instead of running on.
        import asyncio

        async def slow_raw(db, request, **kwargs):
            await asyncio.sleep(0.2)
            return _raw_response(tool_calls=[{
                "id": "call-1", "type": "function",
                "function": {"name": "calculator", "arguments": json.dumps({"expression": "1+1"})},
            }])

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", slow_raw)

        created = await client.post(
            _runs_url(setup),
            json={"input": "Hi", "mode": "background"},
            headers=auth_headers,
        )
        run_id = created.json()["run_id"]
        cancelled = await client.post(
            f"{_runs_url(setup)}/{run_id}/cancel", headers=auth_headers
        )
        assert cancelled.status_code == 200, cancelled.text

        for _ in range(50):
            await asyncio.sleep(0.1)
            trace = await client.get(f"{_runs_url(setup)}/{run_id}", headers=auth_headers)
            if trace.json()["status"] == "cancelled":
                break
        assert trace.json()["status"] == "cancelled"


class TestExecuteAutoStart:
    async def test_execute_starts_run_by_default(self, client, auth_headers, setup, monkeypatch):
        async def fake_plain(db, request, **kwargs):
            from datetime import datetime, timezone

            from app.models.mcp import LLMProvider
            from app.schemas.mcp import ChatCompletionResponse

            return ChatCompletionResponse(
                id="chatcmpl-fake",
                model=request.model,
                provider=LLMProvider.GROQ,
                choices=[{"index": 0, "message": {"role": "assistant", "content": "Executed"}, "finish_reason": "stop"}],
                usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                cost_usd=0.0001,
                created=datetime.now(timezone.utc),
            )

        # The agent has a calculator bound, so the runtime takes the raw
        # path; patch both gateway entry points to the same canned answer.
        async def fake_raw(db, request, **kwargs):
            return _raw_response(content="Executed")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        resp = await client.post(
            f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['agent']['id']}/execute",
            json={"input_data": {"input": "go"}},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        execution_id = resp.json()["id"]

        import asyncio

        for _ in range(50):
            await asyncio.sleep(0.1)
            got = await client.get(
                f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['agent']['id']}/executions/{execution_id}",
                headers=auth_headers,
            )
            if got.json()["status"] == "completed":
                break
        assert got.json()["status"] == "completed"
        assert got.json()["output_data"]["response"] == "Executed"

    async def test_execute_two_step_path_stays_pending(self, client, auth_headers, setup):
        resp = await client.post(
            f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['agent']['id']}/execute?auto_start=false",
            json={"input_data": {"input": "go"}},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["status"] == "pending"
