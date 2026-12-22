"""Batch 7: lethal trifecta checker, temporal memory, self-review
checklist from failures, schedule next runs and overlap policy."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.core.collections import AGENTS, MEMORY, RUNS, RUN_SCHEDULES, WORKSPACES
from app.core.db import SQLiteDB, now_iso, stamp
from app.schemas.memory import MemoryEntryCreate
from app.services import agent_improvements as svc
from app.services import memory_service, run_schedule_service

WS = "11111111-1111-1111-1111-111111111111"
AGENT = "22222222-2222-2222-2222-222222222222"


def _db(tmp_path):
    return SQLiteDB(path=str(tmp_path / "batch7.db"))


def _agent(config=None):
    return {
        "id": AGENT, "workspace_id": WS, "name": "Helper",
        "config": config or {},
    }


class TestTrifecta:
    def test_all_three_legs(self):
        tools = [
            {"slug": "knowledge-search", "tool_type": "builtin", "parameters": {}},
            {"slug": "web-search", "tool_type": "builtin", "parameters": {}},
            {
                "slug": "send-webhook", "tool_type": "http",
                "parameters": {"url": "https://example.com/hook", "method": "POST"},
            },
        ]
        report = svc.trifecta_report(_agent(), tools)
        assert report["verdict"] == "trifecta"
        assert report["legs_present"] == 3
        assert "knowledge-search" in report["legs"]["private_data"]["tools"]
        assert "web-search" in report["legs"]["untrusted_content"]["tools"]
        assert report["mitigations"]  # injection policy on by default

    def test_connector_lights_private_and_untrusted(self):
        tools = [{
            "slug": "crm-lookup", "tool_type": "connector",
            "parameters": {"connector_connection_id": "c1", "connector_write": False},
        }]
        report = svc.trifecta_report(_agent(), tools)
        assert report["legs"]["private_data"]["present"] is True
        assert report["legs"]["untrusted_content"]["present"] is True

    def test_local_only_tools_ok(self):
        tools = [{"slug": "calculator", "tool_type": "builtin", "parameters": {}}]
        report = svc.trifecta_report(_agent(), tools)
        assert report["verdict"] == "ok"
        assert report["legs_present"] == 0

    def test_injection_policy_off_removes_mitigation(self):
        agent = _agent({"guardrails": {"injection_policy": "off"}})
        report = svc.trifecta_report(agent, [])
        assert report["mitigations"] == []


class TestTemporalMemory:
    def _entry(self, db, content, **extra):
        row = stamp({
            "workspace_id": WS, "agent_id": AGENT, "session_id": "s1",
            "role": "user", "content": content,
            "memory_type": "conversation", "entry_metadata": None,
            "importance_score": None, "pinned": False,
            "review_status": "approved", "access_count": 0,
            "valid_from": now_iso(), "valid_to": None,
            "superseded_by": None, "supersedes": None, **extra,
        })
        db.add(MEMORY, row)
        return row

    def test_supersede_keeps_history_and_search_moves_on(self, tmp_path):
        db = _db(tmp_path)
        old = self._entry(db, "user prefers Python")
        before = now_iso()
        new = asyncio.run(memory_service.supersede_entry(db, old, "user prefers Rust"))
        assert new["supersedes"] == str(old["id"])
        stored_old = db.get(MEMORY, str(old["id"]))
        assert stored_old["valid_to"] is not None
        assert stored_old["superseded_by"] == str(new["id"])
        current = asyncio.run(
            memory_service.search_memory(db, "prefers", workspace_id=WS)
        )
        assert [r["content"] for r in current] == ["user prefers Rust"]
        past = asyncio.run(
            memory_service.search_memory(db, "prefers", workspace_id=WS, as_of=before)
        )
        # as_of the instant before superseding may equal valid_from;
        # either way the old fact is the one valid then, never both new.
        assert all(r["content"] != "user prefers Rust" or r["valid_from"] <= before for r in past)
        both = asyncio.run(
            memory_service.search_memory(
                db, "prefers", workspace_id=WS, include_superseded=True
            )
        )
        assert len(both) == 2

    def test_as_of_before_change_returns_old_fact(self, tmp_path):
        db = _db(tmp_path)
        old = self._entry(
            db, "office is in Berlin",
            valid_from="2026-01-01T00:00:00Z",
        )
        asyncio.run(memory_service.supersede_entry(db, old, "office is in Pune"))
        past = asyncio.run(
            memory_service.search_memory(
                db, "office", workspace_id=WS, as_of="2026-06-01T00:00:00Z"
            )
        )
        assert [r["content"] for r in past] == ["office is in Berlin"]
        current = asyncio.run(
            memory_service.search_memory(db, "office", workspace_id=WS)
        )
        assert [r["content"] for r in current] == ["office is in Pune"]

    def test_pinned_and_double_supersede_refused(self, tmp_path):
        db = _db(tmp_path)
        pinned = self._entry(db, "never share keys", pinned=True)
        with pytest.raises(memory_service.MemoryError):
            asyncio.run(memory_service.supersede_entry(db, pinned, "share keys"))
        old = self._entry(db, "fact one")
        asyncio.run(memory_service.supersede_entry(db, old, "fact two"))
        stored = db.get(MEMORY, str(old["id"]))
        with pytest.raises(memory_service.MemoryError):
            asyncio.run(memory_service.supersede_entry(db, stored, "fact three"))

    def test_create_entry_stamps_valid_from(self, tmp_path):
        db = _db(tmp_path)
        entry = asyncio.run(memory_service.create_entry(
            db, MemoryEntryCreate(content="hello fact"), workspace_id=WS,
        ))
        assert entry["valid_from"]
        assert entry["valid_to"] is None


class TestSelfReviewChecklist:
    def _failed(self, db, error):
        row = stamp({
            "workspace_id": WS, "agent_id": AGENT, "status": "failed",
            "error": error, "created_at": now_iso(),
        })
        db.add(RUNS, row)
        return row

    def test_checklist_from_failures(self, tmp_path):
        db = _db(tmp_path)
        self._failed(db, "provider timeout after 30s")
        self._failed(db, "429 rate limit from gateway")
        self._failed(db, "output schema validation failed")
        report = svc.self_review_checklist(db, WS, _agent())
        keys = {i["key"] for i in report["items"]}
        assert {"timeout", "rate_limit", "schema"} <= keys
        assert report["failed_runs_scanned"] == 3
        ctx = svc.checklist_context(db, WS, _agent())
        assert "Self-review checklist" in ctx

    def test_disabled_item_leaves_context(self, tmp_path):
        db = _db(tmp_path)
        self._failed(db, "timeout")
        agent = _agent()
        db.add(AGENTS, stamp(dict(agent)))
        svc.set_self_review(db, agent, {"disabled": ["timeout"]})
        report = svc.self_review_checklist(db, WS, agent)
        assert report["items"][0]["enabled"] is False
        assert svc.checklist_context(db, WS, agent) == ""

    def test_other_workspace_failures_do_not_leak(self, tmp_path):
        db = _db(tmp_path)
        row = stamp({
            "workspace_id": "99999999-9999-9999-9999-999999999999",
            "agent_id": AGENT, "status": "failed", "error": "timeout",
        })
        db.add(RUNS, row)
        report = svc.self_review_checklist(db, WS, _agent())
        assert report["items"] == []


class TestScheduleNextRunsAndOverlap:
    def test_next_runs_five_in_timezone(self):
        schedule = {
            "schedule_type": "cron", "cron": "0 9 * * *",
            "timezone": "Asia/Kolkata",
        }
        after = datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)
        runs = run_schedule_service.next_runs(schedule, after=after)
        assert len(runs) == 5
        # 09:00 IST is 03:30 UTC, daily.
        assert runs[0].startswith("2026-12-22T03:30")
        assert runs[1].startswith("2026-12-23T03:30")

    def test_public_schedule_carries_next_runs_and_policy(self):
        schedule = stamp({
            "workspace_id": WS, "target_type": "agent", "target_id": AGENT,
            "schedule_type": "cron", "cron": "0 9 * * *", "timezone": "UTC",
            "enabled": True, "overlap_policy": "skip",
            "next_run_at": None, "run_count": 0,
        })
        public = run_schedule_service.public_schedule(schedule)
        assert len(public["next_runs"]) == 5
        assert public["overlap_policy"] == "skip"

    def _schedule(self, db, policy, last_run_id=None):
        row = stamp({
            "workspace_id": WS, "target_type": "agent", "target_id": AGENT,
            "target_name": "Helper", "input": "go", "schedule_type": "cron",
            "cron": "* * * * *", "timezone": "UTC", "enabled": True,
            "overlap_policy": policy, "queued_overlap": False,
            "last_run_id": last_run_id, "run_count": 1,
            "next_run_at": None, "last_error": None, "created_by": None,
        })
        db.add(RUN_SCHEDULES, row)
        return row

    def test_skip_policy_does_not_fire_over_active_run(self, tmp_path):
        db = _db(tmp_path)
        db.add(WORKSPACES, stamp({"id": WS, "name": "W"}))
        run = stamp({
            "workspace_id": WS, "agent_id": AGENT, "status": "running",
        })
        db.add(RUNS, run)
        schedule = self._schedule(db, "skip", last_run_id=str(run["id"]))
        fired = asyncio.run(run_schedule_service.fire_due_schedules(db))
        assert fired == 0
        stored = db.get(RUN_SCHEDULES, str(schedule["id"]))
        assert "skipped" in (stored["last_error"] or "")

    def test_queue_policy_remembers_then_fires(self, tmp_path, monkeypatch):
        db = _db(tmp_path)
        db.add(WORKSPACES, stamp({"id": WS, "name": "W"}))
        run = stamp({
            "workspace_id": WS, "agent_id": AGENT, "status": "running",
        })
        db.add(RUNS, run)
        schedule = self._schedule(db, "queue", last_run_id=str(run["id"]))
        fired = asyncio.run(run_schedule_service.fire_due_schedules(db))
        assert fired == 0
        stored = db.get(RUN_SCHEDULES, str(schedule["id"]))
        assert stored["queued_overlap"] is True
        # Previous run finishes; next tick fires the queued one.
        run["status"] = "completed"
        db.set(RUNS, str(run["id"]), dict(run))
        started = {}

        async def fake_start(db_, schedule_, trigger):
            started["trigger"] = trigger
            return {"id": "33333333-3333-3333-3333-333333333333"}

        monkeypatch.setattr(run_schedule_service, "_start_run", fake_start)
        fired = asyncio.run(run_schedule_service.fire_due_schedules(db))
        assert fired == 1
        stored = db.get(RUN_SCHEDULES, str(schedule["id"]))
        assert stored["queued_overlap"] is False
        assert stored["last_run_id"] == "33333333-3333-3333-3333-333333333333"

    def test_bad_overlap_policy_rejected_on_update(self, tmp_path):
        db = _db(tmp_path)
        schedule = self._schedule(db, "parallel")
        with pytest.raises(run_schedule_service.ScheduleValidationError):
            asyncio.run(run_schedule_service.update_schedule(
                db, schedule, {"overlap_policy": "sometimes"}
            ))
