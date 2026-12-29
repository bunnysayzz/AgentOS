"""Tests for the new capabilities round:

1. Autonomous tool use - agents run a function-calling loop and execute tools.
2. Webhook triggers - token generation + unauthenticated inbound firing.
3. Cron scheduler - field parsing, matching, and the per-minute tick.
4. API-key verification (used by the MCP auth middleware).
5. MCP protocol server tools.
"""

from datetime import datetime

import pytest

from app.core import scheduler as sched
from app.core.db import FirestoreDB
from app.core.enums import (
    AgentStatus,
    ExecutionStatus,
    ToolAuthType,
    ToolType,
    WorkflowExecutionStatus,
    WorkflowStatus,
)
from app.schemas.agent import AgentCreate
from app.schemas.tool import ToolCreate
from app.schemas.workflow import WorkflowCreate
from app.services import agent_service, tool_service, workflow_service

# ─── Cron matcher ────────────────────────────────────


class TestCronMatcher:
    def test_star_matches_any_minute(self):
        assert sched.cron_matches("* * * * *", datetime(2026, 8, 5, 10, 30))

    def test_specific_minute_hour(self):
        assert sched.cron_matches("30 10 * * *", datetime(2026, 8, 5, 10, 30))
        assert not sched.cron_matches("30 10 * * *", datetime(2026, 8, 5, 10, 31))
        assert not sched.cron_matches("30 10 * * *", datetime(2026, 8, 5, 11, 30))

    def test_step_and_range(self):
        assert sched.cron_matches("*/15 * * * *", datetime(2026, 8, 5, 10, 30))
        assert not sched.cron_matches("*/15 * * * *", datetime(2026, 8, 5, 10, 31))
        assert sched.cron_matches("0 9-17 * * *", datetime(2026, 8, 5, 12, 0))
        assert not sched.cron_matches("0 9-17 * * *", datetime(2026, 8, 5, 8, 0))

    def test_list_field(self):
        assert sched.cron_matches("0,30 * * * *", datetime(2026, 8, 5, 10, 30))
        assert not sched.cron_matches("0,30 * * * *", datetime(2026, 8, 5, 10, 15))

    def test_bad_expressions(self):
        assert not sched.cron_matches("")
        assert not sched.cron_matches("not a cron")
        assert not sched.cron_matches("* * * *")  # 4 fields


class TestSchedulerTick:
    async def test_tick_fires_scheduled_workflow_once_per_minute(
        self, db_session: FirestoreDB, test_user: dict, monkeypatch
    ):
        from app.schemas.workspace import WorkspaceCreate
        from app.services import workspace_service

        ws = await workspace_service.create_workspace(
            db_session, WorkspaceCreate(name="Sched WS"), owner=test_user
        )
        wf = await workflow_service.create_workflow(
            db_session,
            ws["id"],
            WorkflowCreate(
                name="Daily",
                trigger_type="schedule",
                schedule_cron="* * * * *",
                dag_definition={"nodes": [{"id": "a1", "type": "agent", "name": "Nope"}], "edges": []},
            ),
        )
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)

        # Don't actually schedule background runs in the test.
        monkeypatch.setattr(sched, "_schedule", lambda db, fn, **kw: None)

        assert await sched.scheduler_tick(db_session) == 1
        assert await sched.scheduler_tick(db_session) == 0  # same minute → no dup

        execs, total = await workflow_service.list_executions(db_session, wf["id"])
        assert total == 1
        assert execs[0]["triggered_by"] == "scheduler"
        assert execs[0]["trigger_source"] == "schedule"
        assert execs[0]["status"] == "running"

    async def test_tick_skips_non_schedule_and_inactive(
        self, db_session: FirestoreDB, test_user: dict, monkeypatch
    ):
        from app.schemas.workspace import WorkspaceCreate
        from app.services import workspace_service

        ws = await workspace_service.create_workspace(
            db_session, WorkspaceCreate(name="Sched WS 2"), owner=test_user
        )
        monkeypatch.setattr(sched, "_schedule", lambda db, fn, **kw: None)

        # Draft (not active) scheduled workflow → skipped.
        wf = await workflow_service.create_workflow(
            db_session,
            ws["id"],
            WorkflowCreate(
                name="Draft", trigger_type="schedule", schedule_cron="* * * * *",
                dag_definition={"nodes": [{"id": "a1", "type": "agent", "name": "Nope"}], "edges": []},
            ),
        )
        assert await sched.scheduler_tick(db_session) == 0
        execs, total = await workflow_service.list_executions(db_session, wf["id"])
        assert total == 0


