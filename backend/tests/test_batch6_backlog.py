"""Batch 6: tool diet, shadow, correction learning, cost forecast,
provider SSRF pinning, plus the five queued QA bugs."""

import pytest

from app.core.collections import AGENTS, PROVIDER_CONFIGS, RUNS, TOOLS, WORKSPACES
from app.core.db import SQLiteDB, now_iso, stamp
from app.services import agent_improvements as svc
from app.services import demo_service, health_features, provider_service, ssrf_guard

WS = "11111111-1111-1111-1111-111111111111"
AGENT = "22222222-2222-2222-2222-222222222222"


def _db(tmp_path):
    return SQLiteDB(path=str(tmp_path / "batch6.db"))


def _schema(name, desc="does a thing", pad=0):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc + (" x" * pad),
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "search query"}},
            },
        },
    }


def _agent(config=None):
    return {
        "id": AGENT, "workspace_id": WS, "name": "Helper",
        "system_prompt": "old prompt", "model_provider": "groq",
        "model_name": "llama-3.3-70b-versatile", "temperature": 0.5,
        "max_tokens": 1000, "config": config or {},
    }


class TestToolDiet:
    def test_small_set_unchanged(self):
        schemas = [_schema(f"tool_{i}") for i in range(3)]
        plan = svc.tool_diet_plan(_agent(), schemas)
        assert plan["active"] is False
        assert plan["offered"] == schemas

    def test_large_set_defers_and_discovers(self):
        schemas = [_schema(f"tool_{i}", pad=2000) for i in range(12)]
        schemas.append(_schema("send_email", "send an email message to a person", pad=2000))
        plan = svc.tool_diet_plan(_agent(), schemas)
        assert plan["active"] is True
        names = [(s["function"]["name"]) for s in plan["offered"]]
        assert "discover_tools" in names
        assert plan["saved_tokens"] > 0
        found = svc.discover_tools("send email to person", plan["catalog"])
        assert found and found[0]["function"]["name"] == "send_email"

    def test_off_mode_never_defers(self):
        schemas = [_schema(f"tool_{i}", pad=2000) for i in range(15)]
        plan = svc.tool_diet_plan(_agent({"tool_diet": {"mode": "off"}}), schemas)
        assert plan["active"] is False


class TestCostForecast:
    def _seed_runs(self, db):
        for i, cost in enumerate([0.01, 0.02, 0.03, 0.04, 0.10]):
            db.add(RUNS, stamp({
                "workspace_id": WS, "agent_id": AGENT, "status": "completed",
                "_model": "llama-3.3-70b-versatile", "cost_usd": cost,
                "total_tokens": 100 * (i + 1),
            }))
        # Shadow and failed runs must not pollute the base.
        db.add(RUNS, stamp({
            "workspace_id": WS, "agent_id": AGENT, "status": "completed",
            "_model": "llama-3.3-70b-versatile", "cost_usd": 99.0,
            "total_tokens": 99999, "shadow_of_run_id": "live-1",
        }))
        db.add(RUNS, stamp({
            "workspace_id": WS, "agent_id": AGENT, "status": "failed",
            "_model": "llama-3.3-70b-versatile", "cost_usd": 99.0,
            "total_tokens": 99999,
        }))

    def test_percentiles_from_completed_live_runs(self, tmp_path):
        db = _db(tmp_path)
        self._seed_runs(db)
        out = svc.cost_forecast(db, WS, _agent(), "hello", remaining_budget_usd=0.05)
        assert out["basis"] == "agent_model"
        assert out["sample_count"] == 5
        assert out["p50_cost_usd"] == 0.03
        assert out["p90_cost_usd"] == 0.10
        assert out["over_budget"] is True

    def test_cold_start_unknown_price_not_invented(self, tmp_path):
        db = _db(tmp_path)
        agent = _agent()
        agent["model_name"] = "no-such-model-xyz"
        out = svc.cost_forecast(db, WS, agent, "hello world")
        assert out["basis"] == "cold_start"
        assert out["price_known"] is False
        assert out["p50_cost_usd"] is None


class TestCorrectionLearning:
    def test_pending_lesson_never_in_prompt_then_approved_then_revoked(self, tmp_path):
        db = _db(tmp_path)
        row = svc.capture_correction(
            db, WS, AGENT, first_draft="Refund everyone",
            final_version="Refund only orders under 30 days",
            reason="Always check the 30 day refund window",
        )
        assert row["status"] == "pending"
        assert svc.lessons_context(db, WS, AGENT, "refund window") == ""
        svc.decide_lesson(db, WS, AGENT, row["id"], "approve")
        ctx = svc.lessons_context(db, WS, AGENT, "refund window question")
        assert "30 day refund window" in ctx
        assert "overrides a lesson" in ctx
        svc.decide_lesson(db, WS, AGENT, row["id"], "revoke")
        assert svc.lessons_context(db, WS, AGENT, "refund") == ""

    def test_lesson_scoped_to_workspace_and_agent(self, tmp_path):
        db = _db(tmp_path)
        row = svc.capture_correction(
            db, WS, AGENT, first_draft="a", final_version="b", reason="rule"
        )
        assert svc.decide_lesson(db, "other-ws", AGENT, row["id"], "approve") is None
        assert svc.list_lessons(db, "other-ws", AGENT) == []


