"""Phase 8 workflow pause/resume + workflow cron interconnection tests.

These prove the links, not the pieces: a workflow paused mid-DAG must
stop before the next node, keep its partial results, and resume without
re-running nodes that already ran; a cron schedule must fire on the
right day in the workflow's own timezone, exactly once per minute, and
a firing that cannot start must leave a visible FAILED row instead of
vanishing.
"""

from datetime import datetime, timezone

import pytest

from app.core.collections import SCHEDULER_CLAIMS
from app.core.db import FirestoreDB
from app.core.enums import (
    AgentStatus,
    ToolAuthType,
    ToolType,
    WorkflowExecutionStatus,
    WorkflowStatus,
)
from app.schemas.agent import AgentCreate
from app.schemas.tool import ToolCreate
from app.schemas.workflow import WorkflowCreate
from app.services import agent_service, execution_engine, tool_service, workflow_service


async def fake_route_chat_completion(
    db, request, workspace_id=None, agent_id=None, execution_id=None,
    use_fallback=True, preferred_provider=None, user_id=None, run=None,
):
    from datetime import datetime, timezone

    from app.core.enums import LLMProvider
    from app.schemas.mcp import ChatCompletionResponse

    return ChatCompletionResponse(
        id="chatcmpl-fake",
        model=request.model,
        provider=preferred_provider or LLMProvider.GROQ,
        choices=[{"index": 0, "message": {"role": "assistant", "content": "Hello from fake LLM"}, "finish_reason": "stop"}],
        usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        cost_usd=0.0001,
        created=datetime.now(timezone.utc),
    )


@pytest.fixture(autouse=True)
def fake_gateway(monkeypatch):
    monkeypatch.setattr(execution_engine.mcp_service, "route_chat_completion", fake_route_chat_completion)


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Phase8 Cron WS", description="pause/cron tests"),
        owner=test_user,
    )


@pytest.fixture
async def agent(db_session: FirestoreDB, ws: dict):
    created = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name="Engine Agent",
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
async def tool(db_session: FirestoreDB, ws: dict):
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
async def workflow(db_session: FirestoreDB, ws: dict, tool: dict):
    created = await workflow_service.create_workflow(
        db_session,
        ws["id"],
        WorkflowCreate(
            name="Pause Pipeline",
            description="agent -> tool",
            trigger_type="manual",
            dag_definition={
                "nodes": [
                    {"id": "a1", "type": "agent", "name": "Engine Agent"},
                    {"id": "t1", "type": "tool", "name": "Echo Tool", "config": {"tool_id": tool["id"]}},
                ],
                "edges": [{"source": "a1", "target": "t1"}],
            },
        ),
    )
    created["status"] = WorkflowStatus.ACTIVE.value
    db_session.set(workflow_service.WORKFLOWS, created["id"], created)
    return created


@pytest.fixture
def fake_http(monkeypatch):
    calls: list = []

    class FakeResp:
        status_code = 200

        def json(self):
            return {"echo": "ok"}

    class FakeClient:
        def __init__(self, timeout=60, **kwargs):
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def request(self, *a, **kw):
            calls.append((a, kw))
            return FakeResp()

    monkeypatch.setattr("httpx.AsyncClient", FakeClient)
    monkeypatch.setattr(
        "app.services.execution_engine.check_url_allowed", lambda url: url
    )
    return calls


async def _run(db_session, workflow):
    execution = await workflow_service.create_execution(
        db_session, workflow, input_data={"input": "go"}, triggered_by="tester"
    )
    execution = await workflow_service.start_execution(db_session, execution)
    await execution_engine.run_workflow_execution(db_session, execution["id"])
    return await workflow_service.get_execution(db_session, execution["id"])


