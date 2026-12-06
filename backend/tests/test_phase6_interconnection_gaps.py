"""Phase 6 interconnection gaps: backoff timing, explicit stop, and the
scheduled workflow trace.

The acceptance workflow (agent tool + condition + prompt, trace shows
the tool call with its pinned version), the prompt version the Prompts
API shows, retry counts, on_error continue / continue_with_default and
save-time retry validation already have tests in
test_phase6_workflow_nodes.py and test_phase6_node_retry.py. Snapshot
isolation lives in open PR #118 (test_phase6_run_snapshots.py). What was
missing here:

- backoff_ms / backoff_factor were validated at save time but nothing
  proved the engine actually waits, or that the wait grows per attempt.
- on_error "stop" was only ever exercised as the default; no test set
  it explicitly and proved the run fails and downstream nodes never run.
- backoff_factor bounds were never validated at save time.
- a scheduled workflow fired fine, but its agent sub-run was traced as
  manual: the engine never passed the trigger through to the run store.

Uses the in-memory FakeFirestore + scripted gateway / stubbed HTTP
client, so no real LLM or HTTP call is made.
"""

import asyncio
from datetime import datetime, timezone

import pytest

from app.core.db import FirestoreDB
from app.models.agent import AgentStatus
from app.models.tool import ToolAuthType, ToolType
from app.models.workflow import WorkflowExecutionStatus, WorkflowStatus
from app.schemas.agent import AgentCreate
from app.schemas.tool import ToolCreate
from app.schemas.workflow import WorkflowCreate
from app.services import (
    agent_runtime,
    agent_service,
    run_store,
    tool_service,
    workflow_service,
)
from app.services.execution_engine import _trigger_source_for_execution
from tests.test_phase6_node_retry import _flaky_http, _tool_node
from tests.test_phase6_workflow_nodes import (
    _make_workflow,
    _plain_response,
    _run,
)


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Phase6 Gaps WS", description="interconnection gap tests"),
        owner=test_user,
    )


@pytest.fixture
async def plain_agent(db_session: FirestoreDB, ws: dict):
    created = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name="Gap Agent",
            system_prompt="You are a test agent.",
            model_provider="groq",
            model_name="llama-3.3-70b-versatile",
        ),
    )
    created["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, created["id"], created)
    return created


@pytest.fixture
async def echo_tool(db_session: FirestoreDB, ws: dict):
    return await tool_service.create_tool(
        db_session,
        ToolCreate(
            name="Echo Tool",
            slug="echo-tool",
            description="echoes params",
            tool_type=ToolType.CUSTOM,
            source="https://example.test/api",
            parameters={"method": "GET", "url_template": "/echo/{msg}"},
            auth_type=ToolAuthType.NONE,
            is_public=False,
        ),
        workspace_id=ws["id"],
    )


@pytest.fixture
def fake_plain(monkeypatch):
    async def fake(db, request, **kwargs):
        return _plain_response("agent done")

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake)


@pytest.fixture
def record_sleeps(monkeypatch):
    """Record asyncio.sleep delays instead of really waiting."""
    delays = []

    async def fake_sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    return delays


# ─── Backoff actually waits, and grows ────────────────────────


