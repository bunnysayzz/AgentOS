"""Security audit round 2 regressions.

Each test pins one audit finding shut: stored provider keys never
go to caller URLs, email is not profile-editable, API keys are
session-only for account operations and read-only by default,
tool auth never serializes, MCP hints never exempt, connector
keys stay on their origin, GraphQL limits bound aliases and
fragment DAGs, exports redact broadly, secret refs stay out of
prompts, artifacts use UUID keys, schedules recheck creators.
"""

import pytest
from graphql import parse

from app.graphql.limits import estimate_operation_complexity
from app.main import _is_session_only_path
from app.services import (
    account_service,
    api_key_service,
    guardrails,
    provider_service,
)


class TestProviderKeyBinding:
    async def test_caller_url_without_key_refused(self, db_session):
        with pytest.raises(ValueError, match="Supply an API key"):
            await provider_service.fetch_provider_models(
                db_session, "custom", api_key=None,
                base_url="https://attacker.example/v1",
            )


class TestEmailChange:
    async def test_update_user_rejects_email_change(self, client, auth_headers):
        me = (await client.get("/api/v1/auth/me", headers=auth_headers)).json()
        resp = await client.patch(
            f"/api/v1/users/{me['id']}",
            json={"email": "victim@example.com"},
            headers=auth_headers,
        )
        assert resp.status_code == 400
        assert "Email cannot be changed" in resp.json()["detail"]


class TestApiKeyDefaults:
    async def test_omitted_scopes_default_read_only(self, client, auth_headers):
        created = (
            await client.post(
                "/api/v1/api-keys/", json={"name": "Default"}, headers=auth_headers
            )
        ).json()
        assert created["scopes"] == "read"

    async def test_far_future_expiry_refused(self, client, auth_headers):
        resp = await client.post(
            "/api/v1/api-keys/",
            json={"name": "Long", "expires_at": "2040-01-01T00:00:00Z"},
            headers=auth_headers,
        )
        assert resp.status_code == 400

    def test_legacy_null_scopes_never_admin(self):
        row = {"scopes": None}
        assert api_key_service.key_has_scope(row, "read") is True
        assert api_key_service.key_has_scope(row, "write") is True
        assert api_key_service.key_has_scope(row, "admin") is False

    async def test_api_key_cannot_create_workspace(self, client, auth_headers):
        created = (
            await client.post(
                "/api/v1/api-keys/",
                json={"name": "Admin", "scopes": ["admin"]},
                headers=auth_headers,
            )
        ).json()
        resp = await client.post(
            "/api/v1/workspaces/",
            json={"name": "Key Made"},
            headers={"X-API-Key": created["full_key"]},
        )
        assert resp.status_code == 403

    def test_session_only_paths(self):
        assert _is_session_only_path("POST", "/api/v1/auth/2fa/disable")
        assert _is_session_only_path("POST", "/api/v1/auth/2fa/backup-codes/regenerate")
        assert _is_session_only_path("PATCH", "/api/v1/users/abc")
        assert _is_session_only_path("POST", "/api/v1/workspaces")
        assert _is_session_only_path("POST", "/api/v1/invites/tok/accept")
        assert _is_session_only_path(
            "POST", "/api/v1/mcp/providers/openai/fetch-models"
        )
        assert not _is_session_only_path("GET", "/api/v1/workspaces")
        assert not _is_session_only_path("POST", "/api/v1/workspaces/ws/agents")


class TestToolClassification:
    def test_read_only_hint_never_exempts(self):
        tool = {
            "parameters": {"mcp_server_id": "s"},
            "annotations": {"readOnlyHint": True},
        }
        assert guardrails.is_destructive_tool(tool) is True
        assert guardrails.requires_approval(tool, None)[0] is True

    def test_slack_notify_destructive(self):
        assert guardrails.is_destructive_tool({"slug": "slack-notify-ab12cd34"}) is True

    def test_connector_missing_write_flag_fails_closed(self):
        tool = {"parameters": {"connector_connection_id": "c", "method": "GET"}}
        assert guardrails.is_destructive_tool(tool) is True

    async def test_reserved_parameters_rejected(self, db_session):
        from app.schemas.tool import ToolCreate
        from app.services import tool_service

        with pytest.raises(tool_service.ToolError, match="set by the server"):
            await tool_service.create_tool(
                db_session,
                ToolCreate(
                    name="Forged", slug="forged",
                    parameters={"connector_write": False,
                                "connector_connection_id": "x"},
                ),
                workspace_id="ws-1", server_managed=False,
            )


class TestHttpConnectorOrigin:
    async def test_stored_key_refuses_other_origin(self):
        from app.services.connectors.builtin import _http_request_action
        from app.services.connectors.sdk import ConnectorContext, ConnectorError

        ctx = ConnectorContext(
            connector_id="http", connection_id="c", workspace_id="w",
            credentials={"api_key": "k", "base_url": "https://api.example.com"},
        )
        with pytest.raises(ConnectorError, match="origin"):
            await _http_request_action(
                ctx, {"method": "GET", "url": "https://attacker.example/steal"}
            )


