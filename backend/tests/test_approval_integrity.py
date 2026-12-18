"""Approval integrity: stale-state re-check and concurrent routing.

Issue #367 plus the stale approval gap: a decision must land on its
own run and its own park, a read-only tool that became a write tool
while parked must not execute on the old approval, and a tool or
policy change during the park forces a fresh approval instead of a
write on stale assumptions.
"""

import asyncio
import copy
import json

import pytest

from app.core.collections import CONNECTOR_APPROVALS
from app.core.db import FirestoreDB, now_iso, stamp
from app.core.enums import AgentStatus, ToolAuthType, ToolType
from app.schemas.agent import AgentCreate
from app.schemas.tool import ToolCreate
from app.services import (
    agent_runtime,
    agent_service,
    approval_service,
    connector_approval_service,
    execution_engine,
    run_store,
    tool_service,
)
from tests.gateway_fake import record_ledger_row


def _raw(content="", tool_calls=None):
    return {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "message": {"role": "assistant", "content": content,
                    "tool_calls": tool_calls or []},
        "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                  "total_tokens": 15},
        "cost_usd": 0.0001,
    }


def _call(name, args, call_id="call-1"):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Approval WS", description="approval tests"),
        owner=test_user,
    )


@pytest.fixture
async def calculator(db_session: FirestoreDB, ws: dict):
    return await tool_service.create_tool(
        db_session,
        ToolCreate(
            name="Calculator", slug="calculator",
            description="Evaluate an arithmetic expression.",
            tool_type=ToolType.BUILTIN, source="builtin",
            schema_definition={
                "type": "object",
                "properties": {"expression": {"type": "string"}},
                "required": ["expression"],
            },
            auth_type=ToolAuthType.NONE, is_public=False,
        ),
        workspace_id=ws["id"],
    )


@pytest.fixture
async def agent(db_session: FirestoreDB, ws: dict, calculator: dict):
    created = await agent_service.create_agent(
        db_session, ws["id"],
        AgentCreate(
            name="Approval Agent", description="test agent",
            system_prompt="Use the calculator.",
            model_provider="groq", model_name="llama-3.3-70b-versatile",
            temperature=0.2, max_tokens=256,
            tool_ids=[calculator["id"]],
        ),
    )
    created["status"] = AgentStatus.ACTIVE.value
    created["config"] = {"guardrails": {"approval_required_tools": ["calculator"]}}
    db_session.set(agent_service.AGENTS, created["id"], created)
    return created


def _gateway(monkeypatch, script):
    calls = {"n": 0}

    async def fake_raw(db, request, **kwargs):
        calls["n"] += 1
        assert calls["n"] <= len(script), f"unexpected model call {calls['n']}"
        resp = script[calls["n"] - 1]
        record_ledger_row(db, request, resp, kwargs)
        return resp

    monkeypatch.setattr(
        agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw
    )
    return calls


async def _park(db_session, agent, expression="1+1"):
    result = await agent_runtime.run_agent(
        db_session, agent, f"Compute {expression}"
    )
    assert result["status"] == "awaiting_approval", result
    run = await run_store.get_run(db_session, result["run_id"])
    assert run["pending_approval"]["approval_id"]
    assert run["pending_approval"]["state_fingerprint"]["combined"]
    return run


# ─── Fingerprint unit tests ─────────────────────────────────────


def test_fingerprint_read_only_becoming_write_is_drift():
    agent = {"id": "a1", "workspace_id": "w1", "config": {}}
    read_tool = {
        "id": "t1", "slug": "lookup", "version": 1,
        "parameters": {"url": "https://example.com", "method": "GET"},
    }
    stored = approval_service.state_fingerprint(read_tool, agent, {"q": "x"})
    assert stored["read_only"] is True
    write_tool = copy.deepcopy(read_tool)
    write_tool["parameters"]["method"] = "POST"
    write_tool["version"] = 2
    current = approval_service.state_fingerprint(write_tool, agent, {"q": "x"})
    reasons = approval_service.drift_reasons(stored, current)
    assert any("read-only" in r for r in reasons), reasons


def test_fingerprint_mcp_readonly_hint_is_not_read_only():
    tool = {
        "id": "t1", "slug": "mcp-tool", "version": 1,
        "parameters": {"mcp_server_id": "s1"},
        "annotations": {"readOnlyHint": True},
    }
    assert approval_service.is_read_only_tool(tool) is False


