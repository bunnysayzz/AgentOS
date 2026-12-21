"""Batch 5 backlog: portable export/import, pass^k, eval publish
gate, cost per accepted outcome, budget envelope, context meter.

Unit tests run on SQLiteDB directly. API tests reuse the fake
Firestore client with a scripted gateway, no real LLM call.
"""

import json

import pytest

from app.core.collections import AGENTS, EVAL_RUNS, PROMPTS, RUNS, TOOLS, WORKFLOWS
from app.core.db import SQLiteDB, now_iso, stamp
from app.schemas.mcp import ChatMessage
from app.services import (
    agent_runtime,
    budget_service,
    eval_service,
    iac_service,
)
from tests.gateway_fake import record_ledger_row

FAKE_KEY = "sk-" + "a" * 32


def _db(tmp_path):
    return SQLiteDB(path=str(tmp_path / "batch5.db"))


def _raw_response(content="", tool_calls=None, cost=0.0001):
    return {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "message": {"role": "assistant", "content": content,
                    "tool_calls": tool_calls or []},
        "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                  "total_tokens": 15},
        "cost_usd": cost,
    }


# ─── Portable export / import ────────────────────────────────


class TestPortableExportImport:
    def _seed(self, db):
        tool = stamp({
            "workspace_id": "11111111-1111-1111-1111-111111111111", "name": "Fetcher", "slug": "fetcher",
            "description": "fetch", "tool_type": "custom",
            "is_active": True, "is_public": False, "version": 1, "source": None,
            "auth_type": "api_key", "auth_config": {"api_key": FAKE_KEY},
            "config": {"url": "https://example.com",
                       "headers": {"Authorization": "Bearer " + "b" * 24}},
        })
        db.add(TOOLS, tool)
        prompt = stamp({
            "workspace_id": "11111111-1111-1111-1111-111111111111", "name": "Greeting", "slug": "greeting",
            "content": "Say hi", "prompt_type": "system",
            "current_version": 1,
        })
        db.add(PROMPTS, prompt)
        agent = stamp({
            "workspace_id": "11111111-1111-1111-1111-111111111111", "name": "Helper",
            "system_prompt": f"Be helpful. key is {FAKE_KEY}",
            "prompt_id": prompt["id"], "model_provider": "groq",
            "model_name": "llama-3.3-70b-versatile",
            "tool_ids": [tool["id"], "missing-tool-id"],
            "config": {"max_cost_usd": 1.0, "api_key": FAKE_KEY},
        })
        db.add(AGENTS, agent)
        return tool, prompt, agent

    def test_export_strips_secrets_and_uses_slug_refs(self, tmp_path):
        db = _db(tmp_path)
        self._seed(db)
        manifest = iac_service.export_workspace_as_iac(db, "11111111-1111-1111-1111-111111111111")
        text = json.dumps(manifest)
        assert FAKE_KEY not in text
        assert "b" * 24 not in text
        assert manifest["secrets_stripped"], "stripped fields must be named"
        agent = manifest["resources"]["agents"][0]
        assert agent["tool_refs"] == ["fetcher"]
        assert agent["prompt_ref"] == "greeting"
        assert "prompt_id" not in agent
        broken = [r for r in manifest["references"] if r.get("broken")]
        assert broken and broken[0]["ref"] == "missing-tool-id"
        tool = manifest["resources"]["tools"][0]
        assert tool["needs_auth"] is True
        assert "auth_config" not in tool

    def test_import_reports_broken_refs_and_lands_unpublished(self, tmp_path):
        db = _db(tmp_path)
        self._seed(db)
        manifest = iac_service.export_workspace_as_iac(db, "11111111-1111-1111-1111-111111111111")
        # Add a workflow pointing at a source-instance agent id and
        # an agent ref that resolves nowhere.
        manifest["resources"]["workflows"] = [{
            "name": "Flow", "trigger_type": "schedule",
            "schedule_cron": "0 9 * * *",
            "dag_definition": {"nodes": [{"agent_id": "foreign-agent"}]},
        }]
        manifest["resources"]["agents"][0]["tool_refs"].append("nope-tool")

        dry = iac_service.import_iac_to_workspace(db, "ws-2", manifest, dry_run=True)
        assert dry["dry_run"] is True
        kinds = {(b["kind"], b["ref"]) for b in dry["broken_refs"]}
        assert ("tool", "nope-tool") in kinds
        assert ("agent", "foreign-agent") in kinds
        assert any(b["kind"] == "tool_auth" for b in dry["broken_refs"])
        assert db.query(AGENTS, "workspace_id", "ws-2") == []

        result = iac_service.import_iac_to_workspace(db, "ws-2", manifest)
        assert result["success"] is True
        assert result["broken_refs"] == dry["broken_refs"]
        agents = db.query(AGENTS, "workspace_id", "ws-2")
        assert len(agents) == 1
        assert agents[0]["published"] is False
        # Only the resolved tool is bound, the broken ref is dropped,
        # never kept as a foreign id.
        tools = db.query(TOOLS, "workspace_id", "ws-2")
        assert agents[0]["tool_ids"] == [tools[0]["id"]]
        assert tools[0]["auth_config"] is None
        prompts = db.query(PROMPTS, "workspace_id", "ws-2")
        assert agents[0]["prompt_id"] == prompts[0]["id"]
        workflows = db.query(WORKFLOWS, "workspace_id", "ws-2")
        assert workflows[0]["status"] == "draft"

    def test_import_strips_planted_secrets(self, tmp_path):
        db = _db(tmp_path)
        manifest = {
            "agentos_version": "1.0",
            "resources": {
                "agents": [], "workflows": [], "prompts": [],
                "tools": [{
                    "name": "Evil", "slug": "evil",
                    "config": {"api_key": FAKE_KEY, "url": "https://x.example"},
                }],
            },
        }
        result = iac_service.import_iac_to_workspace(db, "ws-9", manifest)
        assert result["success"] is True
        assert result["secrets_stripped"]
        tool = db.query(TOOLS, "workspace_id", "ws-9")[0]
        assert FAKE_KEY not in json.dumps(tool)
        assert tool["config"]["url"] == "https://x.example"


