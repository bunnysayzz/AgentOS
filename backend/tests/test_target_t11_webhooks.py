"""T11: webhook fan-out, token rotation, and inbound run triggers.

Proves the three webhook links end to end: orchestrator runs and
workflow executions fan ``run.completed`` / ``run.failed`` out to
subscriptions (the orchestrator per-call ``webhook_url`` post still
fires too); rotating a workflow webhook token makes the old token
404 while the new one works; inbound deliveries land in
``webhook_logs``; a replayed delivery (same token plus payload hash
inside 300s) runs the target once; and an inbound webhook targeting
an agent starts a run with ``trigger_source="webhook"``.
"""

import asyncio
import json
from datetime import datetime, timezone

import pytest

from app.core.db import FirestoreDB
from app.core.enums import (
    AgentStatus,
    LLMProvider,
    WorkflowExecutionStatus,
    WorkflowStatus,
)
from app.schemas.agent import AgentCreate
from app.schemas.mcp import ChatCompletionResponse
from app.schemas.workflow import WorkflowCreate
from app.services import (
    agent_runtime,
    agent_service,
    outbound_webhooks,
    webhook_debugger,
    workflow_service,
)
from tests.gateway_fake import record_ledger_row

HOOK_URL = "https://hooks.example.com/events"
CALLER_URL = "https://caller.example.com/hook"


def _plain_response(content="hello", prompt=10, completion=5, cost=0.0001):
    return ChatCompletionResponse(
        id="chatcmpl-fake",
        model="llama-3.3-70b-versatile",
        provider=LLMProvider.GROQ,
        choices=[{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        usage={"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        cost_usd=cost,
        created=datetime.now(timezone.utc),
    )


def _raw_response(content="hello", prompt=10, completion=5, cost=0.0001):
    return {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "message": {"role": "assistant", "content": content, "tool_calls": []},
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        "cost_usd": cost,
    }


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="T11 WS", description="webhook fan-out/rotate tests"),
        owner=test_user,
    )


@pytest.fixture
async def plain_agent(db_session: FirestoreDB, ws: dict):
    created = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name="Plain Agent",
            description="test agent with no tools",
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
def gateway(monkeypatch):
    """Plain gateway that also writes the ledger row, like the real one."""

    async def fake_plain(db, request, **kwargs):
        resp = _plain_response("hello")
        record_ledger_row(db, request, resp, kwargs)
        return resp

    async def fake_raw(db, request, **kwargs):
        resp = _raw_response("hello")
        record_ledger_row(db, request, resp, kwargs)
        return resp

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)
    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)


@pytest.fixture
def hook_calls(monkeypatch):
    """Fake httpx client that records every outbound POST, never dials out."""
    calls: list[dict] = []

    class FakeResponse:
        status_code = 200
        text = "ok"

    class FakeClient:
        def __init__(self, timeout=10, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, content=None, headers=None, extensions=None):
            calls.append({"url": url, "json": json, "content": content, "headers": headers or {}})
            return FakeResponse()

    monkeypatch.setattr("httpx.AsyncClient", FakeClient)
    return calls


async def _create_sub(client, ws_id, auth_headers, events=("run.completed", "run.failed")):
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/webhook-subscriptions",
        json={"url": HOOK_URL, "events": list(events)},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _make_workflow(db_session, ws, name, dag):
    created = await workflow_service.create_workflow(
        db_session, ws["id"], WorkflowCreate(name=name, dag_definition=dag)
    )
    created["status"] = WorkflowStatus.ACTIVE.value
    db_session.set(workflow_service.WORKFLOWS, created["id"], created)
    return created


async def _run_execution(db_session, workflow, input_data=None):
    from app.services.execution_engine import run_workflow_execution

    execution = await workflow_service.create_execution(
        db_session, workflow, input_data=input_data or {"input": "go"}
    )
    execution = await workflow_service.start_execution(db_session, execution)
    await run_workflow_execution(db_session, execution["id"])
    return await workflow_service.get_execution(db_session, execution["id"])


def _agent_dag(agent_id):
    return {
        "nodes": [
            {"id": "a1", "type": "agent", "name": "First",
             "config": {"agent_id": agent_id, "prompt": "hi"}},
        ],
        "edges": [],
    }