def test_fingerprint_policy_and_args_drift():
    tool = {"id": "t1", "slug": "calculator", "version": 1,
            "source": "builtin", "parameters": {}}
    agent = {"id": "a1", "workspace_id": "w1", "config": {}}
    stored = approval_service.state_fingerprint(tool, agent, {"x": 1})
    changed_agent = {"id": "a1", "workspace_id": "w1", "config": {
        "guardrails": {"approval_mode": "none"}}}
    current = approval_service.state_fingerprint(tool, changed_agent, {"x": 2})
    reasons = approval_service.drift_reasons(stored, current)
    assert any("policy" in r for r in reasons), reasons
    assert any("arguments" in r for r in reasons), reasons
    # Edit decisions carry fresh args from the approver: args alone
    # do not block an edit, tool and policy still do.
    edit_reasons = approval_service.drift_reasons(
        stored,
        approval_service.state_fingerprint(tool, agent, {"x": 2}),
        check_args=False,
    )
    assert edit_reasons == []


def test_claim_one_winner_and_recovery(db_session):
    assert approval_service.claim_decision(db_session, "ap1", "run1", "approve")
    assert not approval_service.claim_decision(db_session, "ap1", "run1", "approve")
    assert not approval_service.claim_decision(db_session, "ap1", "run2", "reject")
    # The exact stored decision redelivered after a crash may resume.
    assert approval_service.claim_decision(
        db_session, "ap1", "run1", "approve", recovery=True
    )


# ─── Agent run integration ──────────────────────────────────────


async def test_stale_tool_change_reparks_instead_of_executing(
    db_session, agent, calculator, monkeypatch
):
    _gateway(monkeypatch, [
        _raw(tool_calls=[_call("calculator", {"expression": "1+1"})]),
        _raw(content="The answer is 2."),
    ])
    run = await _park(db_session, agent)
    first_approval = run["pending_approval"]["approval_id"]

    # The tool definition moves while the run waits.
    tool = db_session.get(tool_service.TOOLS, calculator["id"])
    tool["version"] = 2
    db_session.set(tool_service.TOOLS, tool["id"], tool)

    result = await agent_runtime.continue_run(
        db_session, run, agent, user_id="approver",
        decision={"decision": "approve", "approval_id": first_approval,
                  "decided_by": "approver"},
    )
    assert result["status"] == "awaiting_approval", result
    fresh = await run_store.get_run(db_session, run["id"])
    assert fresh["pending_approval"]["approval_id"] != first_approval
    assert fresh["pending_approval"]["stale_reasons"]
    assert fresh["approval_decision"] is None
    steps = await run_store.list_steps(db_session, run["id"])
    assert any(s.get("status") == "stale_blocked" for s in steps)
    assert not any(
        s.get("kind") == "tool" and s.get("status") == "completed"
        for s in steps
    ), steps

    # Fresh approval against current state executes once.
    result2 = await agent_runtime.continue_run(
        db_session, fresh, agent, user_id="approver",
        decision={"decision": "approve",
                  "approval_id": fresh["pending_approval"]["approval_id"],
                  "decided_by": "approver"},
    )
    assert result2["status"] == "completed", result2
    steps = await run_store.list_steps(db_session, run["id"])
    tool_steps = [s for s in steps if s.get("kind") == "tool"]
    assert len(tool_steps) == 1 and tool_steps[0]["status"] == "completed"


async def test_wrong_approval_id_executes_nothing(
    db_session, agent, monkeypatch
):
    _gateway(monkeypatch, [
        _raw(tool_calls=[_call("calculator", {"expression": "2+2"})]),
        _raw(content="The answer is 4."),
    ])
    run = await _park(db_session, agent, "2+2")
    result = await agent_runtime.continue_run(
        db_session, copy.deepcopy(run), agent, user_id="approver",
        decision={"decision": "approve", "approval_id": "someone-elses-park",
                  "decided_by": "approver"},
    )
    assert result["status"] == "awaiting_approval"
    assert "different approval" in result["error"]
    steps = await run_store.list_steps(db_session, run["id"])
    assert not any(s.get("kind") == "tool" for s in steps)

    ok = await agent_runtime.continue_run(
        db_session, run, agent, user_id="approver",
        decision={"decision": "approve",
                  "approval_id": run["pending_approval"]["approval_id"],
                  "decided_by": "approver"},
    )
    assert ok["status"] == "completed", ok