# ─── Webhook triggers ────────────────────────────────


class TestWebhookTrigger:
    async def test_webhook_full_flow(
        self, client, auth_headers: dict, test_workspace: dict
    ):
        # Create a webhook-triggered workflow.
        r = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/",
            json={
                "name": "Webhook WF",
                "trigger_type": "webhook",
                "dag_definition": {
                    "nodes": [{"id": "a1", "type": "agent", "name": "Nope"}],
                    "edges": [],
                },
            },
            headers=auth_headers,
        )
        assert r.status_code == 201
        wf = r.json()

        # Activate it (execution requires 'active').
        r2 = await client.patch(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}",
            json={"status": "active"},
            headers=auth_headers,
        )
        assert r2.status_code == 200

        # Get (lazily generates) the webhook token.
        r3 = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/webhook-token",
            headers=auth_headers,
        )
        assert r3.status_code == 200
        body = r3.json()
        token = body["token"]
        assert body["webhook_path"] == f"/api/v1/webhooks/{token}"

        # Fire it - no auth required (the token IS the secret).
        r4 = await client.post(f"/api/v1/webhooks/{token}", json={"payload": {"msg": "hi"}})
        assert r4.status_code == 202
        assert r4.json()["workflow_id"] == wf["id"]

        # Unknown token → 404.
        r5 = await client.post("/api/v1/webhooks/not-a-real-token", json={})
        assert r5.status_code == 404

        # An execution was created and triggered by 'webhook'.
        r6 = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/executions",
            headers=auth_headers,
        )
        assert len(r6.json()) == 1
        assert r6.json()[0]["triggered_by"] == "webhook"

    async def test_webhook_token_is_stable(
        self, client, auth_headers: dict, test_workspace: dict
    ):
        r = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/",
            json={
                "name": "Webhook WF 2",
                "trigger_type": "webhook",
                "dag_definition": {
                    "nodes": [{"id": "a1", "type": "agent", "name": "Nope"}],
                    "edges": [],
                },
            },
            headers=auth_headers,
        )
        wf = r.json()
        r1 = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/webhook-token",
            headers=auth_headers,
        )
        r2 = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/webhook-token",
            headers=auth_headers,
        )
        assert r1.json()["token"] == r2.json()["token"]


# ─── Autonomous tool use ─────────────────────────────


