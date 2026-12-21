"""Phase 6c: a run is frozen at run start (G12).

create_execution snapshots the DAG, the workflow version, and every
agent node and prompt node the run touches. A mid-run edit to the
workflow, an agent, or a prompt changes the next run, never the one
already going. Resume after approval reads the same snapshot, and a
scheduled run carries its trigger_source into the trace.

Uses the in-memory FakeFirestore + scripted MCP gateway, so no real LLM
or HTTP call is made.
"""

import asyncio
from datetime import datetime, timezone

import pytest

from app.core.db import FirestoreDB
from app.core.enums import WorkflowExecutionStatus, WorkflowStatus
from app.schemas.prompt import PromptCreate, PromptVersionCreate
from app.schemas.workflow import WorkflowCreate
from app.services import (
    agent_runtime,
    prompt_service,
    run_schedule_service,
    run_store,
    workflow_service,
)
from tests.test_phase6_workflow_nodes import (
    _make_workflow,
    _plain_response,
    plain_agent,
    ws,
)

__all__ = ["plain_agent", "ws"]


@pytest.fixture
def capture_gateway(monkeypatch):
    """Gateway that records every message it was sent, then answers."""
    seen: list[list[str]] = []

    async def fake(db, request, **kwargs):
        contents = []
        for message in request.messages or []:
            if isinstance(message, dict):
                contents.append(str(message.get("content") or ""))
            else:
                contents.append(str(getattr(message, "content", "") or ""))
        seen.append(contents)
        return _plain_response("ok")

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake)
    return seen


async def _make_prompt(db_session, ws, content_v1):
    prompt = await prompt_service.create_prompt(
        db_session,
        PromptCreate(name="Snapshot Prompt", description="phase 6c prompt", initial_content=content_v1),
        workspace_id=ws["id"],
    )
    return prompt


def _edit_workflow(db_session, wf, dag, version=None):
    wf = dict(wf)
    wf["dag_definition"] = dag
    if version is not None:
        wf["version"] = version
    db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)
    return wf