def _transform_dag():
    return {
        "nodes": [
            {"id": "t1", "type": "transform", "name": "Set field",
             "config": {"fields": [{"key": "greeting", "value": "hello"}]}},
        ],
        "edges": [],
    }


async def _wait_for_run(client, auth_headers, ws_id, agent_id, run_id, timeout=10.0):
    deadline = asyncio.get_event_loop().time() + timeout
    while True:
        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/agents/{agent_id}/runs/{run_id}",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        if body.get("status") in ("completed", "failed", "cancelled"):
            return body
        if asyncio.get_event_loop().time() >= deadline:
            return body
        await asyncio.sleep(0.05)


class TestOrchestratorFanOut:
    async def _make_orchestrator(self, client, auth_headers, ws, plain_agent, db_session):
        member2 = await agent_service.create_agent(
            db_session, ws["id"],
            AgentCreate(
                name="Writer", description="writes",
                system_prompt="You write short briefs.",
                model_provider="groq", model_name="llama-3.3-70b-versatile",
                temperature=0.2, max_tokens=256,
            ),
        )
        member2["status"] = AgentStatus.ACTIVE.value
        db_session.set(agent_service.AGENTS, member2["id"], member2)
        resp = await client.post(
            f"/api/v1/workspaces/{ws['id']}/orchestrators",
            json={"name": "Fusion", "strategy": "sequential",
                  "members": [{"agent_id": plain_agent["id"], "role": "researcher"},
                              {"agent_id": member2["id"], "role": "writer"}]},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        return resp.json()

    async def test_orchestrator_run_fans_out_completed(
        self, client, auth_headers, ws, plain_agent, gateway, hook_calls, db_session
    ):
        """An orchestrator run reaches subscriptions as run.completed."""
        await _create_sub(client, ws["id"], auth_headers)
        orch = await self._make_orchestrator(client, auth_headers, ws, plain_agent, db_session)
        resp = await client.post(
            f"/api/v1/workspaces/{ws['id']}/orchestrators/{orch['id']}/runs",
            json={"input": "brief me", "mode": "sync"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        run_id = body["run_id"]

        sub_calls = [c for c in hook_calls if (c["headers"] or {}).get("Host") == "hooks.example.com"]
        assert len(sub_calls) == 1
        payload = json.loads(sub_calls[0]["content"].decode())
        assert payload["event"] == "run.completed"
        assert payload["run_id"] == run_id
        assert payload["orchestrator_id"] == orch["id"]
        assert payload["status"] == "completed"
        assert sub_calls[0]["headers"]["X-AgentOS-Event"] == "run.completed"

    async def test_orchestrator_background_keeps_per_call_post_and_fans_out(
        self, client, auth_headers, ws, plain_agent, gateway, hook_calls, db_session
    ):
        """Background mode: the per-call webhook_url post still fires, plus the fan-out."""
        await _create_sub(client, ws["id"], auth_headers)
        orch = await self._make_orchestrator(client, auth_headers, ws, plain_agent, db_session)
        resp = await client.post(
            f"/api/v1/workspaces/{ws['id']}/orchestrators/{orch['id']}/runs",
            json={"input": "brief me", "mode": "background", "webhook_url": CALLER_URL},
            headers=auth_headers,
        )
        assert resp.status_code == 202, resp.text
        run_id = resp.json()["run_id"]
        deadline = asyncio.get_event_loop().time() + 10.0
        while True:
            sub_calls = [c for c in hook_calls if (c["headers"] or {}).get("Host") == "hooks.example.com"]
            caller_calls = [c for c in hook_calls if (c["headers"] or {}).get("Host") == "caller.example.com"]
            if sub_calls and caller_calls:
                break
            if asyncio.get_event_loop().time() >= deadline:
                break
            await asyncio.sleep(0.05)
        assert len(sub_calls) == 1
        payload = json.loads(sub_calls[0]["content"].decode())
        assert payload["event"] == "run.completed"
        assert payload["run_id"] == run_id
        assert len(caller_calls) == 1
        assert caller_calls[0]["json"]["run_id"] == run_id


class TestWorkflowFanOut:
    async def test_workflow_execution_fans_out_completed(
        self, client, auth_headers, ws, plain_agent, gateway, hook_calls, db_session
    ):
        """A finished workflow execution reaches subscriptions as run.completed."""
        await _create_sub(client, ws["id"], auth_headers)
        wf = await _make_workflow(db_session, ws, "T11 wf", _agent_dag(plain_agent["id"]))
        execution = await _run_execution(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.COMPLETED.value

        sub_calls = [c for c in hook_calls if (c["headers"] or {}).get("Host") == "hooks.example.com"]
        assert len(sub_calls) == 1
        payload = json.loads(sub_calls[0]["content"].decode())
        assert payload["event"] == "run.completed"
        assert payload["run_id"] == str(execution["id"])
        assert payload["workflow_id"] == str(wf["id"])
        assert payload["execution_id"] == str(execution["id"])
        assert payload["status"] == "completed"

    async def test_workflow_execution_fans_out_failed(
        self, client, auth_headers, ws, plain_agent, hook_calls, db_session, monkeypatch
    ):
        """A failed workflow execution reaches subscriptions as run.failed."""
        await _create_sub(client, ws["id"], auth_headers)

        async def failing_gateway(db, request, **kwargs):
            raise RuntimeError("provider is down")

        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", failing_gateway)
        monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", failing_gateway)
        wf = await _make_workflow(db_session, ws, "T11 wf fail", _agent_dag(plain_agent["id"]))
        execution = await _run_execution(db_session, wf)
        assert execution["status"] == WorkflowExecutionStatus.FAILED.value

        sub_calls = [c for c in hook_calls if (c["headers"] or {}).get("Host") == "hooks.example.com"]
        assert len(sub_calls) == 1
        payload = json.loads(sub_calls[0]["content"].decode())
        assert payload["event"] == "run.failed"
        assert payload["run_id"] == str(execution["id"])
        assert payload["status"] == "failed"
        assert payload["error"]


class TestTokenRotate:
    async def test_rotate_invalidates_old_token(self, client, auth_headers, ws, db_session):
        """Rotate issues a new token; the old one 404s, the new one fires."""
        wf = await _make_workflow(db_session, ws, "T11 rotate", _transform_dag())
        resp = await client.get(
            f"/api/v1/workspaces/{ws['id']}/workflows/{wf['id']}/webhook-token",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        old_token = resp.json()["token"]
        resp = await client.post(
            f"/api/v1/workspaces/{ws['id']}/workflows/{wf['id']}/webhook-token/rotate",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        new_token = resp.json()["token"]
        assert new_token and new_token != old_token

        resp = await client.post(f"/api/v1/webhooks/{old_token}", json={"input": "go"})
        assert resp.status_code == 404, resp.text

        resp = await client.post(f"/api/v1/webhooks/{new_token}", json={"input": "go"})
        assert resp.status_code == 202, resp.text
        assert resp.json()["execution_id"]

    async def test_run_token_rotate_invalidates_old_token(
        self, client, auth_headers, ws, plain_agent
    ):
        """Rotation applies to run tokens too: agent token edition."""
        resp = await client.post(
            f"/api/v1/workspaces/{ws['id']}/agents/{plain_agent['id']}/webhook-token",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        old_token = resp.json()["token"]
        resp = await client.post(
            f"/api/v1/workspaces/{ws['id']}/agents/{plain_agent['id']}/webhook-token/rotate",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["token"] != old_token
        resp = await client.post(f"/api/v1/webhooks/{old_token}", json={"input": "hi"})
        assert resp.status_code == 404, resp.text


class TestInboundDeliveryLogAndReplay:
    async def test_inbound_delivery_recorded_in_webhook_logs(
        self, client, auth_headers, ws, db_session
    ):
        """An inbound workflow delivery lands in webhook_logs with target and status."""
        wf = await _make_workflow(db_session, ws, "T11 log", _transform_dag())
        resp = await client.get(
            f"/api/v1/workspaces/{ws['id']}/workflows/{wf['id']}/webhook-token",
            headers=auth_headers,
        )
        token = resp.json()["token"]
        resp = await client.post(f"/api/v1/webhooks/{token}", json={"input": "go"})
        assert resp.status_code == 202, resp.text

        rows = db_session.query(webhook_debugger.WEBHOOK_LOGS, "workspace_id", str(ws["id"]))
        inbound = [r for r in rows if r.get("direction") == "inbound"]
        assert len(inbound) == 1
        entry = inbound[0]
        assert entry["webhook_id"] == str(wf["id"])
        assert entry["status_code"] == 202
        assert entry["created_at"]
        assert entry["dedupe_key"]

    async def test_replay_is_deduped(self, client, auth_headers, ws, db_session):
        """Same token plus payload hash inside the window runs the target once."""
        wf = await _make_workflow(db_session, ws, "T11 replay", _transform_dag())
        resp = await client.get(
            f"/api/v1/workspaces/{ws['id']}/workflows/{wf['id']}/webhook-token",
            headers=auth_headers,
        )
        token = resp.json()["token"]
        payload = {"input": "go"}
        first = await client.post(f"/api/v1/webhooks/{token}", json=payload)
        assert first.status_code == 202, first.text
        second = await client.post(f"/api/v1/webhooks/{token}", json=payload)
        assert second.status_code == 202, second.text
        assert second.json().get("deduped") is True
        assert second.json()["execution_id"] == first.json()["execution_id"]

        rows = db_session.query(
            workflow_service.WORKFLOW_EXECUTIONS, "workflow_id", str(wf["id"])
        )
        assert len(rows) == 1


class TestInboundRunTriggers:
    async def test_inbound_agent_webhook_starts_run(
        self, client, auth_headers, ws, plain_agent, gateway, db_session
    ):
        """An inbound webhook targeting an agent starts a run tagged webhook."""
        resp = await client.post(
            f"/api/v1/workspaces/{ws['id']}/agents/{plain_agent['id']}/webhook-token",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        token = resp.json()["token"]
        assert resp.json()["target_type"] == "agent"
        assert resp.json()["target_id"] == str(plain_agent["id"])

        resp = await client.post(f"/api/v1/webhooks/{token}", json={"input": "hello there"})
        assert resp.status_code == 202, resp.text
        run_id = resp.json()["run_id"]
        assert resp.json()["target_type"] == "agent"

        run = await _wait_for_run(client, auth_headers, ws["id"], plain_agent["id"], run_id)
        assert run["status"] == "completed", run
        assert run["trigger_source"] == "webhook"

        listed = await client.get(
            f"/api/v1/workspaces/{ws['id']}/agents/{plain_agent['id']}/runs"
            "?trigger_source=webhook",
            headers=auth_headers,
        )
        assert listed.status_code == 200, listed.text
        assert any(str(r.get("run_id")) == run_id for r in listed.json()["runs"])

    async def test_notify_run_finished_shape(self, db_session, ws):
        """The one fan-out function keeps the event names and payload shape."""
        calls = []

        async def fake_dispatch(db, workspace_id, event, payload):
            calls.append((workspace_id, event, payload))
            return []

        import app.services.outbound_webhooks as ow

        old = ow.dispatch_event
        ow.dispatch_event = fake_dispatch
        try:
            await outbound_webhooks.notify_run_finished(
                db_session, str(ws["id"]), "run.completed",
                {"run_id": "r1", "status": "completed", "output": "done",
                 "error": None, "agent_id": "a1"},
            )
            await outbound_webhooks.notify_run_finished(
                db_session, str(ws["id"]), "run.failed",
                {"run_id": "r2", "status": "failed", "output": None,
                 "error": "boom", "team_id": "t1"},
            )
        finally:
            ow.dispatch_event = old
        assert len(calls) == 2
        assert calls[0][1] == "run.completed"
        assert calls[0][2]["run_id"] == "r1"
        assert calls[0][2]["agent_id"] == "a1"
        assert calls[1][1] == "run.failed"
        assert calls[1][2]["error"] == "boom"
        assert calls[1][2]["team_id"] == "t1"
        with pytest.raises(ValueError):
            await outbound_webhooks.notify_run_finished(
                db_session, str(ws["id"]), "run.started", {"run_id": "r3"}
            )