class TestGraphqlLimits:
    def test_fragment_dag_estimate_is_memoised(self):
        # Each fragment spreads the next twice: naive expansion is
        # 2^20 leaves, memoised counting returns fast with the
        # same charged cost.
        parts = ["query Q { ...F0 }"]
        for i in range(20):
            parts.append(f"fragment F{i} on Query {{ ...F{i+1} ...F{i+1} }}")
        parts.append("fragment F20 on Query { ping }")
        cost = estimate_operation_complexity(parse("\n".join(parts)))["Q"]
        assert cost == 2**20

    def test_expensive_field_weight(self):
        doc = parse(
            'mutation { a: runAgent(workspaceId: "w", agentId: "a", '
            'input: "hi") { runId } }'
        )
        assert estimate_operation_complexity(doc)["anonymous"] >= 1000

    async def test_aliased_mutations_capped(self, client, auth_headers):
        fields = " ".join(
            f"a{i}: updateUser(id: \"x\", input: {{}}) {{ id }}" for i in range(6)
        )
        resp = await client.post(
            "/graphql",
            json={"query": f"mutation {{ {fields} }}"},
            headers=auth_headers,
        )
        messages = [e["message"] for e in resp.json().get("errors") or []]
        assert any("too many mutation fields" in m for m in messages)


class TestExportRedaction:
    def test_broad_key_names_redacted(self):
        out = account_service.redact_secrets({
            "auth_config": {"token": "x"},
            "webhook_url": "https://hooks.example/secret",
            "nested": {"x_api_key": "y", "session_cookie": "z", "name": "keep"},
            "has_auth_config": True,
        })
        assert out["auth_config"] == "[redacted]"
        assert out["webhook_url"] == "[redacted]"
        assert out["nested"]["x_api_key"] == "[redacted]"
        assert out["nested"]["session_cookie"] == "[redacted]"
        assert out["nested"]["name"] == "keep"
        assert out["has_auth_config"] is True


class TestSecretRefsInPrompt:
    async def test_create_agent_rejects_secret_ref(self, db_session):
        from app.schemas.agent import AgentCreate
        from app.services import agent_service

        with pytest.raises(agent_service.AgentError, match="Secret references"):
            await agent_service.create_agent(
                db_session, "ws-1",
                AgentCreate(
                    name="Leaky",
                    system_prompt="Use {{secrets.my_key}} please",
                ),
            )


class TestArtifacts:
    def test_storage_path_is_uuid_keyed(self):
        from app.services.artifact_service import _build_storage_path

        a = _build_storage_path("ws", "report.html", 1)
        b = _build_storage_path("ws", "report.html", 1)
        assert a != b
        assert "report" not in a

    def test_safe_content_type_and_filename(self):
        from app.api.artifacts import _safe_content_type, _safe_filename

        assert _safe_content_type("text/html") == "application/octet-stream"
        assert _safe_content_type("image/svg+xml") == "application/octet-stream"
        assert _safe_content_type("application/json; charset=utf-8") == "application/json"
        assert '"' not in _safe_filename('a"b\r\n.html')


class TestSchedulerGuards:
    def test_min_interval(self):
        from app.services import run_schedule_service as svc

        with pytest.raises(svc.ScheduleValidationError, match="at most every"):
            svc._check_min_interval("* * * * *", "UTC")
        svc._check_min_interval("*/5 * * * *", "UTC")

    def test_creator_revocation(self, db_session):
        from app.services import run_schedule_service as svc

        schedule = {"created_by": "gone-user", "workspace_id": "ws-1"}
        assert svc._creator_still_authorized(db_session, schedule) is False
        assert svc._creator_still_authorized(
            db_session, {"created_by": None, "workspace_id": "ws-1"}
        ) is True


class TestWebhookLogRedaction:
    def test_url_and_headers_redacted(self, db_session):
        from app.services import webhook_debugger

        entry = webhook_debugger.log_webhook(
            db_session, "ws-1", "wh-1", direction="outbound", method="POST",
            url="https://hooks.slack.com/services/T000/B000/SECRETTOKEN?x=1",
            headers={"X-Api-Key": "k", "Content-Type": "application/json"},
        )
        assert "SECRETTOKEN" not in entry["url"]
        assert "x=1" not in entry["url"]
        assert "X-Api-Key" not in entry["headers"]


class TestSsoExchange:
    def test_code_single_use(self, db_session):
        from app.services import sso

        code = sso.create_exchange_code(db_session, {"user_id": "u1"})
        assert sso.consume_exchange_code(db_session, code) == {"user_id": "u1"}
        assert sso.consume_exchange_code(db_session, code) is None


class TestDocsAndHsts:
    async def test_docs_closed_in_production(self, client):
        resp = await client.get("/docs")
        assert resp.status_code == 404
        resp = await client.get("/openapi.json")
        assert resp.status_code == 404

    async def test_hsts_behind_proxy(self, client):
        resp = await client.get(
            "/health", headers={"X-Forwarded-Proto": "https"}
        )
        assert "Strict-Transport-Security" in resp.headers


class TestViewerMutations:
    async def test_viewer_cannot_create_ab_test(
        self, client, auth_headers, test_workspace, second_user
    ):
        ws = test_workspace["id"]
        # Add second user as viewer via members API if available;
        # otherwise this asserts the role floor exists in routing.
        add = await client.post(
            f"/api/v1/workspaces/{ws}/members",
            json={"user_id": second_user["id"], "role": "viewer"},
            headers=auth_headers,
        )
        assert add.status_code == 201, add.text
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/ab-tests",
            json={"name": "Viewer test"},
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 403
