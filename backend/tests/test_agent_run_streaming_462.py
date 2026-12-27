"""Agent run token streaming (#462).

Live recheck Dec 27: Playground agent chat showed typing dots, then
the whole reply at once. Root cause was the run loop: it awaited a
non-streaming gateway call and yielded one model_delta with the full
content. These tests pin the fix at each layer: the OpenAI-compatible
stream parser (deltas, tool-call fragments, JSON fallback), the
gateway on_delta path, and the run loop yielding chunks live without
duplicating the full content at the end.
"""

import json
from datetime import datetime, timezone

import httpx
import pytest

from app.core.db import FirestoreDB
from app.core.enums import AgentStatus, LLMProvider
from app.schemas.agent import AgentCreate
from app.schemas.mcp import ChatCompletionRequest, ChatCompletionResponse, ChatMessage, ProviderConfigCreate
from app.services import agent_runtime, agent_service, mcp_service, provider_service
from tests.gateway_fake import record_ledger_row


def _mock_client(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(
        mcp_service.httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(handler)),
    )


class TestStreamParser:
    async def test_sse_deltas_tool_fragments_usage(self, monkeypatch):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["body"] = json.loads(request.content)
            frames = [
                {"choices": [{"delta": {"content": "Hel"}, "finish_reason": None}]},
                {"choices": [{"delta": {"content": "lo"}, "finish_reason": None}]},
                {"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "id": "call-1", "type": "function",
                     "function": {"name": "calc", "arguments": "{\"x\":"}},
                ]}, "finish_reason": None}]},
                {"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "function": {"arguments": " 2}"}},
                ]}, "finish_reason": "tool_calls"}]},
                {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}},
            ]
            body = "".join(f"data: {json.dumps(f)}\n\n" for f in frames) + "data: [DONE]\n\n"
            return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

        _mock_client(monkeypatch, handler)
        tools = [{"type": "function", "function": {"name": "calc", "parameters": {"type": "object"}}}]
        events = [
            evt async for evt in mcp_service._stream_openai_compatible(
                api_key="sk-test",
                messages=[{"role": "user", "content": "hi"}],
                model="gpt-4o-mini",
                temperature=0.2,
                max_tokens=64,
                base_url="https://api.openai.com/v1",
                provider="openai",
                tools=tools,
            )
        ]
        assert seen["body"]["stream"] is True
        assert seen["body"]["tools"] == tools
        assert [e["content"] for e in events if e["type"] == "delta"] == ["Hel", "lo"]
        tool_events = [e for e in events if e["type"] == "tool_calls"]
        assert tool_events[0]["tool_calls"] == [{
            "id": "call-1",
            "type": "function",
            "function": {"name": "calc", "arguments": "{\"x\": 2}"},
        }]
        assert [e for e in events if e["type"] == "usage"][0]["total_tokens"] == 13
        assert events[-1] == {"type": "finish", "finish_reason": "tool_calls"}

    async def test_json_reply_is_one_delta_not_empty(self, monkeypatch):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": "whole reply"},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            })

        _mock_client(monkeypatch, handler)
        events = [
            evt async for evt in mcp_service._stream_openai_compatible(
                api_key="sk-test",
                messages=[{"role": "user", "content": "hi"}],
                model="gpt-4o-mini",
                temperature=0.2,
                max_tokens=64,
                base_url="https://api.openai.com/v1",
                provider="openai",
            )
        ]
        assert [e["content"] for e in events if e["type"] == "delta"] == ["whole reply"]
        assert events[-1] == {"type": "finish", "finish_reason": "stop"}


class TestGatewayOnDelta:
    async def test_route_raw_streams_chunks_and_returns_message(
        self, db_session: FirestoreDB, monkeypatch
    ):
        await provider_service.upsert_provider_config(
            db_session,
            ProviderConfigCreate(
                provider=LLMProvider.GROQ,
                api_key="sk-test",
                base_url="https://api.groq.com/openai/v1",
            ),
        )

        async def fake_stream(api_key, messages, model, temperature, max_tokens, base_url, **kwargs):
            assert kwargs.get("tools")
            yield {"type": "delta", "content": "Hel"}
            yield {"type": "delta", "content": "lo"}
            yield {"type": "usage", "prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}
            yield {"type": "finish", "finish_reason": "stop"}

        monkeypatch.setattr(mcp_service, "_stream_openai_compatible", fake_stream)
        chunks = []

        async def on_delta(chunk):
            chunks.append(chunk)

        result = await mcp_service.route_chat_completion_raw(
            db_session,
            ChatCompletionRequest(
                model="llama-3.3-70b-versatile",
                messages=[ChatMessage(role="user", content="hi")],
            ),
            tools=[{"type": "function", "function": {"name": "calc", "parameters": {"type": "object"}}}],
            on_delta=on_delta,
        )
        assert chunks == ["Hel", "lo"]
        assert result["message"]["content"] == "Hello"
        assert result["usage"]["total_tokens"] == 13


@pytest.fixture
async def plain_agent(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    ws = await workspace_service.create_workspace(
        db_session, WorkspaceCreate(name="Stream WS", description="stream tests"),
        owner=test_user,
    )
    created = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name="Stream Agent",
            description="test agent",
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


class TestRunLoopDeltas:
    async def test_chunks_yield_live_without_duplicate_full_delta(
        self, db_session, plain_agent, monkeypatch
    ):
        async def fake_plain(db, request, **kwargs):
            on_delta = kwargs.get("on_delta")
            assert on_delta is not None, "run loop must ask the gateway to stream"
            await on_delta("Hel")
            await on_delta("lo")
            resp = ChatCompletionResponse(
                id="chatcmpl-fake",
                model=request.model,
                provider=LLMProvider.GROQ,
                choices=[{"index": 0, "message": {"role": "assistant", "content": "Hello"},
                          "finish_reason": "stop"}],
                usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                cost_usd=0.0001,
                created=datetime.now(timezone.utc),
            )
            record_ledger_row(db, request, resp, kwargs)
            return resp

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)
        events = [
            evt async for evt in agent_runtime.run_agent_stream(
                db_session, plain_agent, "Hi", stream_deltas=True
            )
        ]
        deltas = [e["content"] for e in events if e["type"] == "model_delta"]
        # Live chunks, then the usage-carrying closing delta with no
        # content: the full text must not be yielded a second time.
        assert deltas == ["Hel", "lo", ""]
        assert "".join(deltas) == "Hello"
        assert events[-1]["type"] == "run_completed"
        assert events[-1]["output"] == "Hello"

    async def test_no_stream_gateway_still_yields_full_content(
        self, db_session, plain_agent, monkeypatch
    ):
        async def fake_plain(db, request, **kwargs):
            resp = ChatCompletionResponse(
                id="chatcmpl-fake",
                model=request.model,
                provider=LLMProvider.GROQ,
                choices=[{"index": 0, "message": {"role": "assistant", "content": "Hello"},
                          "finish_reason": "stop"}],
                usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                cost_usd=0.0001,
                created=datetime.now(timezone.utc),
            )
            record_ledger_row(db, request, resp, kwargs)
            return resp

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)
        events = [
            evt async for evt in agent_runtime.run_agent_stream(
                db_session, plain_agent, "Hi", stream_deltas=True
            )
        ]
        deltas = [e["content"] for e in events if e["type"] == "model_delta"]
        assert deltas == ["Hello"]
        assert events[-1]["output"] == "Hello"
