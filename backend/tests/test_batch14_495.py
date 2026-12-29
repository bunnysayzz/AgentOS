"""Batch 14 (#495): duplicate tool, not-configured label, pinned egress.

Duplicate lands disabled and workspace-scoped with secret values
stripped. The list labels tools that cannot run yet. Every client
built after an SSRF pin disables env proxies, because a proxy would
re-resolve the hostname and undo the pin.
"""

import httpx
import pytest


async def _create_tool(client, headers, ws, **over):
    payload = {"name": "Fetcher", "slug": "fetcher", "tool_type": "http",
               "source": "https://example.com/api"}
    payload.update(over)
    resp = await client.post(
        f"/api/v1/workspaces/{ws}/tools", json=payload, headers=headers
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


class TestDuplicateTool:
    async def test_duplicate_strips_secrets_lands_disabled(
        self, client, auth_headers, test_workspace
    ):
        ws = test_workspace["id"]
        tool = await _create_tool(
            client, auth_headers, ws,
            auth_type="api_key",
            auth_config={"api_key": "sk-live-secret", "header": "X-Api-Key",
                         "scheme": "Token"},
            parameters={"method": "POST", "webhook_url": "https://hooks.example.com/abc",
                        "channel": "#ops", "headers": {"X-Tenant": "acme",
                                                       "Authorization": "Bearer nope"}},
            tags=["ops"],
        )
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/tools/{tool['id']}/duplicate",
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        copy = resp.json()
        assert copy["id"] != tool["id"]
        assert copy["name"] == "Fetcher (copy)"
        assert copy["slug"] == "fetcher-copy"
        assert copy["is_active"] is False
        assert copy["is_public"] is False
        assert copy["workspace_id"] == ws
        assert copy["tags"] == ["ops"]
        # Secrets stripped, non-secret config kept.
        assert copy["has_auth_config"] is True  # header/scheme remain
        assert copy["parameters"]["method"] == "POST"
        assert copy["parameters"]["channel"] == "#ops"
        assert "webhook_url" not in copy["parameters"]
        assert copy["parameters"]["headers"] == {"X-Tenant": "acme"}
        assert "sk-live-secret" not in resp.text
        assert "hooks.example.com" not in resp.text

        # Second duplicate gets the next slug, never a 409.
        resp2 = await client.post(
            f"/api/v1/workspaces/{ws}/tools/{tool['id']}/duplicate",
            headers=auth_headers,
        )
        assert resp2.status_code == 201, resp2.text
        assert resp2.json()["slug"] == "fetcher-copy-2"

    async def test_duplicate_other_workspace_404(
        self, client, auth_headers, second_user, test_workspace
    ):
        ws = test_workspace["id"]
        tool = await _create_tool(client, auth_headers, ws)
        other = (await client.post(
            "/api/v1/workspaces/", json={"name": "Other"},
            headers=second_user["auth_headers"],
        )).json()
        resp = await client.post(
            f"/api/v1/workspaces/{other['id']}/tools/{tool['id']}/duplicate",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 404

    async def test_duplicate_requires_admin_like_create(
        self, client, auth_headers, second_user, test_workspace
    ):
        ws = test_workspace["id"]
        tool = await _create_tool(client, auth_headers, ws)
        # second_user is not a member at all: refused, no copy made.
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/tools/{tool['id']}/duplicate",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code in (403, 404)
        # Unauthenticated (guest path) is refused too.
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/tools/{tool['id']}/duplicate"
        )
        assert resp.status_code in (401, 403)

    async def test_duplicate_public_tool_into_workspace(
        self, client, auth_headers, test_workspace
    ):
        ws = test_workspace["id"]
        tool = await _create_tool(
            client, auth_headers, ws, name="Shared", slug="shared-tool",
            is_public=True,
        )
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/tools/{tool['id']}/duplicate",
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["is_public"] is False
        assert resp.json()["slug"] == "shared-tool-copy"

    async def test_duplicate_connector_refused(self, db_session):
        from app.services import tool_service

        with pytest.raises(tool_service.ToolError, match="Connector"):
            await tool_service.duplicate_tool(
                db_session,
                {"tool_type": "connector", "name": "GitHub", "slug": "gh"},
                "ws-1",
            )


class TestConfigStatus:
    def test_row_derivation(self):
        from app.services.tool_service import tool_config_status

        status, hint = tool_config_status(
            {"slug": "slack-notify-ab12cd34", "parameters": {}}
        )
        assert status == "not_configured" and "webhook_url" in hint
        status, _ = tool_config_status(
            {"slug": "slack-notify", "parameters": {"webhook_url": "https://x"}}
        )
        assert status == "configured"
        status, hint = tool_config_status(
            {"slug": "api", "auth_type": "bearer", "auth_config": None}
        )
        assert status == "not_configured" and "bearer" in hint
        status, _ = tool_config_status(
            {"slug": "api", "auth_type": "bearer",
             "encrypted_auth_config": "blob"}
        )
        assert status == "configured"
        status, hint = tool_config_status(
            {"slug": "hook", "tool_type": "webhook", "source": None,
             "parameters": {}}
        )
        assert status == "not_configured" and "endpoint" in hint
        status, _ = tool_config_status({"slug": "calculator", "tool_type": "builtin"})
        assert status == "configured"

    async def test_list_labels_slack_and_web_search(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws = test_workspace["id"]
        from app.core.collections import TOOLS
        from app.core.db import stamp

        # Seed rows the way the workspace/demo seed does.
        db_session.add(TOOLS, stamp({
            "workspace_id": ws, "name": "Slack Notify", "slug": "slack-notify",
            "description": "notify", "tool_type": "builtin",
            "source": "builtin", "schema_definition": None,
            "parameters": {}, "retry_config": None, "auth_type": "none",
            "encrypted_auth_config": None, "is_public": False,
            "is_active": True, "version": 1, "tags": None,
        }))

        db_session.add(TOOLS, stamp({
            "workspace_id": None, "name": "Web Search", "slug": "web-search",
            "description": "search", "tool_type": "builtin",
            "source": "builtin", "schema_definition": None,
            "parameters": None, "retry_config": None, "auth_type": "none",
            "encrypted_auth_config": None, "is_public": True,
            "is_active": True, "version": 1, "tags": None,
        }))
        resp = await client.get(
            f"/api/v1/workspaces/{ws}/tools", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        by_slug = {t["slug"]: t for t in resp.json()}
        assert by_slug["slack-notify"]["config_status"] == "not_configured"
        assert "webhook_url" in by_slug["slack-notify"]["config_hint"]
        assert by_slug["web-search"]["config_status"] == "not_configured"
        assert "TAVILY_API_KEY" in by_slug["web-search"]["config_hint"]


class _RecordingAsyncClient:
    seen: dict = {}

    def __init__(self, **kwargs):
        type(self).seen = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, **kwargs):
        return httpx.Response(200, json={"ok": True})

    async def request(self, method, url, **kwargs):
        return httpx.Response(200, json={"ok": True})


class _RecordingSyncClient:
    seen: dict = {}

    def __init__(self, **kwargs):
        type(self).seen = kwargs

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def request(self, method, url, **kwargs):
        return httpx.Response(200, json={"ok": True})

    def post(self, url, **kwargs):
        return httpx.Response(200, json={"ok": True})


def _pin_passthrough(monkeypatch, module):
    from app.services import ssrf_guard

    monkeypatch.setattr(
        ssrf_guard, "pinned_target",
        lambda url, **kw: ssrf_guard.PinnedTarget(url=url),
    )
    if hasattr(module, "pinned_target"):
        monkeypatch.setattr(
            module, "pinned_target",
            lambda url, **kw: ssrf_guard.PinnedTarget(url=url),
        )


class TestPinnedEgressTrustEnv:
    async def test_slack_notify_client(self, monkeypatch):
        from app.services import builtin_tools

        _pin_passthrough(monkeypatch, builtin_tools)
        monkeypatch.setattr(httpx, "AsyncClient", _RecordingAsyncClient)
        tool = {"parameters": {"webhook_url": "https://hooks.slack.com/x"}}
        result = await builtin_tools._slack_notify(
            tool, {"message": "hi"}, db=None
        )
        assert result["ok"] is True
        assert _RecordingAsyncClient.seen["trust_env"] is False

    async def test_agent_runs_webhook_client(self, monkeypatch):
        from app.api import agent_runs

        _pin_passthrough(monkeypatch, agent_runs)
        monkeypatch.setattr(httpx, "AsyncClient", _RecordingAsyncClient)
        await agent_runs._post_webhook("https://example.com/hook", {"a": 1})
        assert _RecordingAsyncClient.seen["trust_env"] is False

    async def test_connector_sdk_pinned_vs_fixed(self, monkeypatch):
        from app.services.connectors import sdk

        _pin_passthrough(monkeypatch, sdk)
        seen = {}

        class FakeFactory(_RecordingAsyncClient):
            def __init__(self, **kwargs):
                seen.update(kwargs)

        monkeypatch.setattr(sdk, "_async_client_factory", FakeFactory)
        ctx = sdk.ConnectorContext(
            workspace_id="ws", connection_id="c", credentials={},
            connector_id="http",
        )
        await sdk.http_request(
            ctx, "GET", "https://example.com", service="HTTP", pinned=True
        )
        assert seen["trust_env"] is False
        await sdk.http_request(
            ctx, "GET", "https://api.github.com", service="GitHub"
        )
        # Fixed provider hosts keep legitimate env-proxy egress.
        assert seen["trust_env"] is True

    def test_webhook_debugger_client(self, monkeypatch, db_session):
        from app.services import webhook_debugger

        _pin_passthrough(monkeypatch, webhook_debugger)
        monkeypatch.setattr(webhook_debugger, "_is_safe_url", lambda url: True)
        monkeypatch.setattr(httpx, "Client", _RecordingSyncClient)
        result = webhook_debugger.test_webhook(
            db_session, "ws-1", "https://example.com/hook", body='{"a": 1}'
        )
        assert result["status_code"] == 200
        assert _RecordingSyncClient.seen["trust_env"] is False

    def test_log_sink_client(self, monkeypatch):
        from app.services import log_service

        _pin_passthrough(monkeypatch, log_service)
        monkeypatch.setattr(httpx, "Client", _RecordingSyncClient)
        sink = {"type": "webhook", "config": {}}
        status = log_service._send_http(
            sink, "POST", "https://example.com/logs", {}, b"{}"
        )
        assert status == 200
        assert _RecordingSyncClient.seen["trust_env"] is False