class TestAutonomousToolUse:
    async def test_agent_runs_tool_loop(
        self, db_session: FirestoreDB, test_user: dict, monkeypatch
    ):
        from app.schemas.workspace import WorkspaceCreate
        from app.services import execution_engine as ee
        from app.services import workspace_service

        ws = await workspace_service.create_workspace(
            db_session, WorkspaceCreate(name="Tool WS"), owner=test_user
        )
        tool = await tool_service.create_tool(
            db_session,
            ToolCreate(
                name="Echo", slug="echo", description="echoes",
                tool_type=ToolType.CUSTOM,
                source="https://example.test/api",
                parameters={"method": "GET", "url_template": "/echo/{msg}"},
                auth_type=ToolAuthType.NONE,
            ),
            workspace_id=ws["id"],
        )
        agent = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(
                name="Tool Agent",
                system_prompt="Use tools when needed.",
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
                tool_ids=[tool["id"]],
            ),
        )
        agent["status"] = AgentStatus.ACTIVE.value
        db_session.set(agent_service.AGENTS, agent["id"], agent)

        # Fake gateway: 1st call requests a tool call, 2nd answers.
        calls = {"n": 0}

        async def fake_raw(db, request, workspace_id=None, agent_id=None,
                           execution_id=None, preferred_provider=None, tools=None, user_id=None, run=None):
            calls["n"] += 1
            if calls["n"] == 1:
                return {
                    "provider": "groq", "model": "llama-3.3-70b-versatile",
                    "message": {
                        "content": None,
                        "tool_calls": [{
                            "id": "call_1", "type": "function",
                            "function": {"name": "echo", "arguments": "{\"msg\": \"hello\"}"},
                        }],
                    },
                    "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
                    "cost_usd": 0.0001,
                }
            return {
                "provider": "groq", "model": "llama-3.3-70b-versatile",
                "message": {"content": "Done: hello", "role": "assistant"},
                "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
                "cost_usd": 0.0002,
            }

        monkeypatch.setattr(ee.mcp_service, "route_chat_completion_raw", fake_raw)

        # Fake tool HTTP transport.
        class FakeResp:
            status_code = 200

            def json(self):
                return {"echo": "hello"}

        class FakeClient:
            def __init__(self, timeout=60, **kwargs):
                self.timeout = timeout

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def request(self, *a, **kw):
                return FakeResp()

        monkeypatch.setattr("httpx.AsyncClient", FakeClient)
        # example.test is a fake host for the stubbed HTTP client:
        # let it past the SSRF guard (covered by test_guardrails.py).
        monkeypatch.setattr(
            "app.services.execution_engine.check_url_allowed", lambda url: url
        )

        from app.schemas.agent import AgentExecutionCreate

        execution = await agent_service.create_execution(
            db_session, agent["id"], AgentExecutionCreate(input_data={"input": "please echo hello"})
        )
        execution = await agent_service.start_execution(db_session, execution)
        await ee.run_agent_execution(db_session, execution["id"])

        done = await agent_service.get_execution_by_id(db_session, execution["id"])
        assert done["status"] == ExecutionStatus.COMPLETED.value
        assert done["output_data"]["response"] == "Done: hello"
        steps = done["output_data"]["tool_steps"]
        assert len(steps) == 1
        assert steps[0]["tool"] == "echo"
        assert steps[0]["ok"] is True
        assert calls["n"] == 2  # LLM called twice (tool round-trip)

    def test_tool_to_openai_schema_derives_placeholders(self):
        from app.services.execution_engine import _tool_to_openai_schema

        schema = _tool_to_openai_schema({
            "id": "t1", "slug": "echo", "name": "Echo", "description": "d",
            "parameters": {"method": "GET", "url_template": "/echo/{msg}"},
        })
        assert schema["function"]["name"] == "echo"
        assert schema["function"]["parameters"]["type"] == "object"
        assert schema["function"]["description"] == "d"
        # The real argument (msg) is exposed - NOT implementation fields.
        assert "msg" in schema["function"]["parameters"]["properties"]
        assert "url_template" not in schema["function"]["parameters"]["properties"]
        assert "method" not in schema["function"]["parameters"]["properties"]

    def test_tool_to_openai_schema_uses_defined_schema(self):
        from app.services.execution_engine import _tool_to_openai_schema

        schema = _tool_to_openai_schema({
            "id": "t1", "slug": "fetch", "name": "Fetch", "description": "d",
            "schema_definition": {
                "parameters": {
                    "type": "object",
                    "properties": {"url": {"type": "string"}},
                    "required": ["url"],
                }
            },
        })
        assert schema["function"]["parameters"]["required"] == ["url"]


# ─── API-key verification ────────────────────────────


class TestApiKeyVerification:
    async def test_verify_valid_uses_active_non_expired(
        self, db_session: FirestoreDB, test_user: dict
    ):
        from app.schemas.user import ApiKeyCreate
        from app.services import api_key_service

        record, full_key = await api_key_service.create_api_key(
            db_session, test_user["id"], ApiKeyCreate(name="mcp-key")
        )
        assert full_key.startswith("agos_")
        assert api_key_service.verify_api_key(db_session, full_key) is not None
        assert api_key_service.verify_api_key(db_session, "agos_0_bad") is None
        assert api_key_service.verify_api_key(db_session, "") is None

        # Revoked keys must fail.
        await api_key_service.revoke_api_key(db_session, record["id"], test_user["id"])
        assert api_key_service.verify_api_key(db_session, full_key) is None


# ─── MCP protocol server tools ───────────────────────