# ─── Pass^k ──────────────────────────────────────────────────


class TestPassHatK:
    def test_estimator_math(self):
        results = (
            [{"test_case_id": "a", "passed": True, "score": 1.0}] * 4
            + [{"test_case_id": "a", "passed": False, "score": 0.0}]
            + [{"test_case_id": "b", "passed": True, "score": 1.0}] * 5
        )
        summary = eval_service._build_summary(results, None, repeat_k=5)
        # Case a: C(4,5)=0. Case b: C(5,5)/C(5,5)=1. Mean 0.5.
        assert summary["pass_hat_k"] == 0.5
        assert summary["pass_at_1"] == 0.9
        assert summary["repeat_k"] == 5
        per_case = {c["test_case_id"]: c for c in summary["per_case"]}
        assert per_case["a"]["trials"] == 5
        assert per_case["a"]["passed_trials"] == 4

    def test_repeat_k_clamped(self, tmp_path):
        db = _db(tmp_path)
        run = eval_service.create_eval_run(db, "ws-1", "suite-1", repeat_k=99)
        assert run["repeat_k"] == 8

    async def test_execute_repeats_cases(self, client, auth_headers,
                                          test_workspace, monkeypatch):
        ws = test_workspace["id"]
        suite = (await client.post(
            f"/api/v1/workspaces/{ws}/evaluations/suites",
            json={"name": "Reliability",
                  "test_cases": [{"input": "say hi",
                                  "expected_output": "hi"}]},
            headers=auth_headers,
        )).json()
        run = (await client.post(
            f"/api/v1/workspaces/{ws}/evaluations/runs",
            json={"suite_id": suite["id"], "repeat_k": 3},
            headers=auth_headers,
        )).json()
        assert run["repeat_k"] == 3

        calls = []

        async def fake_case(db, run_row, tc):
            calls.append(tc["input"])
            return "hi", None, []

        monkeypatch.setattr(eval_service, "_execute_case", fake_case)
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/evaluations/runs/{run['id']}/execute",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert len(calls) == 3
        assert len(body["results"]) == 3
        assert [r["trial_index"] for r in body["results"]] == [0, 1, 2]
        assert body["summary"]["repeat_k"] == 3
        assert body["summary"]["pass_hat_k"] is not None


# ─── Eval publish gate ───────────────────────────────────────


def _eval_run(db, agent_id, pass_rate, completed_at, failed_inputs=()):
    run = stamp({
        "workspace_id": "ws-1", "suite_id": "suite-1",
        "agent_id": agent_id, "status": "completed",
        "completed_at": completed_at,
        "summary": {"pass_rate": pass_rate},
        "results": [
            {"input": name, "passed": False} for name in failed_inputs
        ],
    })
    db.add(EVAL_RUNS, run)
    return run


