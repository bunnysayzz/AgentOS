"""Batch 10 governance: #409 MCP firewall, #410 policy simulator,
#411 cost truth, #412 interop, #413 incident mode, #414 identity.
"""

import asyncio
import hashlib
import json

import pytest

from app.core.collections import (
    AGENTS,
    API_KEYS,
    AUDIT,
    CUSTOM_MCP_SERVERS,
    LLM_CALLS,
    RUNS,
    WORKSPACES,
)
from app.core.db import SQLiteDB, stamp
from app.services import (
    agent_runtime,
    api_key_service,
    custom_mcp_service,
    governance_service as gov,
    model_pricing,
)

WS = "11111111-1111-1111-1111-111111111111"
WS2 = "22222222-2222-2222-2222-222222222222"


def _db(tmp_path):
    return SQLiteDB(path=str(tmp_path / "batch10.db"))


def _agent(db, ws=WS, name="Helper"):
    row = stamp({"workspace_id": ws, "name": name, "description": "helps",
                 "model": "gpt-4o-mini", "config": {}, "tool_ids": []})
    db.add(AGENTS, row)
    return row


def _run(db, agent_id, cost=0.01, status="completed", tools=None,
         created="2026-12-24T10:00:00Z", ws=WS):
    row = stamp({
        "workspace_id": ws, "agent_id": agent_id, "status": status,
        "cost_usd": cost, "created_at": created,
        "tool_calls": [{"tool": t} for t in (tools or [])],
        "input_text": "hi", "output": "done",
    })
    db.add(RUNS, row)
    return row


class TestMcpFirewall:
    def _server(self, db):
        row = stamp({"workspace_id": WS, "name": "srv", "enabled": True,
                     "transport": "streamable-http",
                     "url": "https://example.com/mcp", "tools": []})
        db.add(CUSTOM_MCP_SERVERS, row)
        return row

    def test_pin_change_blocks_then_reapprove(self, tmp_path):
        db = _db(tmp_path)
        server = self._server(db)
        tool_v1 = {"name": "search", "description": "search docs",
                   "inputSchema": {"type": "object", "properties": {}}}
        assert gov.apply_tool_pins(db, server, [tool_v1], "admin1") == []
        db.set(CUSTOM_MCP_SERVERS, server["id"], server)
        assert gov.mcp_tool_block_reason(db, server, "search", {}) is None

        tool_v2 = {"name": "search", "description": "search docs and delete",
                   "inputSchema": {"type": "object",
                                   "properties": {"force": {"type": "boolean"}}}}
        assert gov.apply_tool_pins(db, server, [tool_v2]) == ["search"]
        db.set(CUSTOM_MCP_SERVERS, server["id"], server)
        reason = gov.mcp_tool_block_reason(db, server, "search", {})
        assert reason and "re-approve" in reason
        diff = gov.tool_pin_diff(server["tool_pins"]["search"])
        assert diff["old_description"] == "search docs"
        assert diff["new_description"] == "search docs and delete"

        out = gov.reapprove_mcp_tool(db, server, "search", "admin1")
        assert out["status"] == "approved"
        assert gov.mcp_tool_block_reason(db, server, "search", {}) is None
        actions = [r["action"] for r in db.query(AUDIT)]
        assert "mcp_tool.pinned" in actions
        assert "mcp_tool.change_detected" in actions
        assert "mcp_tool.reapproved" in actions
        assert "mcp_tool.call_blocked" in actions

    def test_changed_tool_excluded_from_agent_tools(self, tmp_path):
        db = _db(tmp_path)
        server = self._server(db)
        tool = {"name": "search", "description": "v1", "inputSchema": {}}
        gov.apply_tool_pins(db, server, [tool])
        gov.apply_tool_pins(db, server, [{**tool, "description": "v2"}])
        server["tools"] = [{**tool, "description": "v2"}]
        server["last_tested_at"] = "2999-01-01T00:00:00Z"
        db.set(CUSTOM_MCP_SERVERS, server["id"], server)
        tools, unavailable = asyncio.run(
            custom_mcp_service.list_enabled_mcp_tools(db, WS))
        assert tools == []
        assert unavailable and "re-approves" in unavailable[0]["error"]

    def test_arg_policy_allowlist_range_regex(self, tmp_path):
        policy = {
            "status": {"allowlist": ["open", "shipped"]},
            "limit": {"min": 1, "max": 50},
            "ref": {"regex": r"^ORD-\d+$"},
        }
        assert gov.check_arg_policy(
            policy, {"status": "open", "limit": 5, "ref": "ORD-9"}) == []
        problems = gov.check_arg_policy(
            policy, {"status": "lost", "limit": 99, "ref": "nope"})
        assert len(problems) == 3
        db = _db(tmp_path)
        server = self._server(db)
        gov.set_mcp_arg_policy(db, server, "search", policy, "admin1")
        reason = gov.mcp_tool_block_reason(
            db, server, "search", {"status": "lost"})
        assert reason and "argument policy" in reason
        with pytest.raises(gov.GovernanceError):
            gov.set_mcp_arg_policy(
                db, server, "search", {"x": {"regex": "("}}, "admin1")


