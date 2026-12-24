"""T15: the MCP chat tool takes an optional workspace_id and records under it.

Scoped chat: the gateway run and the llm_calls row carry the workspace
id, so the call shows up in that workspace's telemetry events and in
its cost dashboard. Unscoped chat keeps working exactly as before, but
the call is recorded with workspace_id null, the result says so, and
the tool description says plainly that unscoped chats do not appear
in workspace telemetry. A caller who is not a member of the workspace
is refused, like the other tools.
"""

import pytest

from app.core.enums import LLMProvider
from app.schemas.mcp import ProviderConfigCreate
from app.services import mcp_server, mcp_service, provider_service, run_store


def _transport_fake(content="scoped answer", prompt=10, completion=5):
    """Fake provider HTTP call, so the real gateway writes real ledger rows."""

    async def fake_call(api_key, messages, model, temperature, max_tokens, base_url="https://api.groq.com/openai/v1", **kwargs):
        return {
            "choices": [{"message": {"role": "assistant", "content": f"{content} from {model}"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        }

    return fake_call


async def _setup_fake_provider(db, monkeypatch):
    await provider_service.upsert_provider_config(
        db,
        ProviderConfigCreate(provider=LLMProvider.GROQ, api_key="<redacted>", base_url="https://api.groq.com/openai/v1"),
    )
    monkeypatch.setattr(
        mcp_service, "_call_openai_compatible",
        _transport_fake(),
    )


def _ledger_calls(db):
    return db.query(mcp_service.LLM_CALLS)


class TestT15ScopedChat:
    async def test_scoped_chat_records_under_workspace(
        self, client, auth_headers, test_workspace, test_user, db_session, monkeypatch
    ):
        await _setup_fake_provider(db_session, monkeypatch)
        monkeypatch.setattr(mcp_server, "make_db", lambda: db_session)
        ws = test_workspace["id"]
        token = mcp_server.current_mcp_user_id.set(test_user["id"])
        try:
            result = await mcp_server.chat(
                "What is the refund window?",
                model="llama-3.3-70b-versatile",
                workspace_id=ws,
            )
        finally:
            mcp_server.current_mcp_user_id.reset(token)

        assert result["response"] == "scoped answer from llama-3.3-70b-versatile"
        assert result["scope"] == "scoped"
        assert result["workspace_id"] == ws

        # The ledger row carries the workspace id.
        calls = _ledger_calls(db_session)
        assert len(calls) == 1
        assert calls[0]["workspace_id"] == ws
        assert calls[0]["total_tokens"] == 15

        # The gateway run row carries it too.
        runs = db_session.query(run_store.RUNS)
        assert len(runs) == 1
        assert runs[0]["workspace_id"] == ws

        # It appears in that workspace's cost dashboard.
        costs = await client.get(
            f"/api/v1/mcp/costs?workspace_id={ws}", headers=auth_headers
        )
        assert costs.status_code == 200, costs.text
        summary = costs.json()["summary"]
        assert summary["total_calls"] == 1
        assert summary["total_tokens"] == 15
        # Sub-cent precision (#411): the summary keeps the ledger
        # row's real cost instead of rounding it to 0.0 at 4 decimals.
        assert calls[0]["cost_usd"] > 0
        assert summary["total_cost_usd"] == round(calls[0]["cost_usd"], 8)
        assert summary["total_cost_usd"] > 0

        # And in that workspace's telemetry, found by its run id.
        run_id = calls[0]["execution_id"]
        events = await client.get(
            f"/api/v1/workspaces/{ws}/events?execution_id={run_id}",
            headers=auth_headers,
        )
        assert events.status_code == 200, events.text
        assert len(events.json()) == 1
        event = events.json()[0]
        assert event["event_name"] == "agent_run_completed"
        assert event["attributes"]["agent_name"] == "gateway chat"
        assert event["attributes"]["run_id"] == run_id

    async def test_unscoped_chat_records_null_and_is_labelled(
        self, client, auth_headers, test_workspace, test_user, db_session, monkeypatch
    ):
        await _setup_fake_provider(db_session, monkeypatch)
        monkeypatch.setattr(mcp_server, "make_db", lambda: db_session)
        ws = test_workspace["id"]
        token = mcp_server.current_mcp_user_id.set(test_user["id"])
        try:
            result = await mcp_server.chat(
                "What is the refund window?",
                model="llama-3.3-70b-versatile",
            )
        finally:
            mcp_server.current_mcp_user_id.reset(token)

        # Still works exactly as before, same shape plus the scope label.
        assert result["response"] == "scoped answer from llama-3.3-70b-versatile"
        assert result["model"] == "llama-3.3-70b-versatile"
        assert result["usage"]["total_tokens"] == 15
        assert "cost_usd" in result
        assert result["scope"] == "unscoped"
        assert result["workspace_id"] is None

        # Recorded with workspace_id null.
        calls = _ledger_calls(db_session)
        assert len(calls) == 1
        assert calls[0]["workspace_id"] is None

        # So it appears in no workspace's cost or telemetry.
        costs = await client.get(
            f"/api/v1/mcp/costs?workspace_id={ws}", headers=auth_headers
        )
        assert costs.status_code == 200, costs.text
        assert costs.json()["summary"]["total_calls"] == 0
        events = await client.get(
            f"/api/v1/workspaces/{ws}/events", headers=auth_headers
        )
        assert events.status_code == 200, events.text
        assert events.json() == []

    async def test_non_member_chat_refused(
        self, client, auth_headers, test_workspace, second_user, db_session, monkeypatch
    ):
        await _setup_fake_provider(db_session, monkeypatch)
        monkeypatch.setattr(mcp_server, "make_db", lambda: db_session)
        ws = test_workspace["id"]
        token = mcp_server.current_mcp_user_id.set(second_user["id"])
        try:
            result = await mcp_server.chat(
                "What is the refund window?",
                model="llama-3.3-70b-versatile",
                workspace_id=ws,
            )
        finally:
            mcp_server.current_mcp_user_id.reset(token)

        assert result["ok"] is False
        assert "no access" in result["error"]
        # Nothing was recorded for that workspace.
        assert _ledger_calls(db_session) == []

    def test_tool_description_says_unscoped_chats_skip_workspace_telemetry(self):
        description = " ".join((mcp_server.chat.__doc__ or "").split()).lower()
        assert "unscoped" in description
        assert "do not appear in workspace telemetry" in description