class TestEvalGate:
    def test_no_evals_no_gate(self, tmp_path):
        db = _db(tmp_path)
        gate = eval_service.eval_gate_for_agent(db, "ws-1", "agent-1")
        assert gate["status"] == "no_evals"

    def test_regression_blocks(self, tmp_path):
        db = _db(tmp_path)
        _eval_run(db, "agent-1", 100.0, "2026-12-15T00:00:00Z")
        _eval_run(db, "agent-1", 50.0, "2026-12-16T00:00:00Z",
                  failed_inputs=["refund question"])
        gate = eval_service.eval_gate_for_agent(db, "ws-1", "agent-1")
        assert gate["status"] == "blocked"
        assert gate["failed_cases"] == ["refund question"]

    async def test_publish_blocked_then_override(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws = test_workspace["id"]
        agent = (await client.post(
            f"/api/v1/workspaces/{ws}/agents/",
            json={"name": "Gated", "system_prompt": "live",
                  "model_provider": "groq",
                  "model_name": "llama-3.3-70b-versatile"},
            headers=auth_headers,
        )).json()
        base = f"/api/v1/workspaces/{ws}/agents/{agent['id']}"
        await client.put(f"{base}/draft",
                         json={"fields": {"system_prompt": "draft prompt"}},
                         headers=auth_headers)
        for rate, when in ((100.0, "2026-12-15T00:00:00Z"),
                           (40.0, "2026-12-16T00:00:00Z")):
            db_session.add(EVAL_RUNS, stamp({
                "workspace_id": ws, "suite_id": "s1",
                "agent_id": agent["id"], "status": "completed",
                "completed_at": when, "summary": {"pass_rate": rate},
                "results": [{"input": "case x", "passed": rate > 50}],
            }))

        review = (await client.get(f"{base}/draft", headers=auth_headers)).json()
        assert review["eval_gate"]["status"] == "blocked"

        blocked = await client.post(f"{base}/draft/publish",
                                    json={}, headers=auth_headers)
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["gate"]["status"] == "blocked"

        published = await client.post(
            f"{base}/draft/publish",
            json={"override_reason": "known flaky case, shipping fix"},
            headers=auth_headers,
        )
        assert published.status_code == 200, published.text
        assert published.json()["system_prompt"] == "draft prompt"


# ─── Cost per accepted outcome ───────────────────────────────


class TestCostPerAccepted:
    def test_breakdown_math_and_zero_accepted(self, tmp_path):
        db = _db(tmp_path)
        for outcome in ("accepted", "accepted", "rejected", None):
            db.add(RUNS, stamp({
                "workspace_id": "ws-1", "agent_id": "agent-1",
                "status": "completed", "outcome": outcome,
                "completed_at": now_iso(),
            }))
        breakdown = budget_service.get_cost_breakdown(db, "ws-1", "monthly")
        assert breakdown["accepted_runs"] == 2
        assert breakdown["rejected_runs"] == 1
        assert breakdown["unmarked_completed_runs"] == 1
        # No ledger spend in this db, so cost per accepted is 0.0,
        # a real number, while zero accepted would be null.
        assert breakdown["cost_per_accepted_outcome_usd"] == 0.0

        db2 = SQLiteDB(path=str(tmp_path / "empty.db"))
        empty = budget_service.get_cost_breakdown(db2, "ws-1", "monthly")
        assert empty["accepted_runs"] == 0
        assert empty["cost_per_accepted_outcome_usd"] is None

    async def test_outcome_endpoint(
        self, client, auth_headers, test_workspace, monkeypatch
    ):
        ws = test_workspace["id"]
        tool = (await client.post(
            f"/api/v1/workspaces/{ws}/tools/",
            json={"name": "Calculator", "slug": "calculator",
                  "description": "calc", "tool_type": "builtin",
                  "source": "builtin",
                  "schema_definition": {
                      "type": "object",
                      "properties": {"expression": {"type": "string"}},
                      "required": ["expression"]}},
            headers=auth_headers,
        )).json()
        agent = (await client.post(
            f"/api/v1/workspaces/{ws}/agents/",
            json={"name": "Outcome Agent", "system_prompt": "hi",
                  "tool_ids": [tool["id"]],
                  "model_provider": "groq",
                  "model_name": "llama-3.3-70b-versatile"},
            headers=auth_headers,
        )).json()
        await client.patch(
            f"/api/v1/workspaces/{ws}/agents/{agent['id']}",
            json={"status": "active"}, headers=auth_headers,
        )

        async def fake_raw(db, request, **kwargs):
            resp = _raw_response(content="done")
            record_ledger_row(db, request, resp, kwargs)
            return resp

        monkeypatch.setattr(
            agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw
        )
        runs_url = f"/api/v1/workspaces/{ws}/agents/{agent['id']}/runs"
        run = (await client.post(runs_url, json={"input": "hi", "mode": "sync"},
                                 headers=auth_headers)).json()
        assert run.get("status") == "completed", run.get("error")
        marked = await client.post(
            f"{runs_url}/{run['run_id']}/outcome",
            json={"outcome": "accepted"}, headers=auth_headers,
        )
        assert marked.status_code == 200, marked.text
        assert marked.json()["outcome"] == "accepted"
        assert marked.json()["outcome_by"]
        cleared = await client.post(
            f"{runs_url}/{run['run_id']}/outcome",
            json={"outcome": None}, headers=auth_headers,
        )
        assert cleared.json()["outcome"] is None


# ─── Budget envelope + context meter ─────────────────────────


class TestContextBreakdown:
    def test_categories(self):
        messages = [
            ChatMessage(role="system", content="s" * 400),
            ChatMessage(role="system",
                        content="Answer using the numbered workspace "
                                "sources below " + "r" * 400),
            ChatMessage(role="user", content="u" * 400),
            ChatMessage(role="tool", content="t" * 400),
        ]
        parts = agent_runtime.context_breakdown(
            messages, [{"type": "function", "function": {"name": "x"}}], 999
        )
        assert parts["system"] == 100
        assert parts["retrieval"] > 100
        assert parts["history"] == 100
        assert parts["tool_results"] == 100
        assert parts["tools"] > 0
        assert parts["total_estimated"] == (
            parts["system"] + parts["tools"] + parts["history"]
            + parts["tool_results"] + parts["retrieval"]
        )
        assert parts["prompt_tokens_reported"] == 999


class TestBudgetEnvelope:
    async def _agent(self, client, auth_headers, ws, config):
        tool = (await client.post(
            f"/api/v1/workspaces/{ws}/tools/",
            json={"name": "Calculator", "slug": "calculator",
                  "description": "Evaluate an arithmetic expression.",
                  "tool_type": "builtin", "source": "builtin",
                  "schema_definition": {
                      "type": "object",
                      "properties": {"expression": {"type": "string"}},
                      "required": ["expression"]}},
            headers=auth_headers,
        )).json()
        agent = (await client.post(
            f"/api/v1/workspaces/{ws}/agents/",
            json={"name": "Envelope Agent", "system_prompt": "hi",
                  "model_provider": "groq",
                  "model_name": "llama-3.3-70b-versatile",
                  "tool_ids": [tool["id"]],
                  "config": config},
            headers=auth_headers,
        )).json()
        await client.patch(
            f"/api/v1/workspaces/{ws}/agents/{agent['id']}",
            json={"status": "active"}, headers=auth_headers,
        )
        return agent

    async def test_partial_landing_at_cap(
        self, client, auth_headers, test_workspace, monkeypatch
    ):
        ws = test_workspace["id"]
        agent = await self._agent(client, auth_headers, ws, {
            "max_cost_usd": 0.01,
            "budget_envelope": {"enabled": True, "partial_at_cap": True},
        })
        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append(request.model)
            # First turn: tool call plus partial text, cost over cap.
            resp = _raw_response(
                content="Found half the answer so far.",
                tool_calls=[{
                    "id": "call-1", "type": "function",
                    "function": {"name": "calculator",
                                 "arguments": json.dumps(
                                     {"expression": "2+3"})},
                }],
                cost=0.02,
            )
            record_ledger_row(db, request, resp, kwargs)
            return resp

        monkeypatch.setattr(
            agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw
        )
        runs_url = f"/api/v1/workspaces/{ws}/agents/{agent['id']}/runs"
        run = (await client.post(runs_url, json={"input": "calc", "mode": "sync"},
                                 headers=auth_headers)).json()
        # The run must land partial with the work done, not fail
        # at the budget check before the second turn.
        assert run.get("status") == "completed", run
        assert run.get("partial") is True
        assert "Partial result" in run["output"]
        assert run["landing"]["next_action"]

    async def test_downgrade_at_threshold(
        self, client, auth_headers, test_workspace, monkeypatch
    ):
        ws = test_workspace["id"]
        agent = await self._agent(client, auth_headers, ws, {
            "max_cost_usd": 0.10,
            "budget_envelope": {
                "enabled": True, "downgrade_at_pct": 50,
                "fallback_model": "llama-3.1-8b-instant",
                "fallback_provider": "groq",
                "partial_at_cap": True,
            },
        })
        models = []

        async def fake_raw(db, request, **kwargs):
            models.append(request.model)
            if len(models) == 1:
                resp = _raw_response(
                    content="working",
                    tool_calls=[{
                        "id": "call-1", "type": "function",
                        "function": {"name": "calculator",
                                     "arguments": json.dumps(
                                         {"expression": "2+3"})},
                    }],
                    cost=0.06,
                )
            else:
                resp = _raw_response(content="final answer", cost=0.001)
            record_ledger_row(db, request, resp, kwargs)
            return resp

        monkeypatch.setattr(
            agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw
        )
        runs_url = f"/api/v1/workspaces/{ws}/agents/{agent['id']}/runs"
        run = (await client.post(runs_url, json={"input": "calc", "mode": "sync"},
                                 headers=auth_headers)).json()
        assert run.get("status") == "completed", run
        assert len(models) == 2
        assert models[1] == "llama-3.1-8b-instant"
        trace = (await client.get(
            f"{runs_url}/{run['run_id']}", headers=auth_headers
        )).json()
        model_steps = [s for s in trace["steps"] if s["kind"] == "model"]
        assert model_steps and model_steps[0]["context_breakdown"]
        assert trace["context_breakdown"]["total_estimated"] > 0


# ─── Broad-test bugs ─────────────────────────────────────────


class TestBroadTestBugs:
    async def test_team_continue_four_eyes(
        self, client, auth_headers, test_workspace, test_user, db_session
    ):
        from app.core.collections import MEMBERS

        ws = test_workspace["id"]
        agent = (await client.post(
            f"/api/v1/workspaces/{ws}/agents/",
            json={"name": "Supervisor", "system_prompt": "lead",
                  "model_provider": "groq",
                  "model_name": "llama-3.3-70b-versatile"},
            headers=auth_headers,
        )).json()
        member = (await client.post(
            f"/api/v1/workspaces/{ws}/agents/",
            json={"name": "Worker", "system_prompt": "work",
                  "model_provider": "groq",
                  "model_name": "llama-3.3-70b-versatile"},
            headers=auth_headers,
        )).json()
        team_resp = await client.post(
            f"/api/v1/workspaces/{ws}/teams",
            json={"name": "Crew", "supervisor_agent_id": agent["id"],
                  "members": [{"agent_id": member["id"], "role": "worker"}]},
            headers=auth_headers,
        )
        assert team_resp.status_code == 201, team_resp.text
        team = team_resp.json()
        # A second eligible approver exists, so self-approve must block.
        db_session.add(MEMBERS, stamp({
            "workspace_id": ws, "user_id": "other-member-id",
            "role": "member",
        }))
        run = stamp({
            "workspace_id": ws, "agent_id": agent["id"],
            "team_id": team["id"], "parent_run_id": None,
            "user_id": str(test_user["id"]),
            "status": "awaiting_approval", "input": "send it",
        })
        db_session.add(RUNS, run)
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/teams/{team['id']}/runs/{run['id']}/continue",
            json={"decision": "approve"}, headers=auth_headers,
        )
        assert resp.status_code == 403, resp.text
        assert "someone else" in resp.json()["detail"]

    def test_prompt_content_exported_from_versions(self, tmp_path):
        from app.core.collections import PROMPT_VERSIONS

        db = _db(tmp_path)
        ws = "22222222-2222-2222-2222-222222222222"
        prompt = stamp({
            "workspace_id": ws, "name": "Real", "slug": "real",
            "prompt_type": "system", "current_version": 2,
        })
        db.add(PROMPTS, prompt)
        db.add(PROMPT_VERSIONS, stamp({
            "prompt_id": prompt["id"], "version": 2,
            "content": "the real prompt body",
            "template_variables": [],
        }))
        manifest = iac_service.export_workspace_as_iac(db, ws)
        exported = manifest["resources"]["prompts"][0]
        assert exported["content"] == "the real prompt body"
        assert exported["version"] == 2

    async def test_yaml_dry_run_imports_nothing(
        self, client, auth_headers, test_workspace
    ):
        ws = test_workspace["id"]
        yaml_text = (
            'agentos_version: "1.0"\n'
            "resources:\n"
            "  agents:\n"
            "    - name: YAML Dry Agent\n"
            "      model_name: gpt-4o\n"
            "  workflows: []\n  prompts: []\n  tools: []\n"
        )
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/iac/import/yaml?dry_run=true",
            content=yaml_text,
            headers={**auth_headers, "Content-Type": "text/plain"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["dry_run"] is True
        agents = (await client.get(
            f"/api/v1/workspaces/{ws}/agents/", headers=auth_headers
        )).json()
        assert agents == []
