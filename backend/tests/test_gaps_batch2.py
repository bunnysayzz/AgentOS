"""100-gaps batch 2: typed handoff, tool verification, failure-to-test
with trajectory checks, replay lineage, visible memory inbox."""

import pytest

from app.schemas.memory import MemoryEntryCreate
from app.services import eval_service, guardrails, memory_service, run_store


def test_tool_claims_flagged_when_no_tool_ran():
    tools = [{"slug": "send_email", "name": "Send Email"}]
    problems = guardrails.verify_tool_claims(
        "I sent the email to the customer.", tools, []
    )
    assert problems and "no tool call succeeded" in problems[0]


def test_tool_claims_ok_when_tool_ran_and_no_tools_no_flag():
    tools = [{"slug": "send_email", "name": "Send Email"}]
    calls = [{"tool": "send_email", "ok": True}]
    assert guardrails.verify_tool_claims("I sent it using send_email.", tools, calls) == []
    # Writing is not a tool action, and a tool-less agent is never flagged.
    assert guardrails.verify_tool_claims("I created a summary for you.", tools, []) == []
    assert guardrails.verify_tool_claims("I sent the email.", [], []) == []


def test_named_tool_claim_without_call_flagged():
    tools = [{"slug": "web_search", "name": "Web Search"}]
    problems = guardrails.verify_tool_claims(
        "Using web_search I found three results.", tools,
        [{"tool": "calculator", "ok": True}],
    )
    assert any("web_search" in p for p in problems)


def test_trajectory_check_missing_and_forbidden():
    tc = {"expected_tools": ["search", "send"], "forbidden_tools": ["delete"]}
    ok = eval_service.check_trajectory(tc, ["search", "send"])
    assert ok["passed"] is True
    bad = eval_service.check_trajectory(tc, ["search", "delete"])
    assert bad["passed"] is False
    assert bad["missing_tools"] == ["send"]
    assert bad["forbidden_tools_used"] == ["delete"]


def test_case_from_run_reuses_suite_and_captures_trajectory(db_session, test_workspace):
    ws = test_workspace["id"]
    run = {
        "id": "run-1", "status": "failed", "input": "refund order 9",
        "tool_calls": [
            {"tool": "lookup_order", "ok": True},
            {"tool": "refund", "ok": False},
        ],
    }
    first = eval_service.create_case_from_run(db_session, ws, run)
    second = eval_service.create_case_from_run(db_session, ws, run)
    assert first["suite_id"] == second["suite_id"]
    assert first["suite_name"] == "Regression from runs"
    case = first["test_case"]
    assert case["input"] == "refund order 9"
    assert case["expected_tools"] == ["lookup_order"]
    assert case["source_run_id"] == "run-1"
    # A failed run's own output is never copied as ground truth.
    assert case["expected_output"] is None


def test_case_from_run_rejects_other_workspace_suite(db_session, test_workspace):
    suite = eval_service.create_eval_suite(db_session, "other-ws", "S", "")
    with pytest.raises(Exception):
        eval_service.create_case_from_run(
            db_session, test_workspace["id"],
            {"id": "r", "input": "x", "tool_calls": []},
            suite_id=str(suite["id"]),
        )


@pytest.mark.asyncio
async def test_memory_inbox_pending_hidden_from_search_until_approved(db_session, test_workspace):
    ws = test_workspace["id"]
    entry = await memory_service.create_entry(
        db_session,
        MemoryEntryCreate(role="user", content="Customer prefers email receipts",
                          memory_type="fact", session_id="s1"),
        workspace_id=ws, proposed=True,
    )
    assert entry["review_status"] == "pending"
    assert await memory_service.search_memory(db_session, "email receipts", workspace_id=ws) == []
    await memory_service.update_entry(db_session, entry, {"review_status": "approved"})
    found = await memory_service.search_memory(db_session, "email receipts", workspace_id=ws)
    assert [r["id"] for r in found] == [entry["id"]]
    await memory_service.update_entry(db_session, entry, {"review_status": "rejected"})
    assert await memory_service.search_memory(db_session, "email receipts", workspace_id=ws) == []


@pytest.mark.asyncio
async def test_memory_pin_survives_clear_and_edit_stamps(db_session, test_workspace):
    ws = test_workspace["id"]
    pinned = await memory_service.create_entry(
        db_session,
        MemoryEntryCreate(role="user", content="Never refund over 100 without approval",
                          memory_type="fact", session_id="s2", pinned=True),
        workspace_id=ws,
    )
    await memory_service.create_entry(
        db_session,
        MemoryEntryCreate(role="user", content="hello", session_id="s2"),
        workspace_id=ws,
    )
    deleted = await memory_service.clear_session(db_session, "s2", workspace_id=ws)
    assert deleted == 1
    rows = await memory_service.list_session_memory(db_session, "s2", workspace_id=ws)
    assert [r["id"] for r in rows] == [pinned["id"]]
    updated = await memory_service.update_entry(
        db_session, pinned, {"content": "Never refund over 50 without approval"}
    )
    assert updated["edited_at"] and "50" in updated["content"]


def test_public_run_carries_handoff_replay_and_verification():
    run = {
        "id": "r2", "status": "completed", "replay_of": "r1",
        "handoff": {"to_agent": "Writer", "task": "draft", "constraints": ["short"]},
        "tool_verification": {"checked": True, "tools_called": ["search"], "problems": []},
    }
    public = run_store.public_run(run, steps=[{
        "seq": 1, "kind": "handoff", "status": "completed",
        "handoff": {"to_agent": "Writer", "task": "draft"},
    }])
    assert public["replay_of"] == "r1"
    assert public["handoff"]["to_agent"] == "Writer"
    assert public["tool_verification"]["checked"] is True
    assert public["steps"][0]["handoff"]["task"] == "draft"


def test_delegate_schema_is_typed_handoff():
    from app.services.supervisor_service import _delegate_schema

    schema = _delegate_schema({"agent_name": "Writer", "role": "writer", "tool_name": "delegate_to_writer"})
    props = schema["function"]["parameters"]["properties"]
    for field in ("task", "context", "constraints", "expected_output", "artifacts"):
        assert field in props
