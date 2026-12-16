"""Tests for scheduled agent and team runs.

Covers: cron validation at save time (including the Sunday
day-of-week fix), schedule CRUD through the API, the scheduler tick
firing due schedules exactly once, one-time schedules disabling
themselves, missing targets disabling with a reason, run-now, and
trigger_source threading through agent and team runs.
"""

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient

from app.core.collections import RUN_SCHEDULES, WORKSPACES
from app.core.db import FirestoreDB
from app.core.enums import AgentStatus
from app.core.scheduler import cron_matches, validate_cron
from app.schemas.agent import AgentCreate
from app.services import agent_runtime, agent_service, run_schedule_service


def _raw_response(content="", prompt=10, completion=5, cost=0.0001):
    return {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "message": {"role": "assistant", "content": content, "tool_calls": []},
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        "cost_usd": cost,
    }


@pytest.fixture
async def setup(client: AsyncClient, auth_headers: dict, db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    ws = await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Schedules WS", description="schedule tests"),
        owner=test_user,
    )
    agent = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name="Scheduled Agent",
            description="test agent",
            system_prompt="You are a test agent.",
            model_provider="groq",
            model_name="llama-3.3-70b-versatile",
            temperature=0.2,
            max_tokens=256,
        ),
    )
    agent["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, agent["id"], agent)
    return {"ws": ws, "agent": agent, "user": test_user}


def _schedules_url(setup):
    return f"/api/v1/workspaces/{setup['ws']['id']}/schedules"


def _install_plain_answer(monkeypatch, content="Scheduled hello."):
    """Script both model paths: raw (tools bound) and plain (tool-free).

    The runtime calls ``route_chat_completion_raw`` when the agent has
    tools and ``route_chat_completion`` when it has none, so a test
    agent with no tools needs the plain path patched too.
    """
    from datetime import datetime as _dt

    from app.core.enums import LLMProvider
    from app.schemas.mcp import ChatCompletionResponse

    async def fake_raw(db, request, **kwargs):
        return _raw_response(content=content)

    async def fake_plain(db, request, **kwargs):
        return ChatCompletionResponse(
            id="chatcmpl-fake",
            model="llama-3.3-70b-versatile",
            provider=LLMProvider.GROQ,
            choices=[{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            cost_usd=0.0001,
            created=_dt.now(timezone.utc),
        )

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)
    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)


async def _wait_for_run(db_session, run_id, timeout=5.0):
    """Poll the run row until it reaches a terminal status."""
    from app.services import run_store

    deadline = asyncio.get_event_loop().time() + timeout
    while True:
        run = await run_store.get_run(db_session, run_id)
        if run is not None and run.get("status") in ("completed", "failed", "cancelled"):
            return run
        if asyncio.get_event_loop().time() >= deadline:
            return run
        await asyncio.sleep(0.05)


class TestCronValidation:
    def test_valid_expressions_pass(self):
        assert validate_cron("0 9 * * 1-5") == "0 9 * * 1-5"
        assert validate_cron("* * * * *") == "* * * * *"
        assert validate_cron("*/15 8-17 * * 0,6") == "*/15 8-17 * * 0,6"

    def test_wrong_field_count_rejected(self):
        with pytest.raises(ValueError, match="exactly 5 fields"):
            validate_cron("0 9 * *")

    def test_out_of_range_rejected(self):
        with pytest.raises(ValueError, match="minute"):
            validate_cron("61 9 * * *")
        with pytest.raises(ValueError, match="weekday"):
            validate_cron("0 9 * * 8")

    def test_garbage_rejected(self):
        with pytest.raises(ValueError):
            validate_cron("0 nine * * *")

    def test_sunday_cron_matches_sunday_not_monday(self):
        # 2026-12-06 is a Sunday, 2026-12-07 is a Monday.
        sunday = datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)
        monday = datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc)
        assert cron_matches("0 0 * * 0", sunday) is True
        assert cron_matches("0 0 * * 0", monday) is False
        # 7 is also Sunday in cron.
        assert cron_matches("0 0 * * 7", sunday) is True
        assert cron_matches("0 0 * * 1", monday) is True
        assert cron_matches("0 0 * * 1", sunday) is False

    def test_every_minute_matches(self):
        assert cron_matches("* * * * *", datetime(2026, 12, 5, 12, 34, tzinfo=timezone.utc))


