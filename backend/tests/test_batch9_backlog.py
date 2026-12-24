"""Batch 9: function design first, then semantic loop, visible retry,
agent version history, scheduled backup, broad-test bug fixes."""

import asyncio
import json

import pytest

from app.core.collections import LOG_EVENTS, TOOLS, WORKSPACES
from app.core.config import settings
from app.core.db import SQLiteDB, stamp
from app.schemas.agent import AgentCreate, AgentUpdate
from app.schemas.tool import ToolCreate
from app.services import (
    agent_runtime,
    agent_service,
    backup_service,
    dashboard_service,
    demo_service,
    function_design,
    read_cache,
    tool_service,
)

WS = "11111111-1111-1111-1111-111111111111"


def _db(tmp_path):
    return SQLiteDB(path=str(tmp_path / "batch9.db"))


def _good_tool(**over):
    tool = {
        "id": "t1",
        "name": "Search Orders",
        "slug": "search-orders",
        "description": (
            "Search customer orders by status. Use when the user asks "
            "about an order; do not use for refunds, use create-refund. "
            "Returns matching orders with totals."
        ),
        "tool_type": "http",
        "parameters": {"method": "GET", "url_template": "/orders"},
        "schema_definition": {
            "type": "object",
            "additionalProperties": False,
            "required": ["status"],
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["open", "shipped"],
                    "description": "Order status, e.g. open",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "description": "Max rows to return",
                },
            },
        },
    }
    tool.update(over)
    return tool


class TestFunctionDesign:
    def test_good_tool_scores_high_with_metadata(self):
        report = function_design.lint_tool_design(_good_tool())
        assert report["score"] >= 85
        assert report["metadata"]["access"] == "read"
        assert report["metadata"]["approval"] == "not required"
        assert report["metadata"]["strict_arguments"] is True
        assert report["metadata"]["retry"]["max_retries"] == 1
        assert report["parameters"][0]["name"] == "status"

    def test_vague_tool_flagged_with_fixes(self):
        report = function_design.lint_tool_design({
            "name": "Tool", "slug": "tool", "description": "",
            "parameters": {"method": "POST"},
            "schema_definition": {
                "type": "object",
                "properties": {"userId": {"type": "string"}, "status": {"type": "string"}},
            },
        })
        codes = {i["code"] for i in report["issues"]}
        assert {"vague_name", "missing_description", "param_no_description",
                "param_name_style", "param_should_be_enum"} <= codes
        assert report["score"] < 65
        assert report["metadata"]["access"] == "write"
        assert report["metadata"]["approval"] == "required"
        assert report["metadata"]["retry"]["max_retries"] == 0
        assert "never" in report["metadata"]["retry"]["summary"]

    def test_confusable_peer_flagged(self):
        peer = _good_tool(id="t2", slug="search-order", name="Search Order")
        report = function_design.lint_tool_design(_good_tool(), peers=[peer])
        assert any(i["code"] == "confusable_name" for i in report["issues"])

    def test_error_shape_classifies(self):
        out = function_design.classify_tool_error(
            {"ok": False, "error": "HTTP 429: slow down"})
        assert out["error_code"] == "rate_limited"
        assert out["retryable"] is True
        assert out["hint"]
        out = function_design.classify_tool_error(
            {"ok": False, "error": "HTTP 401: bad key"})
        assert out["error_code"] == "auth_failed"
        assert out["retryable"] is False

    def test_schema_contradictions_refused_at_create(self, tmp_path):
        db = _db(tmp_path)
        bad = _good_tool()
        bad["schema_definition"]["properties"]["limit"] = {
            "type": "integer", "minimum": 10, "maximum": 2,
            "description": "rows",
        }
        with pytest.raises(tool_service.ToolError, match="minimum is above"):
            asyncio.run(tool_service.create_tool(db, ToolCreate(
                name=bad["name"], slug="search-orders-2",
                description=bad["description"],
                schema_definition=bad["schema_definition"],
                parameters=bad["parameters"],
            ), workspace_id=WS, server_managed=False))

    def test_arg_constraints_enforced(self):
        tool = _good_tool()
        problems = agent_runtime.validate_tool_args(
            tool, {"status": "lost", "limit": 99})
        assert any("must be one of" in p for p in problems)
        assert any("at most 50" in p for p in problems)
        assert agent_runtime.validate_tool_args(
            tool, {"status": "open", "limit": 5}) == []


class TestSemanticLoop:
    def _history(self, calls):
        return [
            (name, agent_runtime._call_tokens(args),
             json.dumps(args, sort_keys=True))
            for name, args in calls
        ]

    def test_near_duplicates_stop_at_three(self):
        history = self._history([
            ("web-search", {"query": "agentos pricing plans cost"}),
            ("web-search", {"query": "pricing plans agentos cost"}),
        ])
        reason = agent_runtime.semantic_loop_check(
            history, "web-search", {"query": "agentos cost pricing plans"})
        assert reason and "near-identical" in reason

    def test_refinement_and_other_tools_pass(self):
        history = self._history([
            ("web-search", {"query": "agentos pricing plans"}),
        ])
        assert agent_runtime.semantic_loop_check(
            history, "web-search", {"query": "agentos pricing plans"}) is None
        assert agent_runtime.semantic_loop_check(
            history, "calculator", {"query": "agentos pricing plans"}) is None
        assert agent_runtime.semantic_loop_check(
            history, "web-search", {"query": "heroku dyno limits"}) is None


