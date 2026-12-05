"""Phase 8 memory interconnection tests: chat writes memory, the next
run reads it back, per the agent's memory_mode.

These prove the link, not the pieces in isolation: the fake LLM records
the exact messages it was given, so a second run can only answer from
memory if the first run actually stored its turn and the runtime actually
loaded it. No test here asserts only that a mock was called.
"""

from datetime import datetime, timezone

import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB
from app.models.agent import AgentStatus
from app.models.mcp import LLMProvider
from app.schemas.agent import AgentCreate
from app.schemas.memory import MemoryEntryCreate
from app.services import agent_runtime, agent_service, memory_service


def _fake_reply(calls):
    async def fake_plain(db, request, **kwargs):
        from app.schemas.mcp import ChatCompletionResponse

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
        WorkspaceCreate(name="Phase8 Memory WS", description="memory link tests"),
        owner=test_user,
    )


async def _make_agent(db_session, ws, mode="session"):
    created = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name=f"Memory Agent {mode}",
            description="test agent",
            system_prompt="You are a test agent.",
            model_provider="groq",
            model_name="llama-3.3-70b-versatile",
            temperature=0.2,
            max_tokens=256,
            config={"memory_mode": mode},
        ),
    )
    created["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, created["id"], created)
    return created


def _joined(calls, index):
    return "\n".join(content for _role, content in calls[index])


class TestChatWritesMemoryNextRunReadsIt:
    async def test_second_run_sees_first_run_turn(self, db_session, ws, monkeypatch):
        agent = await _make_agent(db_session, ws, mode="session")
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))

        first = await agent_runtime.run_agent(
            db_session, agent, "My favourite city is Paris.",
            session_id="s-memory-1", user_id="user-1",
        )
        assert first["status"] == "completed"

        entries = await memory_service.list_session_memory(
            db_session, "s-memory-1", agent_id=str(agent["id"])
        )
        assert [e["content"] for e in entries] == [
            "My favourite city is Paris.", first["output"],
        ]

        second = await agent_runtime.run_agent(
            db_session, agent, "What is my favourite city?",
            session_id="s-memory-1", user_id="user-1",
        )
        assert second["status"] == "completed"
        assert len(calls) == 2
        assert "My favourite city is Paris." in _joined(calls, 1)

    async def test_memory_off_stores_and_loads_nothing(self, db_session, ws, monkeypatch):
        agent = await _make_agent(db_session, ws, mode="off")
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))

        await agent_runtime.run_agent(
            db_session, agent, "My favourite city is Paris.",
            session_id="s-off-1", user_id="user-1",
        )
        await agent_runtime.run_agent(
            db_session, agent, "What is my favourite city?",
            session_id="s-off-1", user_id="user-1",
        )
        entries = await memory_service.list_session_memory(
            db_session, "s-off-1", agent_id=str(agent["id"])
        )
        assert entries == []
        assert "My favourite city is Paris." not in _joined(calls, 1)

    async def test_workspace_mode_reads_another_session(self, db_session, ws, monkeypatch):
        agent = await _make_agent(db_session, ws, mode="workspace")
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))

        await agent_runtime.run_agent(
            db_session, agent, "The project codename is Falcon.",
            session_id="s-ws-a", user_id="user-1",
        )
        await agent_runtime.run_agent(
            db_session, agent, "What is the project codename?",
            session_id="s-ws-b", user_id="user-1",
        )
        assert "The project codename is Falcon." in _joined(calls, 1)

    async def test_session_mode_does_not_leak_across_sessions(self, db_session, ws, monkeypatch):
        agent = await _make_agent(db_session, ws, mode="session")
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))

        await agent_runtime.run_agent(
            db_session, agent, "The project codename is Falcon.",
            session_id="s-a", user_id="user-1",
        )
        await agent_runtime.run_agent(
            db_session, agent, "What is the project codename?",
            session_id="s-b", user_id="user-1",
        )
        assert "The project codename is Falcon." not in _joined(calls, 1)

    async def test_consolidation_summary_is_loaded_as_context(self, db_session, ws, monkeypatch):
        agent = await _make_agent(db_session, ws, mode="session")
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))
        await memory_service.create_entry(
            db_session,
            MemoryEntryCreate(role="system", content="User prefers short answers.", memory_type="summary", session_id="s-sum-1"),
            workspace_id=ws["id"], agent_id=str(agent["id"]),
        )
        await agent_runtime.run_agent(
            db_session, agent, "Hi.", session_id="s-sum-1", user_id="user-1",
        )
        assert "User prefers short answers." in _joined(calls, 0)

    async def test_workspace_isolation_same_session_id(self, db_session, ws, test_user, monkeypatch):
        from app.schemas.workspace import WorkspaceCreate
        from app.services import workspace_service

        other_ws = await workspace_service.create_workspace(
            db_session,
            WorkspaceCreate(name="Phase8 Memory WS 2", description="isolation"),
            owner=test_user,
        )
        agent_a = await _make_agent(db_session, ws, mode="session")
        agent_b = await _make_agent(db_session, other_ws, mode="session")
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))

        await agent_runtime.run_agent(
            db_session, agent_a, "Secret word is Mango.",
            session_id="s-shared", user_id="user-1",
        )
        await agent_runtime.run_agent(
            db_session, agent_b, "What is the secret word?",
            session_id="s-shared", user_id="user-1",
        )
        assert "Secret word is Mango." not in _joined(calls, 1)