class TestMcpTools:
    async def test_list_workspaces_and_tools(
        self, db_session: FirestoreDB, test_user: dict, monkeypatch
    ):
        from app.schemas.workspace import WorkspaceCreate
        from app.services import mcp_server, workspace_service

        ws = await workspace_service.create_workspace(
            db_session, WorkspaceCreate(name="MCP WS"), owner=test_user
        )
        monkeypatch.setattr(mcp_server, "make_db", lambda: db_session)
        # Outbound MCP calls are scoped to the caller's identity (the
        # middleware sets this from the agos_ key); without it the
        # membership check denies access.
        token = mcp_server.current_mcp_user_id.set(test_user["id"])

        workspaces = await mcp_server.list_workspaces()
        assert any(w["id"] == ws["id"] and w["name"] == "MCP WS" for w in workspaces)

        tools = await mcp_server.list_tools(ws["id"])
        assert isinstance(tools, list)
        mcp_server.current_mcp_user_id.reset(token)

    async def test_run_agent_tool(
        self, db_session: FirestoreDB, test_user: dict, monkeypatch
    ):
        from app.schemas.workspace import WorkspaceCreate
        from app.services import mcp_server, workspace_service

        ws = await workspace_service.create_workspace(
            db_session, WorkspaceCreate(name="MCP WS 2"), owner=test_user
        )
        agent = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(name="MCP Agent", model_provider="groq", model_name="llama-3.3-70b-versatile"),
        )
        agent["status"] = AgentStatus.ACTIVE.value
        db_session.set(agent_service.AGENTS, agent["id"], agent)

        monkeypatch.setattr(mcp_server, "make_db", lambda: db_session)
        token = mcp_server.current_mcp_user_id.set(test_user["id"])

        async def fake_raw(db, request, workspace_id=None, agent_id=None,
                           execution_id=None, preferred_provider=None, tools=None, user_id=None, run=None):
            return {
                "provider": "groq", "model": "llama-3.3-70b-versatile",
                "message": {"content": "MCP answer", "role": "assistant"},
                "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
                "cost_usd": 0.0,
            }

        from app.services import execution_engine as ee
        monkeypatch.setattr(ee.mcp_service, "route_chat_completion_raw", fake_raw)
        # No tools on this agent → engine uses route_chat_completion; patch it too.
        from app.services.mcp_service import route_chat_completion  # noqa: F401

        async def fake_completion(db, request, workspace_id=None, agent_id=None,
                                  execution_id=None, use_fallback=True, preferred_provider=None, user_id=None, run=None):
            from app.core.enums import LLMProvider
            from app.schemas.mcp import ChatCompletionResponse
            return ChatCompletionResponse(
                id="chatcmpl-mcp", model=request.model, provider=preferred_provider or LLMProvider.GROQ,
                choices=[{"index": 0, "message": {"role": "assistant", "content": "MCP answer"}, "finish_reason": "stop"}],
                usage={"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
                cost_usd=0.0, created=datetime.now(),
            )

        monkeypatch.setattr(ee.mcp_service, "route_chat_completion", fake_completion)

        result = await mcp_server.run_agent(ws["id"], "MCP Agent", "hello")
        mcp_server.current_mcp_user_id.reset(token)
        assert result["ok"] is True
        assert result["response"] == "MCP answer"
        assert result["status"] == "completed"


# ─── Form trigger (C5) ──────────────────────────────────


FORM_FIELDS = [
    {"name": "email", "type": "email", "required": True},
    {"name": "topic", "type": "text", "required": False},
    {"name": "count", "type": "number", "required": False},
]


async def _make_form_workflow(client, test_workspace, auth_headers, activate=True):
    r = await client.post(
        f"/api/v1/workspaces/{test_workspace['id']}/workflows/",
        json={
            "name": "Form WF",
            "trigger_type": "form",
            "trigger_config": {"fields": FORM_FIELDS},
            "dag_definition": {
                "nodes": [{"id": "a1", "type": "agent", "name": "Nope"}],
                "edges": [],
            },
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    wf = r.json()
    if activate:
        r2 = await client.patch(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}",
            json={"status": "active"},
            headers=auth_headers,
        )
        assert r2.status_code == 200, r2.text
    return wf


class TestFormTrigger:
    async def test_form_full_flow(self, client, auth_headers, test_workspace):
        from app.core.rate_limit import reset_rate_limits

        reset_rate_limits()
        wf = await _make_form_workflow(client, test_workspace, auth_headers)

        # Public form page: fields only, never the DAG or the token.
        r = await client.get(f"/api/v1/workflows/{wf['id']}/form")
        assert r.status_code == 200
        body = r.json()
        assert body["workflow_name"] == "Form WF"
        assert [f["name"] for f in body["fields"]] == ["email", "topic", "count"]
        assert "dag_definition" not in body
        assert "trigger_config" not in body
        assert "webhook_token" not in body

        # Missing a required field -> 400.
        r = await client.post(
            f"/api/v1/workflows/{wf['id']}/form/submit",
            json={"values": {"topic": "hi"}},
        )
        assert r.status_code == 400
        # Bad email -> 400.
        r = await client.post(
            f"/api/v1/workflows/{wf['id']}/form/submit",
            json={"values": {"email": "not-an-email"}},
        )
        assert r.status_code == 400

        # Good submit -> 202, execution with trigger.<field> input.
        r = await client.post(
            f"/api/v1/workflows/{wf['id']}/form/submit",
            json={"values": {"email": "a@b.com", "topic": "hi", "count": 3}},
        )
        assert r.status_code == 202, r.text
        exec_id = r.json()["execution_id"]
        r = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/executions",
            headers=auth_headers,
        )
        execs = r.json()
        assert len(execs) == 1
        assert execs[0]["id"] == exec_id
        assert execs[0]["trigger_source"] == "form"
        assert execs[0]["triggered_by"] == "form"
        assert execs[0]["input_data"] == {"trigger": {"email": "a@b.com", "topic": "hi", "count": 3}}

    async def test_form_submit_rate_limited(self, client, auth_headers, test_workspace):
        from app.core.rate_limit import reset_rate_limits

        reset_rate_limits()
        wf = await _make_form_workflow(client, test_workspace, auth_headers)
        for _ in range(10):
            r = await client.post(
                f"/api/v1/workflows/{wf['id']}/form/submit",
                json={"values": {"email": "a@b.com"}},
            )
            assert r.status_code == 202, r.text
        r = await client.post(
            f"/api/v1/workflows/{wf['id']}/form/submit",
            json={"values": {"email": "a@b.com"}},
        )
        assert r.status_code == 429

    async def test_form_draft_submit_404(self, client, auth_headers, test_workspace):
        wf = await _make_form_workflow(client, test_workspace, auth_headers, activate=False)
        # The form page renders for a draft (owner preview)...
        r = await client.get(f"/api/v1/workflows/{wf['id']}/form")
        assert r.status_code == 200
        # ...but submissions need a published workflow.
        r = await client.post(
            f"/api/v1/workflows/{wf['id']}/form/submit",
            json={"values": {"email": "a@b.com"}},
        )
        assert r.status_code == 404

    async def test_form_get_404_for_non_form_workflow(self, client, auth_headers, test_workspace):
        r = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/",
            json={
                "name": "Manual WF",
                "trigger_type": "manual",
                "dag_definition": {
                    "nodes": [{"id": "a1", "type": "agent", "name": "Nope"}],
                    "edges": [],
                },
            },
            headers=auth_headers,
        )
        assert r.status_code == 201, r.text
        r = await client.get(f"/api/v1/workflows/{r.json()['id']}/form")
        assert r.status_code == 404

    async def test_form_field_validation_on_create(self, client, auth_headers, test_workspace):
        r = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/",
            json={
                "name": "Bad Form",
                "trigger_type": "form",
                "trigger_config": {"fields": [{"name": "x", "type": "bogus"}]},
                "dag_definition": {
                    "nodes": [{"id": "a1", "type": "agent", "name": "Nope"}],
                    "edges": [],
                },
            },
            headers=auth_headers,
        )
        assert r.status_code == 400


