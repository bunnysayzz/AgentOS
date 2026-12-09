"""The Web Researcher gap: an agent bound to a prompt template that
never mentions tools ran twice with 0 tool calls, answering from
model knowledge while Web Search / Web Extract sat bound but unused.

The runtime now tells a tool-bound agent, in the prompt itself, which
tools it has and to use them, whatever the bound template says, and
the orchestrator member task no longer reads as "answer directly, no
tools". The fake gateway records the exact messages, so a test can
only pass if the instruction really reached the model.
"""

import pytest

from app.core.db import FirestoreDB
from app.core.enums import AgentStatus, ToolAuthType, ToolType
from app.schemas.agent import AgentCreate
from app.schemas.prompt import PromptCreate
from app.schemas.tool import ToolCreate
from app.services import agent_runtime, agent_service, prompt_service, tool_service
from app.services.orchestrator_runner import _member_task


def _raw_response(content="brief from memory", prompt=10, completion=5):
    return {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "message": {"role": "assistant", "content": content, "tool_calls": []},
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        "cost_usd": 0.0001,
    }


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Tool Instruction WS", description="tool instruction tests"),
        owner=test_user,
    )


async def _make_tool(db_session, ws, name="Web Search", slug="web-search"):
    return await tool_service.create_tool(
        db_session,
        ToolCreate(
            name=name,
            slug=slug,
            description="Search the public web and return top results with snippets.",
            tool_type=ToolType.BUILTIN,
            source="builtin",
            schema_definition={
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
            auth_type=ToolAuthType.NONE,
            is_public=False,
        ),
        workspace_id=ws["id"],
    )


async def _make_agent(db_session, ws, **overrides):
    fields = {
        "name": "Web Researcher",
        "description": "tool instruction test agent",
        "system_prompt": "You are a web researcher.",
        "model_provider": "groq",
        "model_name": "llama-3.3-70b-versatile",
        "temperature": 0.2,
        "max_tokens": 256,
        "config": {"memory_mode": "off"},
    }
    fields.update(overrides)
    created = await agent_service.create_agent(db_session, ws["id"], AgentCreate(**fields))
    created["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, created["id"], created)
    return created


class TestToolUseInstruction:
    async def test_bound_agent_with_tools_is_told_to_use_them(self, db_session, ws, monkeypatch):
        """Bound prompt says nothing about tools; the run must still tell the model."""
        prompt = await prompt_service.create_prompt(
            db_session,
            PromptCreate(
                name="Launch Research Brief Template",
                initial_content="Write a launch research brief with sections for market, competitors, and positioning.",
            ),
            workspace_id=str(ws["id"]),
        )
        tool = await _make_tool(db_session, ws)
        agent = await _make_agent(
            db_session, ws, prompt_id=str(prompt["id"]), prompt_version=1, tool_ids=[tool["id"]]
        )
        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append((request, kwargs.get("tools") or []))
            return _raw_response()

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)

        result = await agent_runtime.run_agent(
            db_session,
            agent,
            "Research the competitive landscape for AI agent control planes",
            session_id="s-tool-instr-1",
        )
        assert result["status"] == "completed", result
        assert len(calls) == 1
        request, sent_tools = calls[0]
        assert [t["function"]["name"] for t in sent_tools] == ["web-search"]
        system_texts = [m.content for m in request.messages if m.role == "system"]
        assert system_texts[0].startswith("Write a launch research brief")
        assert any(
            "web-search" in text and "tools available" in text for text in system_texts
        ), system_texts

    async def test_agent_without_tools_gets_no_instruction(self, db_session, ws, monkeypatch):
        agent = await _make_agent(db_session, ws)
        calls = []

        async def fake_plain(db, request, **kwargs):
            from datetime import datetime, timezone

            from app.core.enums import LLMProvider
            from app.schemas.mcp import ChatCompletionResponse

            calls.append(request)
            content = "reply to: " + (request.messages[-1].content if request.messages else "")
            return ChatCompletionResponse(
                id="chatcmpl-fake",
                model=request.model,
                provider=LLMProvider.GROQ,
                choices=[{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                cost_usd=0.0001,
                created=datetime.now(timezone.utc),
            )

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)

        result = await agent_runtime.run_agent(db_session, agent, "hello", session_id="s-tool-instr-2")
        assert result["status"] == "completed", result
        assert len(calls) == 1
        system_texts = [m.content for m in calls[0].messages if m.role == "system"]
        assert not any("tools available" in text for text in system_texts), system_texts

    def test_member_task_tells_member_to_use_tools(self):
        task = _member_task({"role": "Web Researcher"}, "Research the market")
        assert "Use your tools when the task needs live data" in task
        assert task.endswith("then reply with only the result of this task.")