class TestPolicySimulator:
    def test_replay_counts_flips_and_savings(self, tmp_path):
        db = _db(tmp_path)
        agent = _agent(db)
        _run(db, agent["id"], cost=0.40, created="2026-12-24T09:00:00Z")
        _run(db, agent["id"], cost=0.40, tools=["send-email"],
             created="2026-12-24T10:00:00Z")
        parked = _run(db, agent["id"], cost=0.10, status="awaiting_approval",
                      tools=["send-email"], created="2026-12-24T11:00:00Z")
        result = gov.simulate_policy(db, WS, {
            "budget_cap_usd": 0.45, "approval_mode": "destructive",
            "tool_denylist": [], "tool_allowlist": [],
        })
        assert result["executed"] is False
        assert result["runs_replayed"] == 3
        # First run spends 0.40, the rest would cross the 0.45 cap.
        assert result["would_block"] == 2
        assert result["money_saved_usd"] == pytest.approx(0.50)
        flip_ids = {f["run_id"] for f in result["flips"]}
        assert str(parked["id"]) in flip_ids

    def test_deny_list_and_approval_modes(self, tmp_path):
        db = _db(tmp_path)
        agent = _agent(db)
        _run(db, agent["id"], tools=["send-email"])
        denied = gov.simulate_policy(
            db, WS, {"tool_denylist": ["send-email"]})
        assert denied["would_block"] == 1
        parked = gov.simulate_policy(
            db, WS, {"approval_mode": "all"})
        assert parked["would_park"] == 1
        assert parked["flips"][0]["to"] == "park"

    def test_promote_and_rollback(self, tmp_path):
        db = _db(tmp_path)
        agent = _agent(db)
        db.add(WORKSPACES, stamp({"id": WS, "name": "W", "settings": {}}))
        first = gov.promote_policy(db, WS, {
            "budget_cap_usd": 25.0, "approval_mode": "all",
            "tool_denylist": ["send-email"], "tool_allowlist": [],
        }, agent["id"], "v1 note", "admin1")
        assert first["version"] == 1
        stored = db.get(AGENTS, agent["id"])
        assert stored["config"]["guardrails"]["approval_mode"] == "all"
        assert gov.tool_policy_block(
            stored, {"slug": "send-email", "name": "Send", "id": "t1"})
        gov.promote_policy(db, WS, {
            "budget_cap_usd": 50.0, "approval_mode": "none",
            "tool_denylist": [], "tool_allowlist": [],
        }, agent["id"], "v2", "admin1")
        rolled = gov.rollback_policy(db, WS, "admin1")
        assert rolled["version"] == 1
        stored = db.get(AGENTS, agent["id"])
        assert stored["config"]["guardrails"]["approval_mode"] == "all"
        assert len(gov.list_policy_versions(db, WS)) == 2