# ─── Webhook test vs production (C5) ────────────────────


async def _make_webhook_workflow(client, test_workspace, auth_headers, activate=True):
    r = await client.post(
        f"/api/v1/workspaces/{test_workspace['id']}/workflows/",
        json={
            "name": "Webhook WF",
            "trigger_type": "webhook",
            "dag_definition": {
                "nodes": [{"id": "a1", "type": "agent", "name": "Nope"}],
                "edges": [],
            },
        },
        headers=auth_headers,
    )
    assert r.status_code == 201, r.text
    wf = r.json()
    if activate:
        r2 = await client.patch(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}",
            json={"status": "active"},
            headers=auth_headers,
        )
        assert r2.status_code == 200, r2.text
    r3 = await client.get(
        f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/webhook-token",
        headers=auth_headers,
    )
    assert r3.status_code == 200, r3.text
    return wf, r3.json()["token"]


class TestWebhookTestPath:
    async def test_webhook_test_path_on_draft(self, client, auth_headers, test_workspace):
        wf, token = await _make_webhook_workflow(
            client, test_workspace, auth_headers, activate=False
        )
        r = await client.post(f"/api/v1/webhooks/{token}?test=1", json={"x": 1})
        assert r.status_code == 202, r.text
        assert r.json()["is_test"] is True
        r = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}/executions",
            headers=auth_headers,
        )
        execs = r.json()
        assert len(execs) == 1
        assert execs[0]["is_test"] is True
        assert execs[0]["trigger_source"] == "webhook"

    async def test_webhook_production_path_draft_404(self, client, auth_headers, test_workspace):
        _, token = await _make_webhook_workflow(
            client, test_workspace, auth_headers, activate=False
        )
        r = await client.post(f"/api/v1/webhooks/{token}", json={})
        assert r.status_code == 404

    async def test_webhook_test_path_on_active(self, client, auth_headers, test_workspace):
        wf, token = await _make_webhook_workflow(
            client, test_workspace, auth_headers, activate=True
        )
        r = await client.post(f"/api/v1/webhooks/{token}?test=1", json={})
        assert r.status_code == 202, r.text
        assert r.json()["is_test"] is True


