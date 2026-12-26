"""#446 explicit-zero provider usage must not zero the ledger."""

import pytest

from app.core.collections import LLM_CALLS
from app.core.db import FirestoreDB
from app.core.enums import AgentStatus
from app.schemas.agent import AgentCreate
from app.schemas.workspace import WorkspaceCreate
from app.services import agent_service, mcp_service, workspace_service


@pytest.fixture
async def setup(db_session: FirestoreDB, test_user: dict):
    ws = await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Gate WS", description="454 tests"),
        owner=test_user,
    )

    async def make_agent(name, status=AgentStatus.ACTIVE.value):
        agent = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(
                name=name,
                description=f"test agent {name}",
                system_prompt="You help.",
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
            ),
        )
        agent["status"] = status
        db_session.set(agent_service.AGENTS, agent["id"], agent)
        return agent

    return {
        "ws": ws,
        "supervisor": await make_agent("Coordinator"),
        "member": await make_agent("Researcher"),
        "draft": await make_agent("Drafty", status=AgentStatus.DRAFT.value),
        "paused": await make_agent("Paused", status="paused"),
        "make_agent": make_agent,
    }


# ─── #446 explicit-zero provider usage ───────────────────────────────


async def test_explicit_zero_usage_is_estimated_not_trusted(
    db_session, setup, monkeypatch
):
    """A provider answering usage {0, 0} must not zero the ledger."""
    from app.core.enums import LLMProvider
    from app.schemas.mcp import ChatCompletionRequest, ChatMessage

    async def fake_call(*args, **kwargs):
        return {
            "choices": [
                {
                    "message": {"role": "assistant", "content": "A real answer here."},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }

    monkeypatch.setattr(mcp_service, "_call_openai_compatible", fake_call)

    async def fake_config(db, provider, workspace_id):
        return {"api_key": "test-key", "base_url": "https://example.invalid"}

    monkeypatch.setattr(mcp_service, "_get_provider_config_for_workspace", fake_config)
    monkeypatch.setattr(
        mcp_service, "get_api_key_for_provider", lambda config: "test-key"
    )
    monkeypatch.setattr(
        mcp_service,
        "_resolve_provider_chain",
        lambda *a, **k: _chain(),
    )

    async def _chain():
        return [LLMProvider.GROQ], LLMProvider.GROQ

    result = await mcp_service.route_chat_completion_raw(
        db_session,
        ChatCompletionRequest(
            model="llama-3.3-70b-versatile",
            messages=[ChatMessage(role="user", content="hello there, please answer")],
        ),
        workspace_id=setup["ws"]["id"],
        agent_id=setup["member"]["id"],
    )
    assert result["usage"]["prompt_tokens"] > 0
    assert result["usage"]["completion_tokens"] > 0
    assert result["usage"]["estimated"] is True
    ledger = db_session.query(LLM_CALLS, "workspace_id", str(setup["ws"]["id"]))
    assert len(ledger) == 1
    assert ledger[0]["total_tokens"] > 0
    assert ledger[0]["usage_estimated"] is True