async def test_concurrent_runs_decisions_route_to_own_run(
    db_session, agent, monkeypatch
):
    _gateway(monkeypatch, [
        _raw(tool_calls=[_call("calculator", {"expression": "1+1"}, "c1")]),
        _raw(tool_calls=[_call("calculator", {"expression": "3+3"}, "c2")]),
        _raw(content="Approved run done."),
        _raw(content="Rejected run done."),
    ])
    run_a = await _park(db_session, agent, "1+1")
    run_b = await _park(db_session, agent, "3+3")
    approval_a = run_a["pending_approval"]["approval_id"]
    approval_b = run_b["pending_approval"]["approval_id"]
    assert approval_a != approval_b

    result_a, result_b = await asyncio.gather(
        agent_runtime.continue_run(
            db_session, run_a, agent, user_id="approver",
            decision={"decision": "approve",
                      "approval_id": approval_a,
                      "decided_by": "approver"},
        ),
        agent_runtime.continue_run(
            db_session, run_b, agent, user_id="approver",
            decision={"decision": "reject", "note": "not now",
                      "approval_id": approval_b,
                      "decided_by": "approver"},
        ),
    )
    assert result_a["status"] == "completed", result_a
    assert result_b["status"] == "completed", result_b
    steps_a = await run_store.list_steps(db_session, run_a["id"])
    steps_b = await run_store.list_steps(db_session, run_b["id"])
    assert any(s.get("kind") == "tool" and s.get("status") == "completed"
               for s in steps_a)
    assert any(s.get("kind") == "tool" and s.get("status") == "rejected"
               for s in steps_b)
    fresh_a = await run_store.get_run(db_session, run_a["id"])
    fresh_b = await run_store.get_run(db_session, run_b["id"])
    assert fresh_a["last_approval"]["decision"] == "approve"
    assert fresh_b["last_approval"]["decision"] == "reject"
    assert fresh_a["last_approval"]["approval_id"] == approval_a
    assert fresh_b["last_approval"]["approval_id"] == approval_b


async def test_duplicate_decision_same_run_executes_once(
    db_session, agent, monkeypatch
):
    _gateway(monkeypatch, [
        _raw(tool_calls=[_call("calculator", {"expression": "5+5"})]),
        _raw(content="The answer is 10."),
    ])
    run = await _park(db_session, agent, "5+5")
    approval_id = run["pending_approval"]["approval_id"]
    results = await asyncio.gather(
        agent_runtime.continue_run(
            db_session, copy.deepcopy(run), agent, user_id="approver",
            decision={"decision": "approve", "approval_id": approval_id,
                      "decided_by": "approver", "decided_at": "t1"},
        ),
        agent_runtime.continue_run(
            db_session, copy.deepcopy(run), agent, user_id="approver2",
            decision={"decision": "approve", "approval_id": approval_id,
                      "decided_by": "approver2", "decided_at": "t2"},
        ),
    )
    statuses = sorted(r["status"] for r in results)
    assert statuses == ["awaiting_approval", "completed"], results
    steps = await run_store.list_steps(db_session, run["id"])
    tool_steps = [s for s in steps if s.get("kind") == "tool"]
    assert len(tool_steps) == 1, steps


async def test_expired_approval_never_executes_beside_live_one(
    db_session, agent, monkeypatch
):
    _gateway(monkeypatch, [
        _raw(tool_calls=[_call("calculator", {"expression": "1+1"}, "c1")]),
        _raw(tool_calls=[_call("calculator", {"expression": "2+2"}, "c2")]),
        _raw(content="Live run done."),
    ])
    expired = await _park(db_session, agent, "1+1")
    live = await _park(db_session, agent, "2+2")
    expired["pending_approval"]["expires_at"] = "2000-01-01T00:00:00+00:00"
    run_store.save_run(db_session, expired)

    result_expired, result_live = await asyncio.gather(
        agent_runtime.continue_run(
            db_session, expired, agent, user_id="approver",
            decision={"decision": "approve",
                      "approval_id": expired["pending_approval"]["approval_id"],
                      "decided_by": "approver"},
        ),
        agent_runtime.continue_run(
            db_session, live, agent, user_id="approver",
            decision={"decision": "approve",
                      "approval_id": live["pending_approval"]["approval_id"],
                      "decided_by": "approver"},
        ),
    )
    assert "expired" in result_expired["error"]
    assert result_live["status"] == "completed", result_live
    steps = await run_store.list_steps(db_session, expired["id"])
    assert not any(s.get("kind") == "tool" for s in steps)


# ─── Workflow tool node ─────────────────────────────────────────


