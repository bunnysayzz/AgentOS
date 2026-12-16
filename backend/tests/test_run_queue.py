"""Durable run queue + targeted scheduler queries.

Recovery contract: a queued job survives the process, a running job
whose lease expired is reclaimed and resumed from checkpoint/snapshot,
a live lease is never double-run, approval-parked work is parked not
auto-approved, and attempts exhaust into an honest failed row.
Scheduler contract: per-minute ticks read targeted due-lists, never
full collections.
"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.core.collections import RUN_QUEUE, RUN_SCHEDULES
from app.core.config import settings
from app.core.db import now_iso, stamp
from app.core.scheduler import scheduler_tick
from app.services import budget_service, dashboard_service, run_queue, run_store
from app.services.execution_engine import schedule


def _iso(minutes_ago=0):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


def _agent_row(db, agent_id="agent-1", workspace_id="ws-1"):
    db.set("workspaces", workspace_id, stamp({"id": workspace_id, "name": "WS"}))
    row = stamp({
        "id": agent_id,
        "workspace_id": workspace_id,
        "name": "Agent One",
        "status": "active",
    })
    db.set("agents", agent_id, row)
    return row


def _run_row(db, run_id="run-1", status="pending", **extra):
    row = stamp({
        "id": run_id,
        "agent_id": "agent-1",
        "workspace_id": "ws-1",
        "status": status,
        "input": "do the thing",
        "session_id": "sess-1",
        "user_id": "user-1",
        "checkpoint": None,
        "pending_approval": None,
        "approval_decision": None,
        "parent_run_id": None,
        "team_id": None,
        "orchestrator_id": None,
        "execution_id": None,
        "started_at": _iso(30) if status == "running" else None,
        **extra,
    })
    db.set(run_store.RUNS, run_id, row)
    return row


class TestEnqueueClaim:
    def test_enqueue_dedupes_active_job(self, db_session):
        desc = run_queue.descriptor("agent_run", "run-1", "ws-1", {"input": "x"})
        first = run_queue.enqueue(db_session, desc)
        second = run_queue.enqueue(db_session, desc)
        assert first["id"] == second["id"]
        assert len(db_session.query(RUN_QUEUE)) == 1
        assert first["status"] == "queued"

    @pytest.mark.asyncio
    async def test_live_lease_is_never_double_run(self, db_session):
        job = run_queue.enqueue(
            db_session, run_queue.descriptor("agent_run", "run-1", "ws-1", {})
        )
        started = asyncio.Event()
        release = asyncio.Event()
        runs = 0

        async def _work():
            nonlocal runs
            runs += 1
            started.set()
            await release.wait()

        task = asyncio.create_task(run_queue.execute_job(db_session, job, _work))
        await asyncio.wait_for(started.wait(), timeout=5)
        # A recovery tick racing the live worker gets no claim.
        assert await run_queue.execute_job(db_session, job, _work) is False
        release.set()
        assert await asyncio.wait_for(task, timeout=5) is True
        assert runs == 1
        done = db_session.get(RUN_QUEUE, job["id"])
        assert done["status"] == "done"
        assert done["attempts"] == 1
        assert done["lease_owner"] is None

    @pytest.mark.asyncio
    async def test_expired_lease_is_reclaimed(self, db_session):
        job = run_queue.enqueue(
            db_session, run_queue.descriptor("agent_run", "run-1", "ws-1", {})
        )
        owner = run_queue._claim(db_session, job)
        assert owner is not None
        # Simulate the worker dying: lease in the past, no heartbeat.
        row = db_session.get(RUN_QUEUE, job["id"])
        row["lease_expires_at"] = _iso(5)
        db_session.set(RUN_QUEUE, job["id"], row)

        ran = []

        async def _work():
            ran.append(True)

        assert await run_queue.execute_job(db_session, job, _work) is True
        assert ran == [True]
        assert db_session.get(RUN_QUEUE, job["id"])["attempts"] == 2

    @pytest.mark.asyncio
    async def test_attempts_exhaust_into_dead_letter(self, db_session, monkeypatch):
        monkeypatch.setattr(settings, "RUN_QUEUE_MAX_ATTEMPTS", 2)
        _agent_row(db_session)
        _run_row(db_session, status="running")
        job = run_queue.enqueue(
            db_session, run_queue.descriptor("agent_run", "run-1", "ws-1", {})
        )

        async def _boom():
            raise RuntimeError("provider down")

        assert await run_queue.execute_job(db_session, job, _boom) is True
        row = db_session.get(RUN_QUEUE, job["id"])
        assert row["status"] == "queued"  # requeued with backoff, not lost
        row["available_at"] = _iso(1)
        db_session.set(RUN_QUEUE, job["id"], row)
        assert await run_queue.execute_job(db_session, job, _boom) is True
        row = db_session.get(RUN_QUEUE, job["id"])
        assert row["status"] == "dead"
        run = db_session.get(run_store.RUNS, "run-1")
        assert run["status"] == "failed"
        assert "interrupted" in run["error_message"]


class TestRecoveryDispatch:
    @pytest.mark.asyncio
    async def test_queued_agent_job_dispatches_from_payload(self, db_session, monkeypatch):
        _agent_row(db_session)
        _run_row(db_session, status="pending")
        job = run_queue.enqueue(
            db_session,
            run_queue.descriptor(
                "agent_run", "run-1", "ws-1",
                {"input": "do the thing", "user_id": "user-1"},
            ),
        )
        seen = {}

        async def _fake_background(db, agent, run, body, user_id):
            seen["agent"] = agent["id"]
            seen["input"] = body.input
            seen["user_id"] = user_id
            run["status"] = "completed"
            run_store.save_run(db, run)

        monkeypatch.setattr("app.api.agent_runs._run_background", _fake_background)
        assert await run_queue.execute_job(db_session, job) is True
        assert seen == {"agent": "agent-1", "input": "do the thing", "user_id": "user-1"}
        assert db_session.get(RUN_QUEUE, job["id"])["status"] == "done"

    @pytest.mark.asyncio
    async def test_pending_approval_parks_never_auto_approves(self, db_session):
        _agent_row(db_session)
        _run_row(
            db_session,
            status="running",
            pending_approval={"tool": "send_email", "args": {}},
            checkpoint={"messages": [{"role": "user", "content": "hi"}]},
        )
        job = run_queue.enqueue(
            db_session, run_queue.descriptor("agent_run", "run-1", "ws-1", {})
        )
        assert await run_queue.execute_job(db_session, job) is True
        run = db_session.get(run_store.RUNS, "run-1")
        assert run["status"] == "awaiting_approval"
        assert run["approval_decision"] is None

    @pytest.mark.asyncio
    async def test_workflow_pending_gate_parks(self, db_session):
        from app.services import workflow_service

        db_session.set("workspaces", "ws-1", stamp({"id": "ws-1", "name": "WS"}))

        execution = stamp({
            "id": "exec-1",
            "workflow_id": "wf-1",
            "status": "running",
            "snapshot": {"pending_node": "gate-1", "completed_nodes": []},
            "run_definition": {"dag_definition": {"nodes": [], "edges": []}},
            "started_at": _iso(30),
        })
        db_session.set(workflow_service.WORKFLOW_EXECUTIONS, "exec-1", execution)
        job = run_queue.enqueue(
            db_session,
            run_queue.descriptor("workflow_execution", "exec-1", "ws-1", {}),
        )
        assert await run_queue.execute_job(db_session, job) is True
        row = db_session.get(workflow_service.WORKFLOW_EXECUTIONS, "exec-1")
        assert row["status"] == "awaiting_approval"

    @pytest.mark.asyncio
    async def test_recover_once_requeues_queued_and_orphans(self, db_session, monkeypatch):
        _agent_row(db_session)
        _run_row(db_session, run_id="run-queued", status="pending")
        run_queue.enqueue(
            db_session,
            run_queue.descriptor(
                "agent_run", "run-queued", "ws-1", {"input": "do the thing"}
            ),
        )
        # Legacy orphan: running, quiet, checkpointed, no job row.
        orphan = _run_row(
            db_session,
            run_id="run-orphan",
            status="running",
            checkpoint={"messages": [{"role": "user", "content": "hi"}]},
        )
        # db.set restamps updated_at, so age the stored row directly:
        # a quiet orphan has not checkpointed/saved for a while.
        db_session.client.collection(run_store.RUNS)._store["run-orphan"]["updated_at"] = _iso(30)

        dispatched = []

        async def _fake_dispatch(db, job):
            dispatched.append(job["target_id"])

        monkeypatch.setattr(run_queue, "dispatch", _fake_dispatch)
        started = await run_queue.recover_once(db_session)
        assert started == 2
        for _ in range(50):
            if len(dispatched) == 2:
                break
            await asyncio.sleep(0.02)
        assert sorted(dispatched) == ["run-orphan", "run-queued"]

    @pytest.mark.asyncio
    async def test_recover_orphans_leaves_live_and_child_runs(self, db_session):
        _agent_row(db_session)
        _run_row(db_session, run_id="run-live", status="running")
        _run_row(
            db_session, run_id="run-child", status="running", parent_run_id="run-live"
        )
        db_session.client.collection(run_store.RUNS)._store["run-child"]["updated_at"] = _iso(60)
        assert await run_queue.recover_orphans(db_session) == 0
        assert db_session.query(RUN_QUEUE) == []

    @pytest.mark.asyncio
    async def test_schedule_persists_job_before_running(self, db_session):
        seen_status = []

        async def _work():
            jobs = db_session.query(RUN_QUEUE, "target_id", "run-1")
            seen_status.append(jobs[0]["status"] if jobs else None)

        task = schedule(
            db_session, _work,
            job=run_queue.descriptor("agent_run", "run-1", "ws-1", {"input": "x"}),
        )
        await asyncio.wait_for(task, timeout=5)
        assert seen_status == ["running"]
        assert db_session.query(RUN_QUEUE, "target_id", "run-1")[0]["status"] == "done"

    @pytest.mark.asyncio
    async def test_concurrency_cap_queues_extra_runs(self, db_session, monkeypatch):
        monkeypatch.setattr(settings, "RUN_QUEUE_MAX_CONCURRENT", 1)
        run_queue._semaphores.clear()
        order = []
        release = asyncio.Event()

        async def _first():
            order.append("first-start")
            await release.wait()
            order.append("first-end")

        async def _second():
            order.append("second")

        t1 = schedule(db_session, _first)
        t2 = schedule(db_session, _second)
        await asyncio.sleep(0.1)
        assert order == ["first-start"]
        release.set()
        await asyncio.wait_for(asyncio.gather(t1, t2), timeout=5)
        assert order == ["first-start", "first-end", "second"]
        run_queue._semaphores.clear()


class _RecordingDB:
    """Wrap a db handle and record every query shape."""

    def __init__(self, inner):
        self._inner = inner
        self.queries = []

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def query(self, coll, field=None, value=None):
        self.queries.append(("query", coll, field, value))
        return self._inner.query(coll, field, value)

    def query_filters(self, coll, filters, limit=None):
        self.queries.append(("query_filters", coll, tuple(filters)))
        return self._inner.query_filters(coll, filters, limit=limit)

    def query_since(self, coll, field, value, since_iso, limit=None):
        self.queries.append(("query_since", coll, field, value, since_iso))
        return self._inner.query_since(coll, field, value, since_iso, limit=limit)

    def query_range(self, coll, field, op, value, limit=None):
        self.queries.append(("query_range", coll, field, op, value))
        return self._inner.query_range(coll, field, op, value, limit=limit)


class TestTargetedQueries:
    @pytest.mark.asyncio
    async def test_scheduler_tick_never_full_scans_workflows(self, db_session):
        from app.services import workflow_service

        db_session.set("workspaces", "ws-1", stamp({"id": "ws-1", "name": "WS"}))
        # A manual workflow and a disabled schedule: neither may be
        # read by the per-minute tick, and neither may fire.
        for wf_id, trigger, status in (
            ("wf-manual", "manual", "active"),
            ("wf-off", "schedule", "disabled"),
        ):
            db_session.set(workflow_service.WORKFLOWS, wf_id, stamp({
                "id": wf_id,
                "workspace_id": "ws-1",
                "trigger_type": trigger,
                "status": status,
                "schedule_cron": "* * * * *",
            }))
        recording = _RecordingDB(db_session)
        fired = await scheduler_tick(recording)
        assert fired == 0
        workflow_queries = [q for q in recording.queries if q[1] == workflow_service.WORKFLOWS]
        assert workflow_queries
        assert all(q[0] == "query_filters" for q in workflow_queries)
        assert ("trigger_type", "==", "schedule") in workflow_queries[0][2]
        schedule_queries = [q for q in recording.queries if q[1] == RUN_SCHEDULES]
        assert schedule_queries
        assert all(q[2] == "enabled" for q in schedule_queries)

    def test_budget_rows_use_date_bounded_query(self, db_session):
        recording = _RecordingDB(db_session)
        rows = budget_service._rows_in_period(recording, "ws-1", "monthly")
        assert rows == []
        assert recording.queries
        assert recording.queries[0][0] == "query_since"
        assert recording.queries[0][2] == "workspace_id"

    @pytest.mark.asyncio
    async def test_dashboard_count_live_is_aggregate_minus_deleted(self, db_session):
        for i in range(3):
            db_session.set("agents", f"a-{i}", stamp({
                "id": f"a-{i}", "workspace_id": "ws-1", "name": f"A{i}",
            }))
        db_session.set("agents", "a-dead", stamp({
            "id": "a-dead", "workspace_id": "ws-1", "name": "Dead",
            "deleted_at": now_iso(),
        }))
        db_session.set("agents", "a-other", stamp({
            "id": "a-other", "workspace_id": "ws-2", "name": "Other",
        }))
        recording = _RecordingDB(db_session)
        assert await dashboard_service._count_live(recording, "agents", "ws-1") == 3
        assert any(q[0] == "query_filters" for q in recording.queries)
        assert not any(q[0] == "query" and q[2] == "workspace_id" for q in recording.queries)

    def test_query_filters_range_and_equality(self, db_session):
        for i, (status, created) in enumerate((
            ("queued", "2026-01-01T00:00:00Z"),
            ("queued", "2026-06-01T00:00:00Z"),
            ("done", "2026-01-01T00:00:00Z"),
        )):
            db_session.set(RUN_QUEUE, f"job-{i}", {
                "id": f"job-{i}", "status": status, "created_at": created,
            })
        rows = db_session.query_filters(
            RUN_QUEUE,
            [("status", "==", "queued"), ("created_at", "<", "2026-03-01T00:00:00Z")],
        )
        assert [r["id"] for r in rows] == ["job-0"]
        rows = db_session.query_range(RUN_QUEUE, "created_at", ">=", "2026-03-01T00:00:00Z")
        assert [r["id"] for r in rows] == ["job-1"]


class TestDispatchKinds:
    @pytest.mark.asyncio
    async def test_team_and_orchestrator_dispatch(self, db_session, monkeypatch):
        _agent_row(db_session)
        db_session.set("workspaces", "ws-1", stamp({"id": "ws-1", "name": "WS"}))
        _run_row(db_session, run_id="run-team", status="pending", team_id="team-1")
        _run_row(db_session, run_id="run-orch", status="pending", orchestrator_id="orch-1")
        db_session.set("agent_teams", "team-1", stamp({
            "id": "team-1", "workspace_id": "ws-1", "name": "Team",
            "supervisor_agent_id": "agent-1",
        }))
        db_session.set("orchestrators", "orch-1", stamp({
            "id": "orch-1", "workspace_id": "ws-1", "name": "Orch",
            "supervisor_agent_id": "agent-1", "members": [],
        }))
        seen = []

        async def _fake_team(db, team, run, body, user_id):
            seen.append(("team", team["id"], body.input))

        async def _fake_orch(db, orchestrator, run, body, user_id):
            seen.append(("orch", orchestrator["id"], body.input))

        monkeypatch.setattr("app.api.teams._run_team_background", _fake_team)
        monkeypatch.setattr(
            "app.api.orchestrators._run_orchestrator_background", _fake_orch
        )
        for kind, run_id in (("team_run", "run-team"), ("orchestrator_run", "run-orch")):
            job = run_queue.enqueue(
                db_session,
                run_queue.descriptor(kind, run_id, "ws-1", {"input": "go"}),
            )
            assert await run_queue.execute_job(db_session, job) is True
        assert seen == [("team", "team-1", "go"), ("orch", "orch-1", "go")]

    @pytest.mark.asyncio
    async def test_workflow_pending_dispatch_starts_execution(self, db_session, monkeypatch):
        from app.services import workflow_service

        db_session.set("workspaces", "ws-1", stamp({"id": "ws-1", "name": "WS"}))
        db_session.set(workflow_service.WORKFLOW_EXECUTIONS, "exec-9", stamp({
            "id": "exec-9",
            "workflow_id": "wf-1",
            "status": "pending",
            "snapshot": None,
            "run_definition": {"dag_definition": {"nodes": [], "edges": []}},
        }))
        seen = []

        async def _fake_run(db, execution_id, from_node=None, input_override=None):
            seen.append(execution_id)

        monkeypatch.setattr(
            "app.services.execution_engine.run_workflow_execution", _fake_run
        )
        job = run_queue.enqueue(
            db_session,
            run_queue.descriptor("workflow_execution", "exec-9", "ws-1", {}),
        )
        assert await run_queue.execute_job(db_session, job) is True
        assert seen == ["exec-9"]
        row = db_session.get(workflow_service.WORKFLOW_EXECUTIONS, "exec-9")
        assert row["status"] == "running"

    @pytest.mark.asyncio
    async def test_agent_execution_dispatch(self, db_session, monkeypatch):
        _agent_row(db_session)
        _run_row(
            db_session, run_id="exec-agent", status="pending",
            execution_id="exec-agent",
        )
        seen = []

        async def _fake_run(db, execution_id):
            seen.append(execution_id)

        monkeypatch.setattr(
            "app.services.execution_engine.run_agent_execution", _fake_run
        )
        job = run_queue.enqueue(
            db_session,
            run_queue.descriptor("agent_execution", "exec-agent", "ws-1", {}),
        )
        assert await run_queue.execute_job(db_session, job) is True
        assert seen == ["exec-agent"]

    @pytest.mark.asyncio
    async def test_deleted_workspace_job_never_dispatches(self, db_session):
        _agent_row(db_session)
        _run_row(db_session, status="pending")
        job = run_queue.enqueue(
            db_session,
            run_queue.descriptor("agent_run", "run-1", "ws-gone", {"input": "x"}),
        )
        assert await run_queue.execute_job(db_session, job) is True
        run = db_session.get(run_store.RUNS, "run-1")
        assert run["status"] == "failed"
        assert "workspace is deleted" in run["error_message"]

    def test_sqlite_query_filters(self, tmp_path):
        from app.core.db import SQLiteDB

        db = SQLiteDB(path=tmp_path / "q.db")
        try:
            db.set(RUN_QUEUE, "j1", {"id": "j1", "status": "queued", "created_at": "2026-01-01"})
            db.set(RUN_QUEUE, "j2", {"id": "j2", "status": "done", "created_at": "2026-01-01"})
            rows = db.query_filters(
                RUN_QUEUE,
                [("status", "==", "queued"), ("created_at", "<=", "2026-02-01")],
            )
            assert [r["id"] for r in rows] == ["j1"]
            assert [r["id"] for r in db.query_range(RUN_QUEUE, "status", "!=", "queued")] == ["j2"]
        finally:
            db.close()