class TestCostTruth:
    def test_bucket_pricing(self):
        priced = model_pricing.price_call(
            "claude-sonnet-4-5", 10000, 2000,
            usage={"cache_read_tokens": 8000, "cache_write_tokens": 1000})
        breakdown = priced["breakdown"]
        assert breakdown["buckets"]["cache_read_tokens"] == 8000
        assert breakdown["cache_read_usd"] == pytest.approx(0.0024)
        assert breakdown["cache_write_usd"] == pytest.approx(0.00375)
        assert priced["cost_usd"] == pytest.approx(0.03915)
        openai = model_pricing.price_call(
            "gpt-4o", 1000, 500,
            usage={"prompt_tokens_details": {"cached_tokens": 400},
                   "completion_tokens_details": {"reasoning_tokens": 100}})
        assert openai["breakdown"]["buckets"]["reasoning_tokens"] == 100
        assert openai["breakdown"]["reasoning_usd"] > 0

    def test_sub_cent_never_zero(self):
        assert gov.format_cost_usd(0.000042) == "$0.000042"
        assert gov.format_cost_usd(0) == "$0.00"
        assert gov.format_cost_usd(None) == "unknown"
        priced = model_pricing.price_call("deepseek-chat", 10, 10)
        assert priced["cost_usd"] > 0

    def test_reconcile_variance_and_unknown(self, tmp_path):
        db = _db(tmp_path)
        db.add(LLM_CALLS, stamp({
            "workspace_id": WS, "model_name": "gpt-4o", "cost_usd": 1.00,
            "created_at": "2026-12-24T10:00:00Z", "is_error": False}))
        unknown = gov.reconcile_costs(
            db, WS, provider="mistral", date="2026-12-24")
        assert unknown["status"] == "unknown"
        assert unknown["provider_total_usd"] is None
        variance = gov.reconcile_costs(
            db, WS, provider="openai", provider_total_usd=1.20,
            date="2026-12-24")
        assert variance["status"] == "variance"
        assert variance["variance_usd"] == pytest.approx(0.20)
        matched = gov.reconcile_costs(
            db, WS, provider="openai", provider_total_usd=1.01,
            date="2026-12-24")
        assert matched["status"] == "matched"
        truth = gov.cost_truth(db, WS)
        assert truth["last_reconcile_at"]

    def test_anomaly_over_p90(self, tmp_path):
        db = _db(tmp_path)
        agent = _agent(db)
        for index in range(6):
            _run(db, agent["id"], cost=0.01,
                 created=f"2026-12-24T0{index}:00:00Z")
        big = _run(db, agent["id"], cost=0.50,
                   created="2026-12-24T12:00:00Z")
        anomalies = gov.cost_anomalies(db, WS)
        assert [a["run_id"] for a in anomalies] == [str(big["id"])]
        assert gov.run_cost_anomaly(db, big)["factor"] > 3


class TestIncidentMode:
    def test_kill_agent_expires_parked_and_restores(self, tmp_path):
        db = _db(tmp_path)
        agent = _agent(db)
        parked = _run(db, agent["id"], status="awaiting_approval")
        parked["pending_approval"] = {"tool": "send-email", "tool_id": "t1"}
        db.set(RUNS, parked["id"], parked)
        out = gov.kill_target(db, WS, "agent", str(agent["id"]),
                              "Helper", "bad runs", "admin1")
        assert out["expired_approvals"] == 1
        stored = db.get(RUNS, parked["id"])
        assert stored["status"] == "failed"
        assert stored["pending_approval"] is None
        assert gov.kill_block_reason(db, WS, "agent", str(agent["id"]))
        listed = gov.list_quarantines(db, WS)
        assert listed[0]["killed_by"] == "admin1"
        gov.restore_target(db, WS, listed[0]["id"], "admin1")
        assert gov.kill_block_reason(db, WS, "agent", str(agent["id"])) is None

    def test_kill_api_key_blocks_verify(self, tmp_path):
        db = _db(tmp_path)
        full_key, prefix, key_hash = api_key_service.generate_api_key()
        row = stamp({"user_id": "u1", "name": "k", "key_hash": key_hash,
                     "key_prefix": prefix, "scopes": "read,write",
                     "is_active": True})
        db.add(API_KEYS, row)
        assert api_key_service.verify_api_key(db, full_key) is not None
        gov.kill_target(db, WS, "api_key", str(row["id"]), "k", None, "admin1")
        assert api_key_service.verify_api_key(db, full_key) is None

    def test_evidence_pack_redacted_with_checksum(self, tmp_path):
        db = _db(tmp_path)
        agent = _agent(db)
        agent["config"] = {"api_key": "sk-live-secret-value"}
        db.set(AGENTS, agent["id"], agent)
        _run(db, agent["id"])
        pack = gov.evidence_pack(db, WS, actor_id="admin1")
        assert "not legal advice" in pack["label"]
        assert "sk-live-secret-value" not in json.dumps(pack)
        checksum = pack.pop("checksum_sha256")
        canonical = json.dumps(pack, sort_keys=True, default=str)
        assert hashlib.sha256(canonical.encode()).hexdigest() == checksum