class TestRunSnapshots:
    async def test_workflow_dag_edit_mid_run_does_not_change_run(
        self, db_session, ws, plain_agent, capture_gateway
    ):
        wf = await _make_workflow(
            db_session,
            ws,
            "Snapshot Flow",
            {
                "nodes": [
                    {
                        "id": "a1",
                        "type": "agent",
                        "name": "Plain Agent",
                        "config": {"agent_id": str(plain_agent["id"]), "prompt": "v1 prompt {{input}}"},
                    },
                ],
                "edges": [],
            },
        )
        execution = await workflow_service.create_execution(
            db_session, wf, input_data={"input": "hello"}
        )
        assert execution["run_definition"]["dag_definition"]["nodes"][0]["config"]["prompt"] == "v1 prompt {{input}}"
        assert execution["workflow_version"] == 1

        # Edit the workflow after the run was created: new prompt, new node.
        _edit_workflow(
            db_session,
            wf,
            {
                "nodes": [
                    {
                        "id": "a1",
                        "type": "agent",
                        "name": "Plain Agent",
                        "config": {"agent_id": str(plain_agent["id"]), "prompt": "v2 prompt {{input}}"},
                    },
                    {"id": "late", "type": "agent", "name": "Plain Agent", "config": {"agent_id": str(plain_agent["id"])}},
                ],
                "edges": [],
            },
            version=2,
        )
        execution = await workflow_service.start_execution(db_session, execution)
        from app.services.execution_engine import run_workflow_execution

        await run_workflow_execution(db_session, execution["id"])
        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert done["workflow_version"] == 1
        assert "v1 prompt hello" in " ".join(capture_gateway[0])
        assert "v2 prompt" not in " ".join(capture_gateway[0])
        assert "late" not in done["output_data"]["results"]

    async def test_agent_prompt_edit_mid_run_does_not_change_run(
        self, db_session, ws, plain_agent, capture_gateway
    ):
        wf = await _make_workflow(
            db_session,
            ws,
            "Agent Prompt Flow",
            {
                "nodes": [
                    {"id": "a1", "type": "agent", "name": "Plain Agent", "config": {"agent_id": str(plain_agent["id"])}},
                ],
                "edges": [],
            },
        )
        execution = await workflow_service.create_execution(db_session, wf)
        assert execution["run_definition"]["agents"]["a1"]["system_prompt"] == "You are a test agent."

        plain_agent["system_prompt"] = "EDITED SYSTEM PROMPT"
        db_session.set("agents", plain_agent["id"], plain_agent)

        execution = await workflow_service.start_execution(db_session, execution)
        from app.services.execution_engine import run_workflow_execution

        await run_workflow_execution(db_session, execution["id"])
        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert "You are a test agent." in " ".join(capture_gateway[0])
        assert "EDITED SYSTEM PROMPT" not in " ".join(capture_gateway[0])

    async def test_agent_rename_mid_run_does_not_break_run(
        self, db_session, ws, plain_agent, capture_gateway
    ):
        wf = await _make_workflow(
            db_session,
            ws,
            "Rename Flow",
            {
                "nodes": [
                    {"id": "a1", "type": "agent", "name": "Plain Agent", "config": {"agent_id": str(plain_agent["id"])}},
                ],
                "edges": [],
            },
        )
        execution = await workflow_service.create_execution(db_session, wf)
        plain_agent["name"] = "Renamed Agent"
        db_session.set("agents", plain_agent["id"], plain_agent)

        execution = await workflow_service.start_execution(db_session, execution)
        from app.services.execution_engine import run_workflow_execution

        await run_workflow_execution(db_session, execution["id"])
        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value

    async def test_resume_after_approval_uses_snapshot(
        self, db_session, ws, plain_agent, capture_gateway
    ):
        wf = await _make_workflow(
            db_session,
            ws,
            "Gate Flow",
            {
                "nodes": [
                    {"id": "a1", "type": "agent", "name": "Plain Agent", "config": {"agent_id": str(plain_agent["id"])}},
                    {"id": "g1", "type": "approval_gate", "name": "Human Check"},
                    {
                        "id": "a2",
                        "type": "agent",
                        "name": "Plain Agent",
                        "config": {"agent_id": str(plain_agent["id"]), "prompt": "after gate v1 {{input}}"},
                    },
                ],
                "edges": [
                    {"source": "a1", "target": "g1"},
                    {"source": "g1", "target": "a2"},
                ],
            },
        )
        execution = await workflow_service.create_execution(db_session, wf, input_data={"input": "ticket"})
        execution = await workflow_service.start_execution(db_session, execution)
        from app.services.execution_engine import run_workflow_execution

        await run_workflow_execution(db_session, execution["id"])
        parked = await workflow_service.get_execution(db_session, execution["id"])
        assert parked["status"] == WorkflowExecutionStatus.AWAITING_APPROVAL.value

        # Edit the second agent's prompt while the run waits at the gate.
        _edit_workflow(
            db_session,
            wf,
            {
                "nodes": [
                    {"id": "a1", "type": "agent", "name": "Plain Agent", "config": {"agent_id": str(plain_agent["id"])}},
                    {"id": "g1", "type": "approval_gate", "name": "Human Check"},
                    {
                        "id": "a2",
                        "type": "agent",
                        "name": "Plain Agent",
                        "config": {"agent_id": str(plain_agent["id"]), "prompt": "after gate v2 {{input}}"},
                    },
                ],
                "edges": [
                    {"source": "a1", "target": "g1"},
                    {"source": "g1", "target": "a2"},
                ],
            },
            version=2,
        )
        execution = await workflow_service.approve_execution(db_session, parked)
        await run_workflow_execution(db_session, execution["id"])
        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert "after gate v1 ticket" in " ".join(capture_gateway[-1])
        assert "after gate v2" not in " ".join(capture_gateway[-1])

    async def test_prompt_version_frozen_at_run_start(
        self, db_session, ws, plain_agent
    ):
        prompt = await _make_prompt(db_session, ws, "version one text {{input}}")
        wf = await _make_workflow(
            db_session,
            ws,
            "Prompt Version Flow",
            {
                "nodes": [
                    {"id": "p1", "type": "prompt", "name": "Say it", "config": {"prompt_id": str(prompt["id"])}},
                ],
                "edges": [],
            },
        )
        execution = await workflow_service.create_execution(db_session, wf, input_data={"input": "hello"})
        assert execution["run_definition"]["prompts"]["p1"]["version"] == 1
        assert execution["run_definition"]["prompts"]["p1"]["content"] == "version one text {{input}}"

        await prompt_service.create_version(
            db_session, prompt, PromptVersionCreate(content="version two text {{input}}")
        )
        # Run the execution we froze, not a fresh one.
        execution = await workflow_service.start_execution(db_session, execution)
        from app.services.execution_engine import run_workflow_execution

        await run_workflow_execution(db_session, execution["id"])
        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        output = done["output_data"]["results"]["p1"]
        assert output["text"] == "version one text hello"
        assert output["version"] == 1

    async def test_legacy_execution_without_snapshot_runs_live_dag(
        self, db_session, ws, plain_agent, capture_gateway
    ):
        wf = await _make_workflow(
            db_session,
            ws,
            "Legacy Flow",
            {
                "nodes": [
                    {"id": "a1", "type": "agent", "name": "Plain Agent", "config": {"agent_id": str(plain_agent["id"]), "prompt": "live prompt {{input}}"}},
                ],
                "edges": [],
            },
        )
        # A row from before snapshots existed: no run_definition at all.
        from app.core.db import stamp

        execution = stamp({
            "workflow_id": wf["id"],
            "status": WorkflowExecutionStatus.PENDING.value,
            "input_data": {"input": "hello"},
            "triggered_by": "user",
            "trigger_event": None,
            "output_data": None,
            "error_message": None,
            "started_at": None,
            "completed_at": None,
            "duration_ms": None,
            "checkpoint_path": None,
            "snapshot": None,
        })
        db_session.add(workflow_service.WORKFLOW_EXECUTIONS, execution)
        execution = await workflow_service.start_execution(db_session, execution)
        from app.services.execution_engine import run_workflow_execution

        await run_workflow_execution(db_session, execution["id"])
        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert "live prompt hello" in " ".join(capture_gateway[0])

    async def test_deleted_workflow_row_run_finishes_from_snapshot(
        self, db_session, ws, plain_agent, capture_gateway
    ):
        wf = await _make_workflow(
            db_session,
            ws,
            "Deleted Flow",
            {
                "nodes": [
                    {"id": "a1", "type": "agent", "name": "Plain Agent", "config": {"agent_id": str(plain_agent["id"]), "prompt": "snapshot prompt {{input}}"}},
                ],
                "edges": [],
            },
        )
        execution = await workflow_service.create_execution(db_session, wf, input_data={"input": "hello"})
        wf["deleted_at"] = datetime.now(timezone.utc).isoformat()
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)

        execution = await workflow_service.start_execution(db_session, execution)
        from app.services.execution_engine import run_workflow_execution

        await run_workflow_execution(db_session, execution["id"])
        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert "snapshot prompt hello" in " ".join(capture_gateway[0])


