"""Agent prompt binding tests: an agent bound to a Prompt Registry
prompt runs that prompt version's content, and the trace says which
prompt version actually ran.

This closes the gap the journey audit found: Agent.system_prompt was
a plain text field, no prompt_id existed on agents, and the trace
field system_prompt_version recorded the AGENT's version, not a
prompt version. The fake LLM records the exact messages it was
given, so a run can only pass if the runtime really resolved the
bound version's content.
"""

from datetime import datetime, timezone

import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB
from app.models.agent import AgentStatus
from app.models.mcp import LLMProvider
from app.schemas.agent import AgentCreate, AgentUpdate
from app.schemas.mcp import ChatCompletionResponse
from app.schemas.prompt import PromptCreate, PromptVersionCreate
from app.services import agent_runtime, agent_service, prompt_service, run_store


def _fake_reply(calls):
    async def fake_plain(db, request, **kwargs):
        calls.append([(m.role, m.content) for m in (request.messages or [])])
        n = len(calls)
        content = f"reply {n} to: " + (request.messages[-1].content if request.messages else "")
        return ChatCompletionResponse(
            id="chatcmpl-fake",
            model=request.model,
            provider=LLMProvider.GROQ,
            choices=[{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            cost_usd=0.0001,
            created=datetime.now(timezone.utc),
        )

    return fake_plain


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Prompt Binding WS", description="prompt binding tests"),
        owner=test_user,
    )


async def _make_prompt(db_session, ws, name="Reviewer"):
    return await prompt_service.create_prompt(
        db_session,
        PromptCreate(name=name, initial_content="You are the v1 reviewer."),
        workspace_id=str(ws["id"]),
    )


async def _make_agent(db_session, ws, **overrides):
    fields = {
        "name": "Bound Agent",
        "description": "prompt binding test agent",
        "system_prompt": "You are a raw fallback agent.",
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


def _system_text(calls, index=0):
    for role, content in calls[index]:
        if role == "system":
            return content
    return None


async def _trace(db_session, run_id):
    run = await run_store.get_run(db_session, str(run_id))
    assert run is not None
    return run_store.public_run(run)


class TestPinnedBinding:
    async def test_bound_agent_runs_pinned_version_content(self, db_session, ws, monkeypatch):
        prompt = await _make_prompt(db_session, ws)
        agent = await _make_agent(
            db_session, ws, prompt_id=str(prompt["id"]), prompt_version=1
        )
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))

        result = await agent_runtime.run_agent(db_session, agent, "review this", session_id="s-bind-1")
        assert result["status"] == "completed", result
        assert _system_text(calls) == "You are the v1 reviewer."

        trace = await _trace(db_session, result["run_id"])
        assert trace["prompt_id"] == str(prompt["id"])
        assert trace["prompt_version"] == 1
        assert trace["system_prompt_version"] == 1

    async def test_pinned_run_ignores_newer_version(self, db_session, ws, monkeypatch):
        prompt = await _make_prompt(db_session, ws)
        agent = await _make_agent(
            db_session, ws, prompt_id=str(prompt["id"]), prompt_version=1
        )
        await prompt_service.create_version(
            db_session, prompt, PromptVersionCreate(content="You are the v2 reviewer.")
        )
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))

        result = await agent_runtime.run_agent(db_session, agent, "review this", session_id="s-bind-2")
        assert result["status"] == "completed", result
        assert _system_text(calls) == "You are the v1 reviewer."

        trace = await _trace(db_session, result["run_id"])
        assert trace["prompt_id"] == str(prompt["id"])
        assert trace["prompt_version"] == 1

    async def test_unpinned_binding_follows_current(self, db_session, ws, monkeypatch):
        prompt = await _make_prompt(db_session, ws)
        agent = await _make_agent(db_session, ws, prompt_id=str(prompt["id"]))
        await prompt_service.create_version(
            db_session, prompt, PromptVersionCreate(content="You are the v2 reviewer.")
        )
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))

        result = await agent_runtime.run_agent(db_session, agent, "review this", session_id="s-bind-3")
        assert result["status"] == "completed", result
        assert _system_text(calls) == "You are the v2 reviewer."

        trace = await _trace(db_session, result["run_id"])
        assert trace["prompt_id"] == str(prompt["id"])
        assert trace["prompt_version"] == 2

    async def test_unbound_agent_uses_raw_system_prompt(self, db_session, ws, monkeypatch):
        agent = await _make_agent(db_session, ws)
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))

        result = await agent_runtime.run_agent(db_session, agent, "hi", session_id="s-bind-4")
        assert result["status"] == "completed", result
        assert _system_text(calls) == "You are a raw fallback agent."

        trace = await _trace(db_session, result["run_id"])
        assert trace["prompt_id"] is None
        assert trace["prompt_version"] is None
        # Unbound: the system prompt is the agent's own text, so the
        # trace keeps the agent version here, as before.
        assert trace["system_prompt_version"] == agent["version"]