class TestExecutionPathStoresMemory:
    async def test_execute_start_run_writes_memory_under_execution_session(self, db_session, ws, monkeypatch):
        from app.schemas.agent import AgentExecutionCreate
        from app.services import execution_engine

        agent = await _make_agent(db_session, ws, mode="session")
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))

        execution = await agent_service.create_execution(
            db_session, agent["id"],
            AgentExecutionCreate(input_data={"input": "My favourite city is Paris."}),
            user_id="user-1",
        )
        execution = await agent_service.start_execution(db_session, execution)
        await execution_engine.run_agent_execution(db_session, str(execution["id"]))

        fresh = await agent_service.get_execution_by_id(db_session, execution["id"])
        assert fresh["status"] == "completed"
        entries = await memory_service.list_session_memory(
            db_session, str(execution["session_id"]), agent_id=str(agent["id"])
        )
        assert len(entries) == 2
        assert entries[0]["role"] == "user"
        assert entries[0]["content"] == "My favourite city is Paris."
        assert entries[1]["role"] == "assistant"

        await agent_runtime.run_agent(
            db_session, agent, "What did I just ask?",
            session_id=str(execution["session_id"]), user_id="user-1",
        )
        assert len(calls) == 2
        assert "My favourite city is Paris." in _joined(calls, 1)


class TestRunsApiMemoryLink:
    async def test_two_http_runs_share_memory(self, client: AsyncClient, auth_headers, db_session, ws, monkeypatch, test_user):
        agent = await _make_agent(db_session, ws, mode="session")
        calls: list = []
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", _fake_reply(calls))
        url = f"/api/v1/workspaces/{ws['id']}/agents/{agent['id']}/runs"

        first = await client.post(url, json={"input": "Remember the number 42.", "session_id": "s-http-1", "mode": "sync"}, headers=auth_headers)
        assert first.status_code == 200, first.text
        assert first.json()["status"] == "completed"
        second = await client.post(url, json={"input": "What number?", "session_id": "s-http-1", "mode": "sync"}, headers=auth_headers)
        assert second.status_code == 200, second.text
        assert "Remember the number 42." in _joined(calls, 1)

        listing = await client.get(
            f"/api/v1/workspaces/{ws['id']}/memory/sessions/s-http-1", headers=auth_headers
        )
        assert listing.status_code == 200
        assert len(listing.json()) >= 2