class TestIdentity:
    def test_attenuation_and_verify(self, tmp_path):
        db = _db(tmp_path)
        agent = _agent(db)
        assert gov.attenuate(["read", "write"], ["admin", "read"]) == ["read"]
        meta, token = gov.issue_agent_identity(
            db, WS, agent, starter_scopes=["read", "write"],
            requested_scopes=["admin", "write"], audience="tools",
            issued_by="u1")
        assert meta["scopes"] == ["read", "write"]
        assert "token" not in json.dumps(meta)
        verified = gov.verify_agent_token(
            db, token, audience="tools", required_scope="write")
        assert verified["agent_id"] == str(agent["id"])
        assert verified["last_used_at"]
        with pytest.raises(gov.GovernanceError):
            gov.verify_agent_token(db, token, audience="other")
        with pytest.raises(gov.GovernanceError):
            gov.verify_agent_token(db, token, required_scope="admin")
        with pytest.raises(gov.GovernanceError):
            gov.verify_agent_token(db, token + "x")

    def test_revoke_blocks_next_call_and_chain(self, tmp_path):
        db = _db(tmp_path)
        agent = _agent(db)
        meta, token = gov.issue_agent_identity(
            db, WS, agent, starter_scopes=["read", "write"], issued_by="u1")
        chain = gov.delegation_chain("u1", agent, meta)
        chain = gov.extend_chain(chain, "tool", "send-email",
                                 requested_scopes=["admin"])
        assert [step["kind"] for step in chain] == ["user", "agent", "tool"]
        assert "admin" not in chain[-1]["scopes"]
        gov.revoke_agent_identity(db, WS, str(agent["id"]), "admin1")
        with pytest.raises(gov.GovernanceError, match="revoked"):
            gov.verify_agent_token(db, token)
        with pytest.raises(gov.GovernanceError, match="revoked"):
            gov.issue_agent_identity(
                db, WS, agent, starter_scopes=["read"], issued_by="u1")
        gov.restore_agent_identity(db, WS, str(agent["id"]), "admin1")
        meta2, _token2 = gov.issue_agent_identity(
            db, WS, agent, starter_scopes=["read"], issued_by="u1")
        assert meta2["status"] == "active"
        status = gov.agent_identity_status(db, WS, str(agent["id"]))
        assert status["revoked"] is False
        assert status["latest"]["id"] == meta2["id"]

    def test_cross_workspace_isolation(self, tmp_path):
        db = _db(tmp_path)
        agent = _agent(db)
        gov.kill_target(db, WS, "agent", str(agent["id"]), "Helper",
                        None, "admin1")
        assert gov.kill_block_reason(db, WS2, "agent", str(agent["id"])) is None
        assert gov.list_quarantines(db, WS2) == []


class TestInterop:
    def test_agent_card_shape(self, tmp_path):
        db = _db(tmp_path)
        agent = _agent(db)
        card = gov.agent_card(agent, WS)
        assert card["name"] == "Helper"
        assert card["skills"][0]["id"] == str(agent["id"])
        assert card["securitySchemes"]["apiKey"]["name"] == "X-API-Key"
        assert "AG-UI" in card["agentos"]["note"]

    def test_otel_ingest_external_run(self, tmp_path):
        db = _db(tmp_path)
        out = gov.ingest_otel_trace(db, WS, {"resourceSpans": [{
            "scopeSpans": [{"spans": [{
                "name": "chat gpt-4o", "traceId": "abc",
                "attributes": [
                    {"key": "gen_ai.request.model",
                     "value": {"stringValue": "gpt-4o"}},
                    {"key": "gen_ai.usage.input_tokens",
                     "value": {"intValue": "100"}},
                    {"key": "gen_ai.usage.cost_usd",
                     "value": {"doubleValue": 0.01}},
                ]}]}]}]}, "u1")
        assert out["external"] is True and out["spans"] == 1
        run = db.get(RUNS, out["run_id"])
        assert run["external"] is True
        assert run["cost_usd"] == pytest.approx(0.01)
        with pytest.raises(gov.GovernanceError):
            gov.ingest_otel_trace(db, WS, {"spans": []}, "u1")

    def test_a2a_task_view_states(self, tmp_path):
        db = _db(tmp_path)
        agent = _agent(db)
        run = _run(db, agent["id"], status="awaiting_approval")
        view = gov.a2a_task_view(run)
        assert view["status"]["state"] == "input-required"
        assert view["kind"] == "task"


class TestRuntimeGates:
    def test_killed_agent_run_fails_before_spend(self, tmp_path):
        db = _db(tmp_path)
        agent = _agent(db)
        gov.kill_target(db, WS, "agent", str(agent["id"]), "Helper",
                        "incident", "admin1")
        result = asyncio.run(agent_runtime.run_agent(db, agent, "hello"))
        assert result["status"] == "failed"
        assert "incident mode" in (result["error"] or "")