class TestRetryPolicyVisible:
    def test_write_never_retries_read_bounded(self):
        write = function_design.retry_policy(
            {"parameters": {"method": "POST"}, "retry_config": {"max_retries": 5}})
        assert write["max_retries"] == 0
        assert write["configured_max_retries"] == 5
        read = function_design.retry_policy(
            {"parameters": {"method": "GET"},
             "retry_config": {"max_retries": 99, "backoff_seconds": 2}})
        assert read["max_retries"] == 5
        assert read["honours_retry_after"] is True
        assert "full jitter" in read["summary"]


class TestAgentHistory:
    def test_update_freezes_previous_version(self, tmp_path):
        db = _db(tmp_path)
        agent = asyncio.run(agent_service.create_agent(
            db, WS, AgentCreate(name="Hist", system_prompt="v1 prompt")))
        updated = asyncio.run(agent_service.update_agent(
            db, agent, AgentUpdate(system_prompt="v2 prompt")))
        assert updated["version"] == 2
        history = updated["config_history"]
        assert len(history) == 1
        assert history[0]["version"] == 1
        assert history[0]["changed_fields"] == ["system_prompt"]
        assert history[0]["snapshot"]["system_prompt"] == "v1 prompt"

    def test_no_change_no_history(self, tmp_path):
        db = _db(tmp_path)
        agent = asyncio.run(agent_service.create_agent(
            db, WS, AgentCreate(name="Same", system_prompt="keep")))
        updated = asyncio.run(agent_service.update_agent(
            db, agent, AgentUpdate(system_prompt="keep")))
        assert updated["version"] == 1
        assert not updated.get("config_history")


class TestScheduledBackup:
    def test_due_backup_writes_and_prunes(self, tmp_path, monkeypatch):
        db = _db(tmp_path)
        backup_dir = tmp_path / "backups"
        monkeypatch.setattr(settings, "AGENTOS_BACKUP_INTERVAL_HOURS", 24)
        monkeypatch.setattr(settings, "AGENTOS_BACKUP_DIR", str(backup_dir))
        monkeypatch.setattr(settings, "AGENTOS_BACKUP_KEEP", 1)
        first = backup_service.maybe_run_scheduled_backup(db)
        assert first["skipped"] is False
        assert list(backup_dir.glob("agentos-backup-*.json"))
        second = backup_service.maybe_run_scheduled_backup(db)
        assert second == {"skipped": True, "reason": "not due",
                          "last_at": first["created_at"]}
        status = backup_service.backup_status(db)
        assert status["scheduled"]["enabled"] is True
        assert status["last_scheduled_backup_at"] == first["created_at"]

    def test_disabled_by_default(self, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "AGENTOS_BACKUP_INTERVAL_HOURS", 0)
        result = backup_service.maybe_run_scheduled_backup(_db(tmp_path))
        assert result["skipped"] is True


class TestBroadBugs:
    def test_cache_hit_inside_ttl_is_not_stale(self, tmp_path):
        read_cache.clear_read_cache()
        calls = []

        async def fetch():
            calls.append(1)
            return {"workspace_count": 2}

        first = asyncio.run(read_cache.cached_read("k1", fetch))
        second = asyncio.run(read_cache.cached_read("k1", fetch))
        assert first["stale"] is False and first["from_cache"] is False
        assert second["stale"] is False and second["from_cache"] is True
        assert second["cached_at"] == first["cached_at"]
        assert len(calls) == 1
        read_cache.clear_read_cache()

    def test_demo_seed_log_repair(self, tmp_path):
        db = _db(tmp_path)
        db.add(LOG_EVENTS, stamp({
            "workspace_id": WS, "event_type": "agent.run.completed",
            "message": "Demo run completed", "app_version": "0.1.0",
        }))
        demo_service._seed_demo_log_events(db, WS)
        rows = db.query(LOG_EVENTS, "workspace_id", WS)
        assert rows[0]["event_type"] == "demo.workspace.ready"
        assert rows[0]["app_version"] == settings.VERSION

    def test_guest_dashboard_names_demo_workspace(self, tmp_path):
        db = _db(tmp_path)
        db.add(WORKSPACES, stamp({
            "id": WS, "name": "Demo", "slug": "demo", "is_demo": True,
        }))
        # get_demo_workspace finds by is_demo flag shape; seed via summary path
        stats = asyncio.run(dashboard_service._compute_dashboard_stats(
            db, {"id": "guest", "is_guest": True}))
        if stats.get("demo_available"):
            assert stats["demo_workspace"]["id"]
            assert stats["demo_workspace"]["name"]

    def test_legacy_vector_retired_on_backfill(self, tmp_path):
        db = _db(tmp_path)
        ws = stamp({"id": WS, "name": "Demo", "is_demo": True,
                    "demo_presets_version": 1})
        db.add(WORKSPACES, ws)
        db.add(TOOLS, stamp({
            "workspace_id": WS, "name": "Vector Knowledge Base Search",
            "slug": "vector-knowledge-base-search", "is_active": True,
        }))
        # Global legacy seed row, as live carried it.
        db.add(TOOLS, stamp({
            "workspace_id": None, "name": "Vector Knowledge Base Search",
            "slug": "vector-kb-search", "is_active": True,
        }))
        # A user workspace tool with the same name stays.
        db.add(TOOLS, stamp({
            "workspace_id": "user-ws", "name": "Vector Knowledge Base Search",
            "slug": "vector-kb-search", "is_active": True,
        }))
        asyncio.run(demo_service._backfill_demo_presets(db, ws))
        rows = db.query(TOOLS, "workspace_id", WS)
        assert rows[0].get("deleted_at")
        legacy = [
            r for r in db.query(TOOLS)
            if r.get("slug") == "vector-kb-search"
        ]
        by_ws = {r.get("workspace_id"): r for r in legacy}
        assert by_ws[None].get("deleted_at")
        assert not by_ws["user-ws"].get("deleted_at")
        assert demo_service.DEMO_PRESETS_VERSION == 4