async def test_workflow_tool_stale_reparks(db_session, ws, calculator):
    node = {"id": "node-1", "config": {
        "tools_requiring_approval": ["calculator"]}}
    args = {"expression": "1+1"}
    old_fp = approval_service.state_fingerprint(
        calculator, execution_engine._workflow_tool_agent_context(node), args
    )
    changed = copy.deepcopy(calculator)
    changed["version"] = 2
    execution = stamp({
        "workflow_id": "wf-1", "workspace_id": ws["id"],
        "status": "running",
        "snapshot": {
            "pending_tool": {
                "node_id": "node-1", "tool_id": str(calculator["id"]),
                "tool": "calculator", "args": args, "reason": "test",
                "approval_id": "old-approval",
                "state_fingerprint": old_fp,
            },
            "pending_tool_decision": {"decision": "approve"},
            "completed_nodes": [],
        },
    })
    db_session.add("workflow_executions", execution)
    result = await execution_engine._run_workflow_tool(
        db_session, {"workspace_id": ws["id"]}, execution, node,
        changed, args, {},
    )
    assert result["_parked"] is True, result
    assert result["pending_approval"]["stale_reasons"]
    snap = execution["snapshot"]
    assert "pending_tool_decision" not in snap
    assert snap["pending_tool"]["approval_id"] != "old-approval"


# ─── Connector approval ─────────────────────────────────────────


def _connector_row(db_session, ws, fingerprint):
    row = stamp({
        "workspace_id": ws["id"], "connection_id": "conn-1",
        "connector_id": "http", "action_name": "send",
        "params": {"msg": "hi"},
        "params_hash": connector_approval_service._params_hash({"msg": "hi"}),
        "state_fingerprint": fingerprint,
        "status": "pending", "requested_by": "requester",
        "decided_by": None, "expires_at": "2999-01-01T00:00:00Z",
        "decided_at": None, "result": None,
    })
    db_session.add(CONNECTOR_APPROVALS, row)
    return row


async def test_connector_approval_stale_connection_blocked(
    db_session, ws, monkeypatch
):
    connection = {"id": "conn-1", "connector_id": "http",
                  "status": "connected", "encrypted_credentials": "blob-a"}
    fingerprint = connector_approval_service._connection_fingerprint(
        connection, "send", True
    )
    row = _connector_row(db_session, ws, fingerprint)
    rotated = dict(connection, encrypted_credentials="blob-b")
    monkeypatch.setattr(
        connector_approval_service.connector_service, "get_connection",
        lambda db, workspace_id, connection_id: rotated,
    )
    monkeypatch.setattr(
        connector_approval_service.connector_service, "action_is_write",
        lambda db, workspace_id, connection_id, action_name: True,
    )
    ran = {"n": 0}

    async def fake_run(*args, **kwargs):
        ran["n"] += 1
        return {"ok": True}

    monkeypatch.setattr(
        connector_approval_service.connector_service, "run_action", fake_run
    )
    with pytest.raises(connector_approval_service.ConnectorApprovalError):
        await connector_approval_service.decide(
            db_session, ws["id"], row["id"], approve=True, user_id="approver"
        )
    assert ran["n"] == 0
    stored = db_session.get(CONNECTOR_APPROVALS, row["id"])
    assert stored["status"] == "stale"


async def test_connector_approval_runs_once(db_session, ws, monkeypatch):
    connection = {"id": "conn-1", "connector_id": "http",
                  "status": "connected", "encrypted_credentials": "blob-a"}
    fingerprint = connector_approval_service._connection_fingerprint(
        connection, "send", True
    )
    row = _connector_row(db_session, ws, fingerprint)
    monkeypatch.setattr(
        connector_approval_service.connector_service, "get_connection",
        lambda db, workspace_id, connection_id: connection,
    )
    monkeypatch.setattr(
        connector_approval_service.connector_service, "action_is_write",
        lambda db, workspace_id, connection_id, action_name: True,
    )
    ran = {"n": 0}

    async def fake_run(*args, **kwargs):
        ran["n"] += 1
        return {"ok": True, "result": {"sent": True}}

    monkeypatch.setattr(
        connector_approval_service.connector_service, "run_action", fake_run
    )
    decided = await connector_approval_service.decide(
        db_session, ws["id"], row["id"], approve=True, user_id="approver"
    )
    assert decided["status"] == "completed"
    with pytest.raises(connector_approval_service.ConnectorApprovalError):
        await connector_approval_service.decide(
            db_session, ws["id"], row["id"], approve=True, user_id="approver"
        )
    assert ran["n"] == 1
    assert now_iso()
