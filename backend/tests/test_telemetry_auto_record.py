"""Telemetry is fed by real runs, not only by manual POSTs.

Before this change the telemetry API existed but nothing ever recorded an
event: the execution engine, the MCP gateway and the workflow runner never
called telemetry_service.create_event, so the Telemetry page and the
dashboard telemetry counts were always empty. These tests prove that agent
and workflow executions now record telemetry events on completion and on
failure.

Uses the in-memory FakeFirestore + the same fake MCP gateway as
test_execution_engine.py, so no real LLM call is made.
"""

import pytest

from app.core.db import FirestoreDB
from app.models.agent import AgentStatus, ExecutionStatus
from app.models.workflow import WorkflowStatus
from app.schemas.agent import AgentCreate
from app.schemas.workflow import WorkflowCreate
from app.services import agent_service, workflow_service
from app.services.telemetry_service import EVENTS


async def fake_route_chat_completion(
    db, request, workspace_id=None, agent_id=None, execution_id=None,
    use_fallback=True, preferred_provider=None, user_id=None, run=None,
    **kwargs,
):
    """Canned gateway response - no real LLM call.

    The real gateway writes one ``llm_calls`` row per call, so this
    fake records one too, joined to the owning run by trace id: since
    T8 the run totals (and the telemetry event cost, which reads them)
    come from the ledger, and a fake that skips the row would leave
    every run at zero spend. See tests/gateway_fake.py.
    """
    from datetime import datetime, timezone

    from app.models.mcp import LLMProvider
    from app.schemas.mcp import ChatCompletionResponse
    from tests.gateway_fake import record_ledger_row

    resp = ChatCompletionResponse(
        id="chatcmpl-fake",
        model=request.model,
        provider=preferred_provider or LLMProvider.GROQ,
        choices=[{"index": 0, "message": {"role": "assistant", "content": "Hello from fake LLM"}, "finish_reason": "stop"}],
        usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        cost_usd=0.0001,
        created=datetime.now(timezone.utc),
    )
    record_ledger_row(
        db, request, resp,
        {"workspace_id": workspace_id, "agent_id": agent_id,
         "execution_id": execution_id, "user_id": user_id, "run": run},
    )
    return resp


@pytest.fixture(autouse=True)
def fake_gateway(monkeypatch):
    from app.services import execution_engine as ee

    monkeypatch.setattr(ee.mcp_service, "route_chat_completion", fake_route_chat_completion)


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    created = await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Telemetry WS", description="telemetry auto-record tests"),
        owner=test_user,
    )
    return created


@pytest.fixture
async def agent(db_session: FirestoreDB, ws: dict):
    created = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name="Telemetry Agent",
            description="test agent",
            system_prompt="You are a test agent.",
            model_provider="groq",
            model_name="llama-3.3-70b-versatile",
            temperature=0.2,
            max_tokens=256,
        ),
    )
    created["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, created["id"], created)
    return created


@pytest.fixture
async def workflow(db_session: FirestoreDB, ws: dict, agent: dict):
    created = await workflow_service.create_workflow(
        db_session,
        ws["id"],
        WorkflowCreate(
            name="Telemetry Pipeline",
            description="single agent node",
            trigger_type="manual",
            dag_definition={
                "nodes": [
                    {"id": "a1", "type": "agent", "name": "Telemetry Agent"},
                ],
            },
        ),
    )
    created["status"] = WorkflowStatus.ACTIVE.value
    db_session.set(workflow_service.WORKFLOWS, created["id"], created)
    return created


def _events_named(db_session, name: str) -> list:
    return db_session.query(EVENTS, "event_name", name)


class TestAgentExecutionTelemetry:
    async def test_completed_agent_execution_records_event(
        self, db_session: FirestoreDB, agent: dict
    ):
        from app.services.execution_engine import run_agent_execution

        execution = await agent_service.create_execution(db_session, agent["id"], None)
        execution = await agent_service.start_execution(db_session, execution)

        await run_agent_execution(db_session, execution["id"])

        done = await agent_service.get_execution_by_id(db_session, execution["id"])
        assert done["status"] == ExecutionStatus.COMPLETED.value

        events = _events_named(db_session, "agent_execution_completed")
        assert len(events) == 1
        event = events[0]
        assert event["execution_id"] == str(execution["id"])
        assert event["workspace_id"] == str(agent["workspace_id"])
        assert event["severity"] == "info"
        assert event["attributes"]["agent_id"] == str(agent["id"])
        assert event["attributes"]["prompt_tokens"] == 10
        assert event["attributes"]["completion_tokens"] == 5
        assert event["cost_usd"] == 0.0001
        assert event["duration_ms"] is not None and event["duration_ms"] >= 0

    async def test_failed_agent_execution_records_error_event(
        self, db_session: FirestoreDB, agent: dict, monkeypatch
    ):
        from app.services import execution_engine as ee

        async def failing_gateway(*args, **kwargs):
            raise RuntimeError("gateway is down")

        monkeypatch.setattr(ee.mcp_service, "route_chat_completion", failing_gateway)
        from app.services.execution_engine import run_agent_execution

        execution = await agent_service.create_execution(db_session, agent["id"], None)
        execution = await agent_service.start_execution(db_session, execution)

        await run_agent_execution(db_session, execution["id"])

        done = await agent_service.get_execution_by_id(db_session, execution["id"])
        assert done["status"] == ExecutionStatus.FAILED.value

        events = _events_named(db_session, "agent_execution_failed")
        assert len(events) == 1
        assert events[0]["severity"] == "error"
        assert "gateway is down" in (events[0]["error_message"] or "")

    async def test_telemetry_failure_does_not_fail_execution(
        self, db_session: FirestoreDB, agent: dict, monkeypatch
    ):
        """If recording telemetry itself throws, the execution still completes."""
        from app.services import execution_engine as ee
        from app.services import telemetry_service

        async def broken_create_event(*args, **kwargs):
            raise RuntimeError("telemetry store is down")

        monkeypatch.setattr(telemetry_service, "create_event", broken_create_event)
        from app.services.execution_engine import run_agent_execution

        execution = await agent_service.create_execution(db_session, agent["id"], None)
        execution = await agent_service.start_execution(db_session, execution)

        await run_agent_execution(db_session, execution["id"])

        done = await agent_service.get_execution_by_id(db_session, execution["id"])
        assert done["status"] == ExecutionStatus.COMPLETED.value


class TestWorkflowExecutionTelemetry:
    async def test_completed_workflow_execution_records_event(
        self, db_session: FirestoreDB, workflow: dict
    ):
        from app.services.execution_engine import run_workflow_execution

        execution = await workflow_service.create_execution(
            db_session, workflow, input_data={"input": "hello"}, triggered_by="test"
        )
        execution = await workflow_service.start_execution(db_session, execution)

        await run_workflow_execution(db_session, execution["id"])

        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == "completed"

        events = _events_named(db_session, "workflow_execution_completed")
        assert len(events) == 1
        assert events[0]["attributes"]["workflow_id"] == str(workflow["id"])
        assert events[0]["severity"] == "info"
