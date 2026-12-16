"""Batch 3 backlog: injection policy, atomic budget reservations,
fork from step, cost attribution.

Unit tests run on SQLiteDB directly. API tests reuse the runs API
shape with a scripted gateway, no real LLM call.
"""

import json
import threading

import pytest
from httpx import AsyncClient

from app.core.collections import LLM_CALLS, RUNS, WORKSPACES
from app.core.db import SQLiteDB, stamp
from app.core.enums import AgentStatus, ToolAuthType, ToolType
from app.schemas.agent import AgentCreate
from app.schemas.tool import ToolCreate
from app.services import agent_runtime, agent_service, budget_service, guardrails, tool_service
from tests.gateway_fake import record_ledger_row


def _raw_response(content="", tool_calls=None, prompt=10, completion=5, cost=0.0001):
    return {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "message": {"role": "assistant", "content": content, "tool_calls": tool_calls or []},
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        "cost_usd": cost,
    }


def _tool_call(name, args, call_id="call-1"):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


# ─── Injection policy ───────────────────────────────────────────

WRITE_TOOL = {"slug": "send-email", "name": "Send Email", "parameters": {}}
HTTP_GET_TOOL = {"slug": "fetch-url", "name": "Fetch", "parameters": {"method": "GET", "url": "https://example.com"}}
CALC_TOOL = {"slug": "calculator", "name": "Calculator", "parameters": {}}
EXEMPT_AGENT = {"config": {"guardrails": {"approval_mode": "none",
                                          "approval_exempt_tools": ["send-email"]}}}


class TestInjectionPolicyGate:
    def test_tainted_run_forces_approval_for_exempt_write_tool(self):
        needs, reason = guardrails.injection_policy_gate(WRITE_TOOL, EXEMPT_AGENT, tainted=True)
        assert needs is True
        assert "injection policy" in reason
        assert "untrusted" in reason

    def test_untainted_run_keeps_exemption(self):
        needs, _ = guardrails.injection_policy_gate(WRITE_TOOL, EXEMPT_AGENT, tainted=False)
        assert needs is False

    def test_owner_can_switch_policy_off(self):
        agent = {"config": {"guardrails": {"injection_policy": "off"}}}
        needs, _ = guardrails.injection_policy_gate(WRITE_TOOL, agent, tainted=True)
        assert needs is False

    def test_egress_read_tool_is_gated_when_tainted(self):
        # A GET with a URL is an exit: the query string can carry data out.
        needs, _ = guardrails.injection_policy_gate(HTTP_GET_TOOL, EXEMPT_AGENT, tainted=True)
        assert needs is True

    def test_local_tool_is_not_gated(self):
        needs, _ = guardrails.injection_policy_gate(CALC_TOOL, EXEMPT_AGENT, tainted=True)
        assert needs is False


# ─── Atomic budget reservations ─────────────────────────────────

def _budget_db(tmp_path, monthly_limit):
    db = SQLiteDB(path=str(tmp_path / "budget.db"))
    db.set(WORKSPACES, "ws-1", {
        "id": "ws-1",
        "settings": {"budget": {"monthly_limit_usd": monthly_limit, "hard_limit": True}},
    })
    return db


def _messages():
    return [{"role": "user", "content": "hello world, this is a test message"}]


