"""Tests for T19 (G23): orchestrator schedules, nesting still refused.

Covers: creating a schedule with target_type orchestrator succeeds
and fires an orchestrator run with trigger_source="schedule"; agent
and team schedules still fire as before; creating an orchestrator
with a member naming another orchestrator still fails validation
(service and API); the Orchestrators page schedules card and the
members-must-be-agents note are covered by the frontend test in
frontend/src/pages/Orchestrators.test.tsx.
"""

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient

from app.core.collections import RUN_SCHEDULES
from app.core.db import FirestoreDB
from app.core.enums import AgentStatus, LLMProvider
from app.schemas.agent import AgentCreate
from app.schemas.mcp import ChatCompletionResponse
from app.services import (
    agent_runtime,
    agent_service,
    orchestrator_service,
    run_schedule_service,
)
from app.services.orchestrator_service import OrchestratorValidationError
from tests.gateway_fake import record_ledger_row


def _raw_response(content="", tool_calls=None, prompt=10, completion=5, cost=0.0001):
    return {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "message": {"role": "assistant", "content": content, "tool_calls": tool_calls or []},
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        "cost_usd": cost,
    }


def _plain_response(content, prompt=10, completion=5, cost=0.0001):
    return ChatCompletionResponse(
        id="chatcmpl-fake",
        model="llama-3.3-70b-versatile",
        provider=LLMProvider.GROQ,
        choices=[{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        usage={"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        cost_usd=cost,
        created=datetime.now(timezone.utc),
    )


def _delegate(tool_name, task):
    return {
        "id": f"call-{tool_name}", "type": "function",
        "function": {"name": tool_name, "arguments": json.dumps({"task": task})},
    }


@pytest.fixture
async def setup(client: AsyncClient, auth_headers: dict, db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    ws = await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Orchestrator Schedules WS", description="t19 tests"),
        owner=test_user,
    )

    async def make_agent(name, prompt):
        agent = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(
                name=name,
                description=f"test agent {name}",
                system_prompt=prompt,
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
                temperature=0.2,
                max_tokens=256,
            ),
        )
        agent["status"] = AgentStatus.ACTIVE.value
        db_session.set(agent_service.AGENTS, agent["id"], agent)
        return agent

    supervisor = await make_agent("Coordinator", "You coordinate the team.")
    researcher = await make_agent("Researcher", "You research topics.")
    writer = await make_agent("Writer", "You write short briefs.")
    orchestrator = await orchestrator_service.create_orchestrator(
        db_session,
        ws["id"],
        "Fusion Flow",
        members=[
            {"agent_id": researcher["id"], "role": "researcher"},
            {"agent_id": writer["id"], "role": "writer"},
        ],
        strategy="sequential",
        created_by=test_user["id"],
    )
    return {"ws": ws, "supervisor": supervisor, "researcher": researcher, "writer": writer,
            "orchestrator": orchestrator, "user": test_user}


def _schedules_url(setup):
    return f"/api/v1/workspaces/{setup['ws']['id']}/schedules"


def _orchestrators_url(setup):
    return f"/api/v1/workspaces/{setup['ws']['id']}/orchestrators"


def _install_plain_answer(monkeypatch, content="Scheduled hello."):
    """Script both model paths: raw (tools bound) and plain (tool-free)."""
    from datetime import datetime as _dt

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


def _install_gateway(monkeypatch, raw_script, plain_script):
    raw_calls = {"n": 0}
    plain_calls = {"n": 0}

    async def fake_raw(db, request, **kwargs):
        raw_calls["n"] += 1
        assert raw_calls["n"] <= len(raw_script), f"unexpected raw call {raw_calls['n']}"
        resp = raw_script[raw_calls["n"] - 1]
        record_ledger_row(db, request, resp, kwargs)
        return resp

    async def fake_plain(db, request, **kwargs):
        plain_calls["n"] += 1
        assert plain_calls["n"] <= len(plain_script), f"unexpected plain call {plain_calls['n']}"
        resp = plain_script[plain_calls["n"] - 1]
        record_ledger_row(db, request, resp, kwargs)
        return resp

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)
    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)