class TestBindingValidation:
    async def test_bind_missing_prompt_is_400(self, client: AsyncClient, auth_headers, test_workspace):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/agents/",
            json={
                "name": "Bad Bind",
                "prompt_id": "00000000-0000-0000-0000-000000000000",
                "model_provider": "groq",
                "model_name": "llama-3.3-70b-versatile",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text

    async def test_bind_missing_version_is_400(self, db_session, ws, client: AsyncClient, auth_headers):
        prompt = await _make_prompt(db_session, ws)
        resp = await client.post(
            f"/api/v1/workspaces/{ws['id']}/agents/",
            json={
                "name": "Bad Version",
                "prompt_id": str(prompt["id"]),
                "prompt_version": 99,
                "model_provider": "groq",
                "model_name": "llama-3.3-70b-versatile",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text

    async def test_update_binding_bumps_agent_version(self, db_session, ws):
        prompt = await _make_prompt(db_session, ws)
        agent = await _make_agent(db_session, ws)
        before = agent["version"]
        updated = await agent_service.update_agent(
            db_session, agent, AgentUpdate(prompt_id=str(prompt["id"]), prompt_version=1)
        )
        assert updated["prompt_id"] == str(prompt["id"])
        assert updated["prompt_version"] == 1
        assert updated["version"] == before + 1

    async def test_run_fails_with_trace_when_bound_prompt_deleted(self, db_session, ws, monkeypatch):
        prompt = await _make_prompt(db_session, ws)
        agent = await _make_agent(
            db_session, ws, prompt_id=str(prompt["id"]), prompt_version=1
        )
        await prompt_service.delete_prompt(db_session, prompt)
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))

        result = await agent_runtime.run_agent(db_session, agent, "hi", session_id="s-bind-5")
        assert result["status"] == "failed", result
        assert "prompt" in (result["error"] or "").lower()
        assert calls == []

        trace = await _trace(db_session, result["run_id"])
        assert trace["status"] == "failed"
        assert trace["prompt_id"] == str(prompt["id"])


class TestCloneBinding:
    async def test_clone_drops_binding_in_other_workspace(self, db_session, ws, test_user):
        from app.schemas.workspace import WorkspaceCreate
        from app.services import workspace_service

        prompt = await _make_prompt(db_session, ws)
        agent = await _make_agent(
            db_session, ws, prompt_id=str(prompt["id"]), prompt_version=1
        )
        other = await workspace_service.create_workspace(
            db_session,
            WorkspaceCreate(name="Other WS", description="clone target"),
            owner=test_user,
        )
        clone = await agent_service.clone_agent(db_session, agent, str(other["id"]))
        assert clone["prompt_id"] is None
        assert clone["prompt_version"] is None
        assert any("prompt binding" in w for w in clone.get("clone_warnings") or [])
        # The clone still runs on its copied system prompt text.
        assert clone["system_prompt"] == "You are a raw fallback agent."