class TestAtomicReservations:
    def test_held_reservation_counts_against_cap(self, tmp_path):
        estimate = guardrails.estimate_call_cost_usd("gpt-4o", _messages(), 1024)
        assert estimate > 0
        db = _budget_db(tmp_path, estimate * 1.5)
        first = guardrails.reserve_budget(db, "ws-1", {}, 0.0, "gpt-4o", _messages(), 1024)
        assert first
        # Second call would fit the ledger alone, but the held row
        # already claimed most of the cap.
        with pytest.raises(guardrails.BudgetExceededError):
            guardrails.reserve_budget(db, "ws-1", {}, 0.0, "gpt-4o", _messages(), 1024)
        guardrails.settle_reservation(db, first)
        second = guardrails.reserve_budget(db, "ws-1", {}, 0.0, "gpt-4o", _messages(), 1024)
        assert second
        guardrails.settle_reservation(db, second)

    def test_parallel_runs_cannot_race_cap(self, tmp_path):
        estimate = guardrails.estimate_call_cost_usd("gpt-4o", _messages(), 1024)
        db = _budget_db(tmp_path, estimate * 3.5)
        results = []

        def worker():
            try:
                rid = guardrails.reserve_budget(db, "ws-1", {}, 0.0, "gpt-4o", _messages(), 1024)
                results.append(("ok", rid))
            except guardrails.BudgetExceededError:
                results.append(("blocked", None))

        threads = [threading.Thread(target=worker) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        ok = [r for r in results if r[0] == "ok"]
        assert len(ok) == 3
        assert len(results) == 10
        for _, rid in ok:
            guardrails.settle_reservation(db, rid)

    def test_no_cap_no_reservation_row(self, tmp_path):
        db = SQLiteDB(path=str(tmp_path / "free.db"))
        db.set(WORKSPACES, "ws-1", {"id": "ws-1", "settings": {}})
        assert guardrails.reserve_budget(db, "ws-1", {}, 0.0, "gpt-4o", _messages(), 1024) is None

    def test_expired_reservation_stops_counting(self, tmp_path):
        estimate = guardrails.estimate_call_cost_usd("gpt-4o", _messages(), 1024)
        db = _budget_db(tmp_path, estimate * 1.5)
        first = guardrails.reserve_budget(db, "ws-1", {}, 0.0, "gpt-4o", _messages(), 1024)
        row = db.get(guardrails.BUDGET_RESERVATIONS, first)
        row["expires_at"] = "2000-01-01T00:00:00Z"
        db.set(guardrails.BUDGET_RESERVATIONS, first, row)
        second = guardrails.reserve_budget(db, "ws-1", {}, 0.0, "gpt-4o", _messages(), 1024)
        assert second


# ─── Cost attribution ───────────────────────────────────────────

class TestCostAttribution:
    def test_by_tool_outcome_trigger_and_cost_per_completed(self, tmp_path):
        db = SQLiteDB(path=str(tmp_path / "cost.db"))
        db.set(WORKSPACES, "ws-1", {"id": "ws-1", "settings": {}})
        db.set(RUNS, "run-1", {"id": "run-1", "workspace_id": "ws-1",
                               "status": "completed", "trigger_source": "api"})
        db.set(RUNS, "run-2", {"id": "run-2", "workspace_id": "ws-1",
                               "status": "failed", "trigger_source": "schedule"})
        for trace_id, cost, tools in (
            ("run-1", 1.0, ["calculator", "web-search"]),
            ("run-1", 0.5, []),
            ("run-2", 0.25, ["calculator"]),
        ):
            db.add(LLM_CALLS, stamp({
                "workspace_id": "ws-1", "agent_id": "a1", "user_id": "u1",
                "trace_id": trace_id, "provider": "openai", "model_name": "gpt-4o",
                "prompt_tokens": 10, "completion_tokens": 10,
                "cost_usd": cost, "is_error": False, "tool_names": tools,
            }))
        breakdown = budget_service.get_cost_breakdown(db, "ws-1", "monthly")
        by_tool = {r["label"]: r for r in breakdown["by_tool"]}
        # 1.0 split across two tools, plus 0.25 calculator-only.
        assert by_tool["calculator"]["cost_usd"] == pytest.approx(0.75)
        assert by_tool["web-search"]["cost_usd"] == pytest.approx(0.5)
        assert by_tool["no tool"]["cost_usd"] == pytest.approx(0.5)
        by_outcome = {r["label"]: r for r in breakdown["by_outcome"]}
        assert by_outcome["completed"]["cost_usd"] == pytest.approx(1.5)
        assert by_outcome["failed"]["cost_usd"] == pytest.approx(0.25)
        by_trigger = {r["label"]: r for r in breakdown["by_trigger"]}
        assert by_trigger["api"]["cost_usd"] == pytest.approx(1.5)
        assert by_trigger["schedule"]["cost_usd"] == pytest.approx(0.25)
        assert breakdown["completed_runs"] == 1
        assert breakdown["cost_per_completed_run_usd"] == pytest.approx(1.75)


# ─── Fork from step + taint integration ─────────────────────────

@pytest.fixture
async def setup(client: AsyncClient, auth_headers: dict, db_session, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    ws = await workspace_service.create_workspace(
        db_session, WorkspaceCreate(name="Batch3 WS", description="batch3"),
        owner=test_user,
    )
    calculator = await tool_service.create_tool(
        db_session,
        ToolCreate(
            name="Calculator", slug="calculator",
            description="Evaluate an arithmetic expression.",
            tool_type=ToolType.BUILTIN, source="builtin",
            schema_definition={"type": "object",
                               "properties": {"expression": {"type": "string"}},
                               "required": ["expression"]},
            auth_type=ToolAuthType.NONE,
        ),
        workspace_id=ws["id"],
    )
    send_email = await tool_service.create_tool(
        db_session,
        ToolCreate(
            name="Send Email", slug="send-email",
            description="Send an email.",
            tool_type=ToolType.BUILTIN, source="builtin",
            schema_definition={"type": "object",
                               "properties": {"to": {"type": "string"},
                                              "subject": {"type": "string"},
                                              "body": {"type": "string"}},
                               "required": ["to", "subject", "body"]},
            auth_type=ToolAuthType.NONE,
        ),
        workspace_id=ws["id"],
    )
    agent = await agent_service.create_agent(
        db_session, ws["id"],
        AgentCreate(
            name="Batch3 Agent", description="test agent",
            system_prompt="You are a test agent.",
            model_provider="groq", model_name="llama-3.3-70b-versatile",
            temperature=0.2, max_tokens=256,
            tool_ids=[calculator["id"], send_email["id"]],
            config={"guardrails": {"approval_mode": "none"}},
        ),
    )
    agent["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, agent["id"], agent)
    return {"ws": ws, "agent": agent}


def _runs_url(setup):
    return f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['agent']['id']}/runs"


class TestForkFromStep:
    async def test_fork_from_tool_step(self, client, auth_headers, setup, monkeypatch):
        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append([m.model_dump() for m in request.messages])
            if len(calls) == 1:
                resp = _raw_response(tool_calls=[_tool_call("calculator", {"expression": "2+3"})])
            elif len(calls) == 2:
                resp = _raw_response(content="The answer is 5.")
            else:
                resp = _raw_response(content="Forked answer.")
            record_ledger_row(db, request, resp, kwargs)
            return resp

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)
        resp = await client.post(_runs_url(setup), json={"input": "What is 2+3?", "mode": "sync"},
                                 headers=auth_headers)
        assert resp.status_code == 200, resp.text
        run_id = resp.json()["run_id"]

        trace = (await client.get(f"{_runs_url(setup)}/{run_id}", headers=auth_headers)).json()
        tool_step = next(s for s in trace["steps"] if s["kind"] == "tool")
        assert tool_step["seq"] in trace["forkable_steps"]
        assert tool_step["trust"] == "untrusted_tool_output"
        assert trace["untrusted_content"]["tainted"] is True

        fork = await client.post(
            f"{_runs_url(setup)}/{run_id}/fork",
            json={"from_step": tool_step["seq"], "mode": "sync",
                  "instruction": "Now explain it differently."},
            headers=auth_headers,
        )
        assert fork.status_code == 200, fork.text
        body = fork.json()
        assert body["status"] == "completed"
        assert body["output"] == "Forked answer."
        assert body["forked_from"]["run_id"] == run_id
        assert body["forked_from"]["from_step"] == tool_step["seq"]
        # The fork continued from the tool result, not from scratch:
        # its first model call saw the tool message and the instruction.
        fork_messages = calls[2]
        assert any(m.get("role") == "tool" for m in fork_messages)
        assert any("explain it differently" in str(m.get("content") or "")
                   for m in fork_messages)
        # Original untouched.
        again = (await client.get(f"{_runs_url(setup)}/{run_id}", headers=auth_headers)).json()
        assert again["output"] == "The answer is 5."

    async def test_fork_unknown_step_is_clear_400(self, client, auth_headers, setup, monkeypatch):
        async def fake_raw(db, request, **kwargs):
            resp = _raw_response(content="hi")
            record_ledger_row(db, request, resp, kwargs)
            return resp

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)
        resp = await client.post(_runs_url(setup), json={"input": "hi", "mode": "sync"},
                                 headers=auth_headers)
        run_id = resp.json()["run_id"]
        fork = await client.post(f"{_runs_url(setup)}/{run_id}/fork",
                                 json={"from_step": 99, "mode": "sync"},
                                 headers=auth_headers)
        assert fork.status_code == 400
        assert "No checkpoint for step 99" in fork.json()["detail"]


class TestTaintForcesApproval:
    async def test_write_after_tool_output_pauses_despite_mode_none(
        self, client, auth_headers, setup, monkeypatch
    ):
        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                resp = _raw_response(tool_calls=[_tool_call("calculator", {"expression": "2+3"})])
            elif len(calls) == 2:
                resp = _raw_response(tool_calls=[_tool_call(
                    "send-email",
                    {"to": "a@example.com", "subject": "hi", "body": "5"},
                    call_id="call-2",
                )])
            else:
                resp = _raw_response(content="done")
            record_ledger_row(db, request, resp, kwargs)
            return resp

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)
        resp = await client.post(_runs_url(setup), json={"input": "calc then mail", "mode": "sync"},
                                 headers=auth_headers)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "awaiting_approval"
        pending = body["pending_approval"]
        assert pending["tool"] == "send-email"
        assert "injection policy" in pending["reason"]