class TestWorkflowPauseResume:
    async def test_pause_between_nodes_then_resume_without_rerun(
        self, db_session, ws, agent, tool, workflow, fake_http, monkeypatch
    ):
        from app.services import execution_graph_service

        real_node = execution_engine._execute_workflow_node
        paused = {"done": False}

        async def pausing_node(db, wf, execution, node, context, graph_nodes, **kw):
            out = await real_node(db, wf, execution, node, context, graph_nodes, **kw)
            if not paused["done"]:
                paused["done"] = True
                await workflow_service.pause_execution(
                    db, await workflow_service.get_execution(db, execution["id"])
                )
            return out

        monkeypatch.setattr(execution_engine, "_execute_workflow_node", pausing_node)

        execution = await workflow_service.create_execution(
            db_session, workflow, input_data={"input": "go"}, triggered_by="tester"
        )
        execution = await workflow_service.start_execution(db_session, execution)
        await execution_engine.run_workflow_execution(db_session, execution["id"])

        mid = await workflow_service.get_execution(db_session, execution["id"])
        assert mid["status"] == WorkflowExecutionStatus.PAUSED.value
        assert "a1" in (mid.get("snapshot") or {}).get("context", {})
        assert (mid.get("snapshot") or {}).get("completed_nodes") == ["a1"]
        nodes = await execution_graph_service.list_execution_nodes(db_session, execution["id"])
        assert {n["node_type"] for n in nodes} == {"agent_call"}
        assert len(fake_http) == 0  # the tool node never ran

        resumed = await workflow_service.resume_execution(db_session, mid)
        assert resumed["status"] == WorkflowExecutionStatus.RUNNING.value
        await execution_engine.run_workflow_execution(db_session, execution["id"])

        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert "a1" in done["output_data"]["results"]
        assert "t1" in done["output_data"]["results"]
        nodes = await execution_graph_service.list_execution_nodes(db_session, execution["id"])
        types = [n["node_type"] for n in nodes]
        assert types.count("agent_call") == 1  # a1 did not re-run
        assert types.count("tool_call") == 1
        assert len(fake_http) == 1  # the tool fired exactly once

    async def test_cancel_between_nodes_stops_the_run(
        self, db_session, ws, agent, tool, workflow, fake_http, monkeypatch
    ):
        real_node = execution_engine._execute_workflow_node
        cancelled = {"done": False}

        async def cancelling_node(db, wf, execution, node, context, graph_nodes, **kw):
            out = await real_node(db, wf, execution, node, context, graph_nodes, **kw)
            if not cancelled["done"]:
                cancelled["done"] = True
                await workflow_service.cancel_execution(
                    db, await workflow_service.get_execution(db, execution["id"])
                )
            return out

        monkeypatch.setattr(execution_engine, "_execute_workflow_node", cancelling_node)

        execution = await workflow_service.create_execution(
            db_session, workflow, input_data={"input": "go"}, triggered_by="tester"
        )
        execution = await workflow_service.start_execution(db_session, execution)
        await execution_engine.run_workflow_execution(db_session, execution["id"])

        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == WorkflowExecutionStatus.CANCELLED.value
        assert len(fake_http) == 0

    async def test_resume_endpoint_reschedules_the_engine(
        self, client, auth_headers, db_session, ws, agent, tool, workflow, fake_http
    ):
        execution = await workflow_service.create_execution(
            db_session, workflow, input_data={"input": "go"}, triggered_by="tester"
        )
        execution = await workflow_service.start_execution(db_session, execution)
        await workflow_service.pause_execution(db_session, execution)
        execution["snapshot"] = {"context": {"a1": "already done"}, "completed_nodes": ["a1"]}
        db_session.set(workflow_service.WORKFLOW_EXECUTIONS, execution["id"], execution)

        resp = await client.post(
            f"/api/v1/workspaces/{ws['id']}/workflows/{workflow['id']}/executions/{execution['id']}/resume",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "running"

        import asyncio

        for _ in range(50):
            done = await workflow_service.get_execution(db_session, execution["id"])
            if done["status"] == WorkflowExecutionStatus.COMPLETED.value:
                break
            await asyncio.sleep(0.1)
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        assert "t1" in done["output_data"]["results"]
        assert len(fake_http) == 1


class TestWorkflowCronTimezone:
    def _schedule_workflow(self, db_session, ws, cron, tz):
        from app.schemas.workflow import WorkflowCreate

        return workflow_service.create_workflow(
            db_session,
            ws["id"],
            WorkflowCreate(
                name="Cron WF",
                description="cron",
                trigger_type="schedule",
                schedule_cron=cron,
                schedule_timezone=tz,
                dag_definition={
                    "nodes": [{"id": "a1", "type": "agent", "name": "Engine Agent"}],
                    "edges": [],
                },
            ),
        )

    async def test_sunday_cron_fires_sunday_not_monday(self, db_session):
        from app.core.scheduler import cron_matches

        sunday = datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc)  # a Sunday
        monday = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
        assert sunday.weekday() == 6
        assert cron_matches("0 9 * * 0", sunday) is True
        assert cron_matches("0 9 * * 0", monday) is False
        assert cron_matches("0 9 * * 7", sunday) is True

    async def test_fires_in_workflow_timezone_not_utc(self, db_session, ws, agent, monkeypatch):
        from app.core.scheduler import scheduler_tick

        wf = await self._schedule_workflow(db_session, ws, "0 9 * * *", "Asia/Kolkata")
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)

        # 09:00 in Kolkata is 03:30 UTC: fires.
        fired = await scheduler_tick(db_session, now=datetime(2026, 12, 6, 3, 30, tzinfo=timezone.utc))
        assert fired == 1
        rows = db_session.query(workflow_service.WORKFLOW_EXECUTIONS, "workflow_id", wf["id"])
        assert len(rows) == 1
        assert rows[0]["triggered_by"] == "scheduler"

    async def test_does_not_fire_at_utc_nine_when_timezone_is_kolkata(self, db_session, ws):
        from app.core.scheduler import scheduler_tick

        wf = await self._schedule_workflow(db_session, ws, "0 9 * * *", "Asia/Kolkata")
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)

        fired = await scheduler_tick(db_session, now=datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc))
        assert fired == 0
        assert db_session.query(workflow_service.WORKFLOW_EXECUTIONS, "workflow_id", wf["id"]) == []

    async def test_same_minute_twice_fires_once(self, db_session, ws, agent):
        from app.core.scheduler import scheduler_tick

        wf = await self._schedule_workflow(db_session, ws, "* * * * *", "UTC")
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)
        now = datetime(2026, 12, 6, 10, 15, tzinfo=timezone.utc)

        assert await scheduler_tick(db_session, now=now) == 1
        assert await scheduler_tick(db_session, now=now) == 0
        rows = db_session.query(workflow_service.WORKFLOW_EXECUTIONS, "workflow_id", wf["id"])
        assert len(rows) == 1
        # The firing claim, specifically: the durable queue keeps its
        # own claim/marker rows in the same collection now.
        claims = [
            c for c in db_session.query("scheduler_claims")
            if c["id"] == f"{wf['id']}:2026-12-06T10:15"
        ]
        assert len(claims) == 1

    async def test_preexisting_claim_blocks_a_second_firing(self, db_session, ws):
        from app.core.scheduler import scheduler_tick

        wf = await self._schedule_workflow(db_session, ws, "* * * * *", "UTC")
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)
        db_session.set(SCHEDULER_CLAIMS, f"{wf['id']}:2026-12-06T10:15", {
            "workflow_id": str(wf["id"]), "minute": "2026-12-06T10:15", "timezone": "UTC",
        })
        assert await scheduler_tick(db_session, now=datetime(2026, 12, 6, 10, 15, tzinfo=timezone.utc)) == 0
        assert db_session.query(workflow_service.WORKFLOW_EXECUTIONS, "workflow_id", wf["id"]) == []

    async def test_failed_start_leaves_a_failed_row(self, db_session, ws, monkeypatch):
        from app.core.scheduler import scheduler_tick

        wf = await self._schedule_workflow(db_session, ws, "* * * * *", "UTC")
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)

        async def boom(*a, **kw):
            raise RuntimeError("cannot create execution")

        monkeypatch.setattr(workflow_service, "create_execution", boom)
        fired = await scheduler_tick(db_session, now=datetime(2026, 12, 6, 10, 15, tzinfo=timezone.utc))
        assert fired == 0
        rows = db_session.query(workflow_service.WORKFLOW_EXECUTIONS, "workflow_id", wf["id"])
        assert len(rows) == 1
        assert rows[0]["status"] == WorkflowExecutionStatus.FAILED.value
        assert rows[0]["triggered_by"] == "scheduler"
        assert "cannot create execution" in rows[0]["error_message"]

    async def test_bad_timezone_rejected_at_save(self, db_session, ws):
        from app.schemas.workflow import WorkflowCreate

        with pytest.raises(workflow_service.WorkflowError, match="unknown timezone"):
            await workflow_service.create_workflow(
                db_session,
                ws["id"],
                WorkflowCreate(
                    name="Bad TZ",
                    description="bad",
                    trigger_type="schedule",
                    schedule_cron="0 9 * * *",
                    schedule_timezone="Mars/Olympus",
                    dag_definition={
                        "nodes": [{"id": "a1", "type": "agent", "name": "Engine Agent"}],
                        "edges": [],
                    },
                ),
            )

    async def test_bad_cron_rejected_at_save(self, db_session, ws):
        from app.schemas.workflow import WorkflowCreate

        with pytest.raises(workflow_service.WorkflowError):
            await workflow_service.create_workflow(
                db_session,
                ws["id"],
                WorkflowCreate(
                    name="Bad cron",
                    description="bad",
                    trigger_type="schedule",
                    schedule_cron="61 9 * * *",
                    dag_definition={
                        "nodes": [{"id": "a1", "type": "agent", "name": "Engine Agent"}],
                        "edges": [],
                    },
                ),
            )