class TestScheduledRuns:
    async def test_scheduled_agent_run_carries_trigger_source_schedule(
        self, db_session, ws, plain_agent, capture_gateway
    ):
        schedule = await run_schedule_service.create_schedule(
            db_session,
            ws["id"],
            "agent",
            str(plain_agent["id"]),
            "say hi",
            "cron",
            cron="*/5 * * * *",
            timezone_name="UTC",
        )
        from datetime import datetime, timedelta, timezone as _tz

        due = datetime.now(_tz.utc).replace(second=0, microsecond=0)
        due += timedelta(minutes=5 - due.minute % 5)
        fired = await run_schedule_service.fire_due_schedules(db_session, due)
        assert fired == 1
        await asyncio.sleep(0.5)
        schedule = await run_schedule_service.get_schedule_by_id(db_session, schedule["id"])
        assert schedule["last_run_id"]
        run = await run_store.get_run(db_session, schedule["last_run_id"])
        assert run["trigger_source"] == "schedule"
        assert run["status"] == "completed"
        steps = await run_store.list_steps(db_session, run["id"])
        assert len(steps) >= 1

    async def test_scheduled_workflow_fires_with_snapshot(
        self, db_session, ws, plain_agent, capture_gateway
    ):
        wf = await workflow_service.create_workflow(
            db_session,
            ws["id"],
            WorkflowCreate(
                name="Scheduled Flow",
                dag_definition={
                    "nodes": [
                        {"id": "a1", "type": "agent", "name": "Plain Agent", "config": {"agent_id": str(plain_agent["id"]), "prompt": "scheduled {{input}}"}},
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

        from app.core.scheduler import scheduler_tick

        fired = await scheduler_tick(db_session)
        assert fired >= 1
        await asyncio.sleep(0.5)
        rows, _ = await workflow_service.list_executions(db_session, wf["id"])
        assert len(rows) == 1
        execution = rows[0]
        assert execution["triggered_by"] == "scheduler"
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert execution["run_definition"]["dag_definition"]["nodes"][0]["config"]["prompt"] == "scheduled {{input}}"
        assert execution["workflow_version"] == 1