class TestShadow:
    def test_set_promote_rollback_compare(self, tmp_path):
        db = _db(tmp_path)
        agent = stamp(_agent())
        agent["id"] = AGENT
        db.add(AGENTS, agent)
        svc.set_shadow(db, agent, {
            "enabled": True, "sample_rate": 0.5, "daily_cap_usd": 2.0,
            "snapshot": {"system_prompt": "new prompt", "model_name": "gpt-4o"},
        })
        clone = svc.shadow_agent(agent)
        assert clone["system_prompt"] == "new prompt"
        assert clone["config"]["shadow_run"] is True
        assert clone["config"]["shadow"]["enabled"] is False
        live = stamp({"workspace_id": WS, "agent_id": AGENT, "status": "completed",
                      "output": "live out", "cost_usd": 0.01, "total_tokens": 10})
        db.add(RUNS, live)
        db.add(RUNS, stamp({
            "workspace_id": WS, "agent_id": AGENT, "status": "completed",
            "output": "shadow out", "cost_usd": 0.02, "total_tokens": 12,
            "shadow_of_run_id": live["id"], "created_at": now_iso(),
        }))
        rows = svc.compare_shadow(db, WS, AGENT)
        assert rows[0]["live_output"] == "live out"
        assert rows[0]["shadow_output"] == "shadow out"
        assert svc.shadow_spend_today(db, WS, AGENT) == pytest.approx(0.02)
        svc.promote_shadow(db, agent)
        assert agent["system_prompt"] == "new prompt"
        svc.promote_shadow(db, agent, rollback=True)
        assert agent["system_prompt"] == "old prompt"


class TestProviderSsrfPinning:
    def test_custom_url_pinned_to_checked_ip(self, monkeypatch):
        calls = []

        def fake_resolve(host):
            calls.append(host)
            return ["93.184.216.34"]

        monkeypatch.setattr(ssrf_guard, "_resolve_host", fake_resolve)
        target = ssrf_guard.pin_if_custom(
            "https://gateway.example.com/v1/chat/completions",
            "https://api.openai.com/v1",
        )
        assert calls == ["gateway.example.com"]
        assert target.url.startswith("https://93.184.216.34/v1/")
        assert target.headers["Host"] == "gateway.example.com"
        assert target.extensions["sni_hostname"] == "gateway.example.com"

    def test_mixed_dns_answer_with_private_rejected(self, monkeypatch):
        monkeypatch.setattr(
            ssrf_guard, "_resolve_host",
            lambda host: ["93.184.216.34", "127.0.0.1"],
        )
        with pytest.raises(ssrf_guard.SSRFBlockedError):
            ssrf_guard.pin_if_custom("https://gateway.example.com/v1", None)

    def test_builtin_endpoint_not_rewritten(self, monkeypatch):
        def boom(host):
            raise AssertionError("builtin endpoint must not resolve here")

        monkeypatch.setattr(ssrf_guard, "_resolve_host", boom)
        target = ssrf_guard.pin_if_custom(
            "https://api.openai.com/v1/chat/completions",
            "https://api.openai.com/v1",
        )
        assert target.url == "https://api.openai.com/v1/chat/completions"


class TestQueuedBugs:
    async def test_health_dead_key_not_ok(self, tmp_path):
        db = _db(tmp_path)
        db.set(PROVIDER_CONFIGS, "agentrouter", {
            "id": "p1", "provider": "agentrouter",
            "encrypted_api_key": provider_service._encrypt_key("sk-test"),
            "is_active": True, "last_tested_at": now_iso(),
            "last_error": "provider returned 502",
        })
        report = await health_features.collect_feature_health(db)
        entry = report["providers"]["configured"][0]
        assert entry["status"] == "degraded"
        assert report["providers"]["status"] == "degraded"

    async def test_health_default_provider_unconfigured_visible(self, tmp_path):
        db = _db(tmp_path)
        db.set(PROVIDER_CONFIGS, "groq", {
            "id": "p1", "provider": "groq",
            "encrypted_api_key": provider_service._encrypt_key("sk-test"),
            "is_active": True, "last_tested_at": now_iso(), "last_error": None,
        })
        report = await health_features.collect_feature_health(db)
        # Mode default names openai, only groq is configured.
        assert report["providers"]["default"]["configured"] is False
        assert report["providers"]["status"] == "degraded"

    async def test_seed_drift_legacy_vector_tool_retired(self, tmp_path):
        db = _db(tmp_path)
        ws = stamp({"name": "Demo Workspace", "slug": "demo-workspace",
                    "owner_id": "demo-owner", "is_demo": True})
        db.add(WORKSPACES, ws)
        tool = stamp({
            "workspace_id": ws["id"], "name": "Vector Knowledge Base Search",
            "slug": "vector-knowledge-base-search-abc", "is_public": False,
        })
        db.add(TOOLS, tool)
        await demo_service._backfill_demo_presets(db, ws, force=True)
        assert db.get(TOOLS, tool["id"]).get("deleted_at")

    async def test_graphql_partial_data_guest(self, client):
        resp = await client.post("/graphql", json={
            "query": "{ dashboardStats { workspaceCount } workspaces { totalCount } }"
        })
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["data"] is not None
        assert body["data"]["dashboardStats"] is not None
        assert body["data"]["workspaces"] is None
        assert body.get("errors")