# ─── Deliveries stubbed in test runs (C5, plan 7.3) ─────


class TestDeliverStubbedInTestRun:
    async def _deliver_workflow(self, db_session, test_user, channel, target, extra=None):
        from app.schemas.workspace import WorkspaceCreate
        from app.services import workspace_service

        ws = await workspace_service.create_workspace(
            db_session, WorkspaceCreate(name="Deliver WS"), owner=test_user
        )
        config = {"channel": channel, "target": target, "message": "hello"}
        if extra:
            config.update(extra)
        wf = await workflow_service.create_workflow(
            db_session,
            ws["id"],
            WorkflowCreate(
                name="Deliver Flow",
                dag_definition={
                    "nodes": [{"id": "d1", "type": "deliver", "name": "Deliver", "config": config}],
                    "edges": [],
                },
            ),
        )
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)
        return wf

    async def test_deliver_slack_skipped_in_test_run(
        self, db_session: FirestoreDB, test_user: dict, monkeypatch
    ):
        from app.services import execution_engine as ee
        from app.services import execution_graph_service

        wf = await self._deliver_workflow(
            db_session, test_user, "slack", "https://hooks.slack.com/services/T/B/X"
        )
        # If the engine tried to deliver for real, this blows up.
        monkeypatch.setattr(
            "httpx.AsyncClient",
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError("deliver must not call HTTP in a test run")),
        )
        execution = await workflow_service.create_execution(
            db_session, wf, is_test=True, trigger_source="webhook"
        )
        execution = await workflow_service.start_execution(db_session, execution)
        await ee.run_workflow_execution(db_session, execution["id"])
        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        nodes = await execution_graph_service.list_execution_nodes(db_session, execution["id"])
        assert len(nodes) == 1
        assert nodes[0]["output_data"]["delivered"] is False
        assert nodes[0]["output_data"]["skipped_in_test"] is True

    async def test_deliver_slack_uses_test_target_in_test_run(
        self, db_session: FirestoreDB, test_user: dict, monkeypatch
    ):
        from app.services import execution_engine as ee
        from app.services import execution_graph_service

        wf = await self._deliver_workflow(
            db_session, test_user, "slack", "https://hooks.slack.com/services/T/B/REAL",
            extra={"test_target": "https://hooks.slack.com/services/T/B/TEST"},
        )

        seen_urls: list[str] = []

        class FakeResp:
            status_code = 200

            def json(self):
                return {"ok": True}

        class FakeClient:
            def __init__(self, timeout=60, **kwargs):
                self.timeout = timeout

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def request(self, *a, **kw):
                url = kw.get("url") or (a[1] if len(a) > 1 else "")
                seen_urls.append(str(url))
                return FakeResp()

            async def post(self, url, *a, **kw):
                seen_urls.append(str(url))
                return FakeResp()

        monkeypatch.setattr("httpx.AsyncClient", FakeClient)
        execution = await workflow_service.create_execution(
            db_session, wf, is_test=True, trigger_source="webhook"
        )
        execution = await workflow_service.start_execution(db_session, execution)
        await ee.run_workflow_execution(db_session, execution["id"])
        done = await workflow_service.get_execution(db_session, execution["id"])
        assert done["status"] == WorkflowExecutionStatus.COMPLETED.value
        nodes = await execution_graph_service.list_execution_nodes(db_session, execution["id"])
        assert len(nodes) == 1
        assert nodes[0]["output_data"]["delivered"] is True
        assert nodes[0]["output_data"]["delivered_via_test_target"] is True
        assert nodes[0]["output_data"]["target"].endswith("/TEST")
        assert all("/REAL" not in u for u in seen_urls)