class TestScheduleApi:
    async def test_create_once_schedule(self, client, auth_headers, setup):
        run_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        resp = await client.post(
            _schedules_url(setup),
            json={
                "target_type": "agent", "target_id": setup["agent"]["id"],
                "input": "Summarize the inbox.", "schedule_type": "once",
                "run_at": run_at,
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["schedule_type"] == "once"
        assert body["next_run_at"] == run_at
        assert body["enabled"] is True
        assert body["target_name"] == "Scheduled Agent"

    async def test_create_cron_schedule(self, client, auth_headers, setup):
        resp = await client.post(
            _schedules_url(setup),
            json={
                "target_type": "agent", "target_id": setup["agent"]["id"],
                "input": "Daily digest.", "schedule_type": "cron",
                "cron": "0 9 * * 1-5", "timezone": "UTC",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["cron"] == "0 9 * * 1-5"
        assert body["next_run_at"] is not None

    async def test_bad_cron_rejected(self, client, auth_headers, setup):
        resp = await client.post(
            _schedules_url(setup),
            json={
                "target_type": "agent", "target_id": setup["agent"]["id"],
                "input": "x", "schedule_type": "cron", "cron": "0 9 * *",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text

    async def test_past_run_at_rejected(self, client, auth_headers, setup):
        run_at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        resp = await client.post(
            _schedules_url(setup),
            json={
                "target_type": "agent", "target_id": setup["agent"]["id"],
                "input": "x", "schedule_type": "once", "run_at": run_at,
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text

    async def test_unknown_target_rejected(self, client, auth_headers, setup):
        resp = await client.post(
            _schedules_url(setup),
            json={
                "target_type": "agent", "target_id": "00000000-0000-0000-0000-000000000000",
                "input": "x", "schedule_type": "once",
                "run_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text

    async def test_unknown_timezone_rejected(self, client, auth_headers, setup):
        resp = await client.post(
            _schedules_url(setup),
            json={
                "target_type": "agent", "target_id": setup["agent"]["id"],
                "input": "x", "schedule_type": "cron", "cron": "0 9 * * *",
                "timezone": "Not/AZone",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text

    async def test_list_filter_by_target(self, client, auth_headers, setup):
        run_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        await client.post(
            _schedules_url(setup),
            json={
                "target_type": "agent", "target_id": setup["agent"]["id"],
                "input": "x", "schedule_type": "once", "run_at": run_at,
            },
            headers=auth_headers,
        )
        listed = await client.get(
            _schedules_url(setup),
            params={"target_type": "agent", "target_id": setup["agent"]["id"]},
            headers=auth_headers,
        )
        assert listed.status_code == 200, listed.text
        assert listed.json()["total"] == 1

    async def test_disable_and_delete(self, client, auth_headers, setup):
        run_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        created = await client.post(
            _schedules_url(setup),
            json={
                "target_type": "agent", "target_id": setup["agent"]["id"],
                "input": "x", "schedule_type": "once", "run_at": run_at,
            },
            headers=auth_headers,
        )
        sid = created.json()["id"]
        patched = await client.patch(
            f"{_schedules_url(setup)}/{sid}", json={"enabled": False}, headers=auth_headers,
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["enabled"] is False
        deleted = await client.delete(f"{_schedules_url(setup)}/{sid}", headers=auth_headers)
        assert deleted.status_code == 200, deleted.text
        gone = await client.get(f"{_schedules_url(setup)}/{sid}", headers=auth_headers)
        assert gone.status_code == 404

    async def test_run_now_fires_manual_run(self, client, auth_headers, setup, db_session, monkeypatch):
        _install_plain_answer(monkeypatch)
        run_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        created = await client.post(
            _schedules_url(setup),
            json={
                "target_type": "agent", "target_id": setup["agent"]["id"],
                "input": "Run now please.", "schedule_type": "once", "run_at": run_at,
            },
            headers=auth_headers,
        )
        sid = created.json()["id"]
        resp = await client.post(f"{_schedules_url(setup)}/{sid}/run-now", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        run = await _wait_for_run(db_session, resp.json()["run_id"])
        assert run is not None and run["status"] == "completed"
        assert run["trigger_source"] == "manual"
        after = await client.get(f"{_schedules_url(setup)}/{sid}", headers=auth_headers)
        assert after.json()["run_count"] == 1
        assert after.json()["enabled"] is True


class TestSchedulerTick:
    async def test_once_schedule_fires_once_then_disables(
        self, client, auth_headers, setup, db_session, monkeypatch
    ):
        _install_plain_answer(monkeypatch)
        now = datetime.now(timezone.utc)
        run_at = now + timedelta(minutes=1)
        schedule = await run_schedule_service.create_schedule(
            db_session, setup["ws"]["id"], "agent", setup["agent"]["id"],
            "Tick once.", "once", run_at=run_at.isoformat(),
            created_by=setup["user"]["id"],
        )
        # Too early: nothing fires.
        assert await run_schedule_service.fire_due_schedules(db_session, now) == 0
        # At run_at: fires once, disables itself.
        assert await run_schedule_service.fire_due_schedules(db_session, run_at) == 1
        run = await _wait_for_run(db_session, _last_run_id(db_session, schedule["id"]))
        assert run is not None and run["status"] == "completed"
        assert run["trigger_source"] == "schedule"
        assert run["output"] == "Scheduled hello."
        # A later tick never fires it again.
        assert await run_schedule_service.fire_due_schedules(
            db_session, run_at + timedelta(minutes=5)
        ) == 0
        after = await run_schedule_service.get_schedule_by_id(db_session, schedule["id"])
        assert after["enabled"] is False
        assert after["next_run_at"] is None

    async def test_cron_schedule_fires_once_per_interval(
        self, client, auth_headers, setup, db_session, monkeypatch
    ):
        _install_plain_answer(monkeypatch)
        now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
        schedule = await run_schedule_service.create_schedule(
            db_session, setup["ws"]["id"], "agent", setup["agent"]["id"],
            "Every five.", "cron", cron="*/5 * * * *", timezone_name="UTC",
            created_by=setup["user"]["id"],
        )
        assert await run_schedule_service.fire_due_schedules(db_session, now) == 1
        # Same minute again: deduped, no double fire.
        assert await run_schedule_service.fire_due_schedules(db_session, now) == 0
        # Next interval: fires again.
        assert await run_schedule_service.fire_due_schedules(
            db_session, now + timedelta(minutes=5)
        ) == 1
        after = await run_schedule_service.get_schedule_by_id(db_session, schedule["id"])
        assert after["run_count"] == 2
        assert after["enabled"] is True
        assert after["next_run_at"] is not None

    async def test_cron_uses_schedule_timezone(
        self, client, auth_headers, setup, db_session, monkeypatch
    ):
        _install_plain_answer(monkeypatch)
        # 09:00 in Asia/Kolkata is 03:30 UTC. At 03:30 UTC the schedule
        # is due; at 09:00 UTC it is not.
        schedule = await run_schedule_service.create_schedule(
            db_session, setup["ws"]["id"], "agent", setup["agent"]["id"],
            "Morning digest.", "cron", cron="0 9 * * *", timezone_name="Asia/Kolkata",
            created_by=setup["user"]["id"],
        )
        due = datetime(2026, 12, 5, 3, 30, tzinfo=timezone.utc)
        assert await run_schedule_service.fire_due_schedules(db_session, due) == 1
        not_due = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
        assert await run_schedule_service.fire_due_schedules(db_session, not_due) == 0

    async def test_missing_target_disables_with_reason(
        self, client, auth_headers, setup, db_session, monkeypatch
    ):
        _install_plain_answer(monkeypatch)
        now = datetime.now(timezone.utc)
        schedule = await run_schedule_service.create_schedule(
            db_session, setup["ws"]["id"], "agent", setup["agent"]["id"],
            "Ghost run.", "once", run_at=(now + timedelta(minutes=1)).isoformat(),
            created_by=setup["user"]["id"],
        )
        agent = dict(setup["agent"])
        agent["deleted_at"] = now.isoformat()
        db_session.set(agent_service.AGENTS, agent["id"], agent)
        assert await run_schedule_service.fire_due_schedules(
            db_session, now + timedelta(minutes=1)
        ) == 0
        after = await run_schedule_service.get_schedule_by_id(db_session, schedule["id"])
        assert after["enabled"] is False
        assert after["last_error"] is not None

    async def test_scheduler_tick_fires_schedules_too(
        self, client, auth_headers, setup, db_session, monkeypatch
    ):
        from app.core.scheduler import scheduler_tick

        _install_plain_answer(monkeypatch)
        now = datetime.now(timezone.utc)
        schedule = await run_schedule_service.create_schedule(
            db_session, setup["ws"]["id"], "agent", setup["agent"]["id"],
            "Tick via scheduler.", "once",
            run_at=(now + timedelta(minutes=1)).isoformat(),
            created_by=setup["user"]["id"],
        )
        # scheduler_tick uses real now: the schedule is due in a minute,
        # so nothing fires yet. Move it due by editing run_at directly
        # (create validates future, so the row is edited after the fact).
        schedule["run_at"] = (now - timedelta(seconds=30)).isoformat()
        schedule["next_run_at"] = schedule["run_at"]
        db_session.set(RUN_SCHEDULES, schedule["id"], schedule)
        assert await scheduler_tick(db_session) >= 1
        after = await run_schedule_service.get_schedule_by_id(db_session, schedule["id"])
        run = await _wait_for_run(db_session, after.get("last_run_id") or "")
        assert run is not None and run["status"] == "completed"
        assert run["trigger_source"] == "schedule"


class TestDeletedWorkspace:
    """S-P0-1: deleting a workspace must stop its schedules.

    Two layers: the delete cascades to the schedule rows, and the
    scheduler tick itself refuses to fire anything whose workspace
    is deleted (covers schedules created before the cascade existed).
    """

    async def _make_schedule(self, db_session, setup, minutes=1):
        now = datetime.now(timezone.utc)
        return await run_schedule_service.create_schedule(
            db_session, setup["ws"]["id"], "agent", setup["agent"]["id"],
            "Doomed run.", "once",
            run_at=(now + timedelta(minutes=minutes)).isoformat(),
            created_by=setup["user"]["id"],
        ), now

    async def test_delete_workspace_retires_its_schedules(
        self, client, auth_headers, setup, db_session
    ):
        from app.services import workspace_service

        schedule, _ = await self._make_schedule(db_session, setup)
        await workspace_service.delete_workspace(db_session, setup["ws"])
        # Retired, not just disabled: the row is soft-deleted.
        assert await run_schedule_service.get_schedule_by_id(db_session, schedule["id"]) is None
        raw = db_session.get(RUN_SCHEDULES, schedule["id"])
        assert raw["deleted_at"] is not None
        assert raw["enabled"] is False

    async def test_tick_never_fires_schedule_on_deleted_workspace(
        self, client, auth_headers, setup, db_session, monkeypatch
    ):
        """Tick layer on its own: workspace deleted without the cascade."""
        _install_plain_answer(monkeypatch)
        schedule, now = await self._make_schedule(db_session, setup)
        ws = dict(setup["ws"])
        ws["deleted_at"] = now.isoformat()
        db_session.set(WORKSPACES, ws["id"], ws)
        assert await run_schedule_service.fire_due_schedules(
            db_session, now + timedelta(minutes=1)
        ) == 0
        # The tick retires the schedule so it can never fire later.
        raw = db_session.get(RUN_SCHEDULES, schedule["id"])
        assert raw["deleted_at"] is not None
        assert raw["enabled"] is False
        assert await run_schedule_service.fire_due_schedules(
            db_session, now + timedelta(minutes=2)
        ) == 0

    async def test_deleted_workspace_end_to_end_no_run_no_spend(
        self, client, auth_headers, setup, db_session, monkeypatch
    ):
        """Create, schedule, delete, tick: no run fires at all."""
        from app.services import run_store, workspace_service

        _install_plain_answer(monkeypatch)
        schedule, now = await self._make_schedule(db_session, setup)
        await workspace_service.delete_workspace(db_session, setup["ws"])
        assert await run_schedule_service.fire_due_schedules(
            db_session, now + timedelta(minutes=1)
        ) == 0
        runs, total = await run_store.list_runs(db_session, setup["agent"]["id"])
        assert total == 0

    async def test_live_workspace_schedule_still_fires(
        self, client, auth_headers, setup, db_session, monkeypatch
    ):
        _install_plain_answer(monkeypatch)
        schedule, now = await self._make_schedule(db_session, setup)
        assert await run_schedule_service.fire_due_schedules(
            db_session, now + timedelta(minutes=1)
        ) == 1

    async def test_workflow_cron_in_deleted_workspace_never_fires(
        self, db_session: FirestoreDB, test_user: dict, monkeypatch
    ):
        """Same leak class for workflow cron triggers (scheduler tick)."""
        from app.core import scheduler as sched
        from app.core.enums import WorkflowStatus
        from app.schemas.workflow import WorkflowCreate
        from app.schemas.workspace import WorkspaceCreate
        from app.services import workflow_service, workspace_service

        ws = await workspace_service.create_workspace(
            db_session, WorkspaceCreate(name="WF Deleted WS"), owner=test_user
        )
        wf = await workflow_service.create_workflow(
            db_session, ws["id"],
            WorkflowCreate(
                name="Doomed WF", trigger_type="schedule", schedule_cron="* * * * *",
                dag_definition={"nodes": [{"id": "a1", "type": "agent", "name": "Nope"}], "edges": []},
            ),
        )
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)
        monkeypatch.setattr(sched, "_schedule", lambda db, fn, **kw: None)
        ws["deleted_at"] = datetime.now(timezone.utc).isoformat()
        db_session.set(WORKSPACES, ws["id"], ws)
        assert await sched.scheduler_tick(db_session) == 0
        execs, total = await workflow_service.list_executions(db_session, wf["id"])
        assert total == 0


def _last_run_id(db_session, schedule_id):
    schedule = db_session.get(RUN_SCHEDULES, schedule_id)
    return schedule.get("last_run_id") if schedule else None


class TestTriggerSource:
    async def test_agent_run_records_api_trigger_source(
        self, client, auth_headers, setup, monkeypatch
    ):
        _install_plain_answer(monkeypatch, "API hello.")
        url = f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['agent']['id']}/runs"
        resp = await client.post(
            url,
            json={"input": "Hi from outside.", "mode": "sync", "trigger_source": "api"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed"
        trace = await client.get(f"{url}/{body['run_id']}", headers=auth_headers)
        assert trace.json()["trigger_source"] == "api"
        listed = await client.get(url, params={"trigger_source": "api"}, headers=auth_headers)
        assert listed.json()["total"] == 1
        listed_manual = await client.get(url, params={"trigger_source": "manual"}, headers=auth_headers)
        assert listed_manual.json()["total"] == 0

    async def test_agent_run_defaults_to_manual(
        self, client, auth_headers, setup, monkeypatch
    ):
        _install_plain_answer(monkeypatch)
        url = f"/api/v1/workspaces/{setup['ws']['id']}/agents/{setup['agent']['id']}/runs"
        resp = await client.post(url, json={"input": "Hi.", "mode": "sync"}, headers=auth_headers)
        assert resp.status_code == 200, resp.text
        trace = await client.get(f"{url}/{resp.json()['run_id']}", headers=auth_headers)
        assert trace.json()["trigger_source"] == "manual"


class TestWorkflowCronTriggerSource:
    async def test_workflow_cron_fires_execution_with_schedule_trigger_source(
        self, db_session: FirestoreDB, test_user: dict, monkeypatch
    ):
        """C5: a workflow cron fires an execution with trigger_source='schedule'."""
        from app.core import scheduler as sched
        from app.core.enums import WorkflowStatus
        from app.schemas.workflow import WorkflowCreate
        from app.schemas.workspace import WorkspaceCreate
        from app.services import workflow_service, workspace_service

        ws = await workspace_service.create_workspace(
            db_session, WorkspaceCreate(name="WF Cron WS"), owner=test_user
        )
        wf = await workflow_service.create_workflow(
            db_session,
            ws["id"],
            WorkflowCreate(
                name="Cron WF",
                trigger_type="schedule",
                schedule_cron="* * * * *",
                dag_definition={"nodes": [{"id": "a1", "type": "agent", "name": "Nope"}], "edges": []},
            ),
        )
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)

        monkeypatch.setattr(sched, "_schedule", lambda db, fn, **kw: None)

        assert await sched.scheduler_tick(db_session) == 1
        execs, total = await workflow_service.list_executions(db_session, wf["id"])
        assert total == 1
        assert execs[0]["trigger_source"] == "schedule"
        assert execs[0]["triggered_by"] == "scheduler"