async def _wait_for_run(db_session, run_id, timeout=10.0):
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


def _last_run_id(db_session, schedule_id):
    schedule = db_session.get(RUN_SCHEDULES, schedule_id)
    return schedule.get("last_run_id") if schedule else None


async def _create_team(client, auth_headers, setup):
    resp = await client.post(
        f"/api/v1/workspaces/{setup['ws']['id']}/teams",
        json={
            "name": "Brief Team",
            "supervisor_agent_id": setup["supervisor"]["id"],
            "members": [
                {"agent_id": setup["researcher"]["id"], "role": "researcher"},
                {"agent_id": setup["writer"]["id"], "role": "writer"},
            ],
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


class TestOrchestratorScheduleApi:
    async def test_create_orchestrator_schedule(self, client, auth_headers, setup):
        run_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        resp = await client.post(
            _schedules_url(setup),
            json={
                "target_type": "orchestrator", "target_id": setup["orchestrator"]["id"],
                "input": "Research then write.", "schedule_type": "once",
                "run_at": run_at,
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["target_type"] == "orchestrator"
        assert body["target_name"] == "Fusion Flow"
        assert body["enabled"] is True

    async def test_unknown_orchestrator_target_rejected(self, client, auth_headers, setup):
        run_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        resp = await client.post(
            _schedules_url(setup),
            json={
                "target_type": "orchestrator",
                "target_id": "00000000-0000-0000-0000-000000000000",
                "input": "x", "schedule_type": "once", "run_at": run_at,
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text

    async def test_list_filter_by_orchestrator_target(self, client, auth_headers, setup):
        run_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        await client.post(
            _schedules_url(setup),
            json={
                "target_type": "orchestrator", "target_id": setup["orchestrator"]["id"],
                "input": "x", "schedule_type": "once", "run_at": run_at,
            },
            headers=auth_headers,
        )
        await client.post(
            _schedules_url(setup),
            json={
                "target_type": "agent", "target_id": setup["researcher"]["id"],
                "input": "y", "schedule_type": "once", "run_at": run_at,
            },
            headers=auth_headers,
        )
        listed = await client.get(
            _schedules_url(setup),
            params={"target_type": "orchestrator", "target_id": setup["orchestrator"]["id"]},
            headers=auth_headers,
        )
        assert listed.status_code == 200, listed.text
        assert listed.json()["total"] == 1
        assert listed.json()["schedules"][0]["target_type"] == "orchestrator"


class TestOrchestratorScheduleFires:
    async def test_orchestrator_schedule_fires_with_schedule_trigger_source(
        self, client, auth_headers, setup, db_session, monkeypatch
    ):
        # Sequential, no supervisor: each member answers in turn, the
        # last member's output is the answer.
        _install_gateway(
            monkeypatch,
            raw_script=[],
            plain_script=[
                _plain_response("Fusion facts."),
                _plain_response("Draft done."),
            ],
        )
        now = datetime.now(timezone.utc)
        schedule = await run_schedule_service.create_schedule(
            db_session, setup["ws"]["id"], "orchestrator", setup["orchestrator"]["id"],
            "Research then write.", "once",
            run_at=(now + timedelta(minutes=1)).isoformat(),
            created_by=setup["user"]["id"],
        )
        assert await run_schedule_service.fire_due_schedules(db_session, now) == 0
        assert await run_schedule_service.fire_due_schedules(
            db_session, now + timedelta(minutes=1)
        ) == 1
        run = await _wait_for_run(db_session, _last_run_id(db_session, schedule["id"]))
        assert run is not None and run["status"] == "completed", run
        assert run["trigger_source"] == "schedule"
        assert run["orchestrator_id"] == setup["orchestrator"]["id"]
        assert run["output"] == "Draft done."
        after = await run_schedule_service.get_schedule_by_id(db_session, schedule["id"])
        assert after["enabled"] is False
        assert after["run_count"] == 1

    async def test_orchestrator_schedule_run_now_fires_manual_run(
        self, client, auth_headers, setup, db_session, monkeypatch
    ):
        _install_gateway(
            monkeypatch,
            raw_script=[],
            plain_script=[
                _plain_response("Fusion facts."),
                _plain_response("Draft done."),
            ],
        )
        run_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        created = await client.post(
            _schedules_url(setup),
            json={
                "target_type": "orchestrator", "target_id": setup["orchestrator"]["id"],
                "input": "Run now please.", "schedule_type": "once", "run_at": run_at,
            },
            headers=auth_headers,
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        resp = await client.post(f"{_schedules_url(setup)}/{sid}/run-now", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        run = await _wait_for_run(db_session, resp.json()["run_id"])
        assert run is not None and run["status"] == "completed", run
        assert run["trigger_source"] == "manual"
        assert run["orchestrator_id"] == setup["orchestrator"]["id"]

    async def test_agent_schedule_still_fires(
        self, client, auth_headers, setup, db_session, monkeypatch
    ):
        _install_plain_answer(monkeypatch)
        now = datetime.now(timezone.utc)
        schedule = await run_schedule_service.create_schedule(
            db_session, setup["ws"]["id"], "agent", setup["researcher"]["id"],
            "Tick once.", "once", run_at=(now + timedelta(minutes=1)).isoformat(),
            created_by=setup["user"]["id"],
        )
        assert await run_schedule_service.fire_due_schedules(
            db_session, now + timedelta(minutes=1)
        ) == 1
        run = await _wait_for_run(db_session, _last_run_id(db_session, schedule["id"]))
        assert run is not None and run["status"] == "completed"
        assert run["trigger_source"] == "schedule"

    async def test_team_schedule_still_fires(
        self, client, auth_headers, setup, db_session, monkeypatch
    ):
        team = await _create_team(client, auth_headers, setup)
        _install_gateway(
            monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_delegate("delegate_to_researcher", "Research fusion.")]),
                _raw_response(content="Brief done."),
            ],
            plain_script=[_plain_response("Fusion is hot.")],
        )
        now = datetime.now(timezone.utc)
        schedule = await run_schedule_service.create_schedule(
            db_session, setup["ws"]["id"], "team", team["id"],
            "Brief on fusion.", "once",
            run_at=(now + timedelta(minutes=1)).isoformat(),
            created_by=setup["user"]["id"],
        )
        assert await run_schedule_service.fire_due_schedules(
            db_session, now + timedelta(minutes=1)
        ) == 1
        run = await _wait_for_run(db_session, _last_run_id(db_session, schedule["id"]))
        assert run is not None and run["status"] == "completed", run
        assert run["trigger_source"] == "schedule"
        assert run["team_id"] == team["id"]
        assert run["output"] == "Brief done."


class TestNestedOrchestratorStillRefused:
    async def test_member_naming_orchestrator_fails_service(self, setup, db_session):
        with pytest.raises(OrchestratorValidationError, match="members must be agents"):
            await orchestrator_service.create_orchestrator(
                db_session,
                setup["ws"]["id"],
                "Nested Flow",
                members=[{"agent_id": setup["orchestrator"]["id"], "role": "researcher"}],
                strategy="sequential",
                created_by=setup["user"]["id"],
            )

    async def test_member_naming_orchestrator_fails_api(self, client, auth_headers, setup):
        resp = await client.post(
            _orchestrators_url(setup),
            json={
                "name": "Nested Flow",
                "strategy": "sequential",
                "members": [{"agent_id": setup["orchestrator"]["id"], "role": "researcher"}],
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "members must be agents" in resp.text

    async def test_member_naming_orchestrator_fails_on_update(self, setup, db_session):
        with pytest.raises(OrchestratorValidationError, match="members must be agents"):
            await orchestrator_service.update_orchestrator(
                db_session,
                setup["orchestrator"],
                {"members": [{"agent_id": setup["orchestrator"]["id"], "role": "researcher"}]},
            )