class TestBackoffBehavior:
    async def test_backoff_delays_grow_with_factor(
        self, db_session, ws, echo_tool, monkeypatch, record_sleeps
    ):
        calls = _flaky_http(monkeypatch, failures_before_success=2)
        wf = await _make_workflow(
            db_session,
            ws,
            "Backoff Flow",
            {
                "nodes": [
                    _tool_node(
                        "t1",
                        "Echo Tool",
                        {"tool_id": echo_tool["id"], "retry": {"max_attempts": 3, "backoff_ms": 100, "backoff_factor": 2}},
                    )
                ],
                "edges": [],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert calls["n"] == 3
        # First retry waits backoff_ms, second waits backoff_ms * factor.
        assert record_sleeps == pytest.approx([0.1, 0.2])

    async def test_backoff_default_is_half_a_second(
        self, db_session, ws, echo_tool, monkeypatch, record_sleeps
    ):
        calls = _flaky_http(monkeypatch, failures_before_success=1)
        wf = await _make_workflow(
            db_session,
            ws,
            "Default Backoff Flow",
            {
                "nodes": [
                    _tool_node("t1", "Echo Tool", {"tool_id": echo_tool["id"], "retry": {"max_attempts": 2}})
                ],
                "edges": [],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert calls["n"] == 2
        assert record_sleeps == pytest.approx([0.5])

    async def test_no_backoff_sleep_after_final_attempt(
        self, db_session, ws, echo_tool, monkeypatch, record_sleeps
    ):
        calls = _flaky_http(monkeypatch, failures_before_success=99)
        wf = await _make_workflow(
            db_session,
            ws,
            "Exhausted Backoff Flow",
            {
                "nodes": [
                    _tool_node(
                        "t1",
                        "Echo Tool",
                        {"tool_id": echo_tool["id"], "retry": {"max_attempts": 2, "backoff_ms": 100, "backoff_factor": 2}},
                    )
                ],
                "edges": [],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.FAILED.value
        assert calls["n"] == 2
        # One sleep between attempt 1 and 2, none after the last attempt.
        assert record_sleeps == pytest.approx([0.1])


# ─── Explicit on_error stop ───────────────────────────────────


class TestOnErrorStopExplicit:
    async def test_explicit_stop_fails_run_and_skips_downstream(
        self, db_session, ws, echo_tool, plain_agent, monkeypatch, fake_plain
    ):
        gateway_calls = {"n": 0}

        async def counting_gateway(db, request, **kwargs):
            gateway_calls["n"] += 1
            return _plain_response("agent done")

        monkeypatch.setattr(
            agent_runtime.mcp_service, "route_chat_completion", counting_gateway
        )
        calls = _flaky_http(monkeypatch, failures_before_success=99)
        wf = await _make_workflow(
            db_session,
            ws,
            "Explicit Stop Flow",
            {
                "nodes": [
                    _tool_node("t1", "Echo Tool", {"tool_id": echo_tool["id"], "on_error": "stop"}),
                    {"id": "a1", "type": "agent", "name": "Gap Agent"},
                ],
                "edges": [{"source": "t1", "target": "a1"}],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.FAILED.value
        assert "500" in (done["error_message"] or "")
        assert calls["n"] == 1
        # The downstream agent node never ran: no gateway call, and no
        # graph node was ever created for it (a failed run has no
        # output_data, so the graph is the record).
        assert gateway_calls["n"] == 0
        from app.services import execution_graph_service

        rows = await execution_graph_service.list_execution_nodes(db_session, done["id"])
        assert not [r for r in rows if r["node_name"] == "Gap Agent"]

    async def test_explicit_stop_after_retries_exhausted(
        self, db_session, ws, echo_tool, monkeypatch
    ):
        calls = _flaky_http(monkeypatch, failures_before_success=99)
        wf = await _make_workflow(
            db_session,
            ws,
            "Stop After Retries Flow",
            {
                "nodes": [
                    _tool_node(
                        "t1",
                        "Echo Tool",
                        {
                            "tool_id": echo_tool["id"],
                            "retry": {"max_attempts": 2, "backoff_ms": 0},
                            "on_error": "stop",
                        },
                    )
                ],
                "edges": [],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.FAILED.value
        assert calls["n"] == 2


# ─── Save-time validation: backoff_factor bounds ──────────────


class TestBackoffFactorValidation:
    def test_validate_dag_rejects_bad_backoff_factor(self):
        errors = workflow_service.validate_dag(
            {
                "nodes": [
                    {"id": "a", "type": "agent", "name": "A", "config": {"retry": {"backoff_factor": 0.5}}},
                    {"id": "b", "type": "agent", "name": "B", "config": {"retry": {"backoff_factor": 11}}},
                    {"id": "c", "type": "agent", "name": "C", "config": {"retry": {"backoff_factor": "fast"}}},
                ],
                "edges": [],
            }
        )
        assert sum("backoff_factor" in e for e in errors) == 3

    def test_validate_dag_accepts_backoff_factor_bounds(self):
        errors = workflow_service.validate_dag(
            {
                "nodes": [
                    {"id": "a", "type": "agent", "name": "A", "config": {"retry": {"backoff_factor": 1}}},
                    {"id": "b", "type": "agent", "name": "B", "config": {"retry": {"backoff_factor": 10}}},
                ],
                "edges": [],
            }
        )
        assert errors == []


# ─── Scheduled workflow: the traced run says schedule ─────────


class TestScheduledWorkflowTrace:
    async def test_scheduled_workflow_agent_run_traced_as_schedule(
        self, db_session, ws, plain_agent, fake_plain
    ):
        from app.core.scheduler import scheduler_tick

        wf = await workflow_service.create_workflow(
            db_session,
            ws["id"],
            WorkflowCreate(
                name="Scheduled Trace Flow",
                dag_definition={
                    "nodes": [
                        {"id": "a1", "type": "agent", "name": "Gap Agent"},
                    ],
                    "edges": [],
                },
                trigger_type="schedule",
                schedule_cron="* * * * *",
                schedule_timezone="UTC",
            ),
        )
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)

        fired = await scheduler_tick(
            db_session, now=datetime(2026, 12, 6, 10, 15, tzinfo=timezone.utc)
        )
        assert fired == 1
        rows, _ = await workflow_service.list_executions(db_session, wf["id"])
        assert len(rows) == 1
        execution = rows[0]
        assert execution["triggered_by"] == "scheduler"

        # The scheduler runs the workflow on a background task.
        done = None
        for _ in range(50):
            done = await workflow_service.get_execution(db_session, execution["id"])
            if done["status"] == WorkflowExecutionStatus.COMPLETED.value:
                break
            await asyncio.sleep(0.1)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert done["output_data"]["results"]["a1"]["response"] == "agent done"

        # The traced agent run carries the schedule trigger, not manual.
        runs = db_session.query(run_store.RUNS, "execution_id", str(done["id"]))
        assert len(runs) == 1
        assert runs[0]["trigger_source"] == "schedule"
        assert runs[0]["status"] == "completed"
        steps = await run_store.list_steps(db_session, runs[0]["id"])
        assert len(steps) >= 1

    async def test_manual_workflow_agent_run_traced_as_manual(
        self, db_session, ws, plain_agent, fake_plain
    ):
        wf = await _make_workflow(
            db_session,
            ws,
            "Manual Trace Flow",
            {
                "nodes": [{"id": "a1", "type": "agent", "name": "Gap Agent"}],
                "edges": [],
            },
        )
        done = await _run(db_session, wf)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        runs = db_session.query(run_store.RUNS, "execution_id", str(done["id"]))
        assert len(runs) == 1
        assert runs[0]["trigger_source"] == "manual"


class TestTriggerSourceMapping:
    async def test_trigger_source_mapping(self):
        assert await _trigger_source_for_execution({"triggered_by": "scheduler"}) == "schedule"
        assert await _trigger_source_for_execution({"triggered_by": "webhook"}) == "webhook"
        assert await _trigger_source_for_execution({"triggered_by": "user-123"}) == "manual"
        assert await _trigger_source_for_execution({}) == "manual"
        assert await _trigger_source_for_execution({"triggered_by": None}) == "manual"
