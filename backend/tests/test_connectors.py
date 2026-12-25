"""Connector tests: catalog, encrypted storage, mocked provider APIs,
SSRF guard, Postgres read-only enforcement, Google token refresh,
agent tool binding, and workspace isolation.

All upstream HTTP is mocked through the sdk transport seam; Postgres
is mocked through a fake psycopg module. No network, no real secrets.
"""

import base64
import json
import os
import sys
import types

import httpx
import pytest

from app.core.collections import CONNECTOR_CONNECTIONS, TOOLS
from app.services import guardrails, secret_service
from app.services.connectors import REGISTRY
from app.services.connectors import sdk as connector_sdk

TOKEN = "super-secret-token-12345"


def _local_mode() -> bool:
    return os.environ.get("AGENTOS_MODE") == "local" or os.environ.get("LOCAL_MODE") == "1"


# ─── Fake upstream HTTP ────────────────────────────────────────────


class FakeResponse:
    def __init__(self, status_code=200, json_data=None, text=None, headers=None):
        self.status_code = status_code
        self.headers = headers or {}
        if text is not None:
            self.text = text
        elif json_data is not None:
            self.text = json.dumps(json_data)
        else:
            self.text = ""

    def json(self):
        return json.loads(self.text)


class Upstream:
    """Route table + call recorder standing in for httpx.AsyncClient."""

    def __init__(self):
        self.routes = []  # (method, url_substring, FakeResponse | Exception)
        self.calls = []

    def add(self, method, url_substring, json_data=None, status=200,
            text=None, headers=None):
        self.routes.append(
            (method, url_substring,
             FakeResponse(status, json_data, text, headers))
        )
        return self

    def add_error(self, method, url_substring, exc):
        self.routes.append((method, url_substring, exc))
        return self

    def client_factory(self):
        upstream = self

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def request(self, method, url, headers=None, params=None,
                              json=None, data=None):
                upstream.calls.append({
                    "method": method, "url": url, "headers": headers or {},
                    "params": params, "json": json, "data": data,
                })
                matches = [
                    r for r in upstream.routes
                    if r[0] == method and r[1] in url
                ]
                if not matches:
                    return FakeResponse(
                        404, {"message": f"no fake route for {method} {url}"}
                    )
                # Longest substring wins so /messages/msg1 beats /messages.
                _m, _s, response = max(matches, key=lambda r: len(r[1]))
                if isinstance(response, Exception):
                    raise response
                return response

        return FakeAsyncClient

    def calls_to(self, substring):
        return [c for c in self.calls if substring in c["url"]]


@pytest.fixture
def upstream(monkeypatch):
    fake = Upstream()
    monkeypatch.setattr(
        connector_sdk, "_async_client_factory", fake.client_factory()
    )
    return fake


# ─── Helpers ───────────────────────────────────────────────────────


async def connect(client, headers, workspace, connector_id, credentials,
                  name=None):
    resp = await client.post(
        f"/api/v1/workspaces/{workspace['id']}/connectors/{connector_id}/connect",
        json={"name": name, "credentials": credentials},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def run_action(client, headers, workspace, connection_id, action, params=None):
    resp = await client.post(
        f"/api/v1/workspaces/{workspace['id']}/connectors/connections/"
        f"{connection_id}/actions/{action}",
        json={"params": params or {}},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def catalog(client, headers, workspace):
    resp = await client.get(
        f"/api/v1/workspaces/{workspace['id']}/connectors", headers=headers
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["connectors"]


# ─── Catalog / registry ────────────────────────────────────────────


class TestCatalog:
    async def test_catalog_shape(self, client, auth_headers, test_workspace):
        connectors = await catalog(client, auth_headers, test_workspace)
        assert {c["id"] for c in connectors} == {
            "http", "github", "slack", "telegram", "discord",
            "notion", "google", "postgres", "whatsapp",
        }
        for connector in connectors:
            assert connector["name"]
            assert connector["description"]
            assert connector["category"]
            assert connector["auth_type"]
            assert connector["connected"] is False
            assert connector["connections"] == []
            for field in connector["auth_fields"]:
                assert set(field) == {"key", "label", "type", "required", "help"}
            for action in connector["actions"]:
                assert action["name"]
                assert action["params_schema"]["type"] == "object"
                assert isinstance(action["write"], bool)

    def test_registry_write_flags(self):
        expected_writes = {
            ("github", "create_issue"), ("slack", "post_message"),
            ("telegram", "send_message"), ("discord", "send_message"),
            ("notion", "create_page"), ("google", "gmail_send"),
            ("google", "calendar_create_event"), ("http", "request"),
            ("whatsapp", "send_text"), ("whatsapp", "send_template"),
        }
        for connector in REGISTRY.all():
            for action in connector.actions:
                assert action.write == (
                    (connector.id, action.name) in expected_writes
                ), (connector.id, action.name)

    def test_redact_text_masks_secrets_and_bearer(self):
        out = connector_sdk.redact_text(
            f"token={TOKEN} Authorization: Bearer abcdefgh12345678 "
            "postgresql://user:hunter2@db.example.com/app",
            [TOKEN],
        )
        assert TOKEN not in out
        assert "abcdefgh12345678" not in out
        assert "hunter2" not in out


# ─── Connect / storage ─────────────────────────────────────────────


class TestConnect:
    async def test_connect_encrypts_and_never_returns_secret(
        self, client, auth_headers, test_workspace, db_session
    ):
        connection = await connect(
            client, auth_headers, test_workspace, "github",
            {"token": TOKEN}, name="Work GitHub",
        )
        assert connection["connector_id"] == "github"
        assert connection["name"] == "Work GitHub"
        assert connection["status"] == "connected"
        assert TOKEN not in json.dumps(connection)
        assert "credentials" not in connection

        rows = db_session.query(CONNECTOR_CONNECTIONS)
        assert len(rows) == 1
        blob = rows[0]["encrypted_credentials"]
        assert blob and TOKEN not in blob
        assert json.loads(secret_service.decrypt_value(blob)) == {"token": TOKEN}
        assert "credentials" not in rows[0]

        connectors = await catalog(client, auth_headers, test_workspace)
        github = next(c for c in connectors if c["id"] == "github")
        assert github["connected"] is True
        assert github["connections"][0]["id"] == connection["id"]
        assert TOKEN not in json.dumps(connectors)

    async def test_connect_missing_required_credential(
        self, client, auth_headers, test_workspace
    ):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/github/connect",
            json={"credentials": {}}, headers=auth_headers,
        )
        assert resp.status_code == 400

    async def test_connect_unknown_credential_field(
        self, client, auth_headers, test_workspace
    ):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/github/connect",
            json={"credentials": {"token": TOKEN, "extra": "x"}},
            headers=auth_headers,
        )
        assert resp.status_code == 400

    async def test_connect_unknown_connector(
        self, client, auth_headers, test_workspace
    ):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/nope/connect",
            json={"credentials": {}}, headers=auth_headers,
        )
        assert resp.status_code == 404

    async def test_http_connects_without_credentials(
        self, client, auth_headers, test_workspace
    ):
        connection = await connect(
            client, auth_headers, test_workspace, "http", {}
        )
        assert connection["connector_id"] == "http"


# ─── Agent tool binding ────────────────────────────────────────────


class TestToolBinding:
    async def test_connect_creates_tools_write_needs_approval(
        self, client, auth_headers, test_workspace, db_session
    ):
        connection = await connect(
            client, auth_headers, test_workspace, "github", {"token": TOKEN}
        )
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/tools",
            headers=auth_headers,
        )
        assert resp.status_code == 200
        connector_tools = [
            t for t in resp.json() if t["tool_type"] == "connector"
        ]
        assert {t["slug"].rsplit("-", 1)[0] for t in connector_tools} == {
            "github-list-repos", "github-list-issues",
            "github-create-issue", "github-get-repo",
        }
        assert TOKEN not in json.dumps(resp.json())
        for tool in connector_tools:
            assert tool["parameters"]["connector_connection_id"] == connection["id"]
            assert "auth_config" not in tool and tool["has_auth_config"] is False

        rows = {
            r["parameters"]["connector_action"]: r
            for r in db_session.query(TOOLS, "workspace_id", test_workspace["id"])
            if (r.get("parameters") or {}).get("connector_connection_id")
        }
        needs, _reason = guardrails.requires_approval(rows["create_issue"], None)
        assert needs is True
        needs, _reason = guardrails.requires_approval(rows["list_repos"], None)
        assert needs is False
        assert rows["create_issue"]["retry_config"]["max_retries"] == 0

    async def test_disconnect_removes_tools_and_wipes_credentials(
        self, client, auth_headers, test_workspace, db_session, upstream
    ):
        connection = await connect(
            client, auth_headers, test_workspace, "slack",
            {"bot_token": TOKEN},
        )
        resp = await client.delete(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{connection['id']}",
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

        tools = (await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/tools",
            headers=auth_headers,
        )).json()
        assert [t for t in tools if t["tool_type"] == "connector"] == []

        connectors = await catalog(client, auth_headers, test_workspace)
        slack = next(c for c in connectors if c["id"] == "slack")
        assert slack["connected"] is False

        row = db_session.get(CONNECTOR_CONNECTIONS, connection["id"])
        assert row["encrypted_credentials"] is None
        assert row["deleted_at"]

        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{connection['id']}/actions/list_channels",
            json={"params": {}}, headers=auth_headers,
        )
        assert resp.status_code == 404

    async def test_connector_tool_runs_through_run_tool(
        self, client, auth_headers, test_workspace, db_session, upstream
    ):
        upstream.add("GET", "api.github.com/user/repos",
                     [{"full_name": "me/repo", "private": False}])
        await connect(client, auth_headers, test_workspace, "github",
                      {"token": TOKEN})
        tool = next(
            r for r in db_session.query(TOOLS, "workspace_id", test_workspace["id"])
            if (r.get("parameters") or {}).get("connector_action") == "list_repos"
        )
        from app.services.execution_engine import run_tool

        result, attempts = await run_tool(
            db_session, tool, params={}, workspace_id=test_workspace["id"]
        )
        assert attempts == 1
        assert result["ok"] is True
        assert result["data"]["repos"][0]["full_name"] == "me/repo"

    async def test_direct_execute_refuses_write_tool(
        self, client, auth_headers, test_workspace, upstream
    ):
        await connect(client, auth_headers, test_workspace, "github",
                      {"token": TOKEN})
        tools = (await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/tools",
            headers=auth_headers,
        )).json()
        write_tool = next(
            t for t in tools
            if (t.get("parameters") or {}).get("connector_action") == "create_issue"
        )
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/tools/"
            f"{write_tool['id']}/execute",
            json={"args": {"owner": "me", "repo": "repo", "title": "hi"}},
            headers=auth_headers,
        )
        assert resp.status_code == 403


# ─── Isolation / auth ──────────────────────────────────────────────


class TestIsolation:
    async def test_other_user_cannot_see_or_use_connection(
        self, client, auth_headers, second_user, test_workspace, upstream
    ):
        if _local_mode():
            pytest.skip("shared mode only")
        connection = await connect(
            client, auth_headers, test_workspace, "github", {"token": TOKEN}
        )
        other = second_user["auth_headers"]
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors",
            headers=other,
        )
        assert resp.status_code == 403
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{connection['id']}/test",
            headers=other,
        )
        assert resp.status_code == 403
        resp = await client.delete(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{connection['id']}",
            headers=other,
        )
        assert resp.status_code == 403

    async def test_connection_not_visible_from_other_workspace(
        self, client, auth_headers, second_user, test_workspace
    ):
        if _local_mode():
            pytest.skip("shared mode only")
        connection = await connect(
            client, auth_headers, test_workspace, "github", {"token": TOKEN}
        )
        other_ws = (await client.post(
            "/api/v1/workspaces/", json={"name": "Other"},
            headers=second_user["auth_headers"],
        )).json()
        resp = await client.post(
            f"/api/v1/workspaces/{other_ws['id']}/connectors/"
            f"connections/{connection['id']}/actions/list_repos",
            json={"params": {}}, headers=second_user["auth_headers"],
        )
        assert resp.status_code == 404

    async def test_unauthenticated_rejected(
        self, client, test_workspace
    ):
        if _local_mode():
            pytest.skip("shared mode only")
        # A guest on a non-demo workspace gets the sign-in hint, same
        # as the other guest-readable lists (agents, tools).
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors"
        )
        assert resp.status_code == 403
        assert "Sign in" in resp.json()["detail"]

    async def test_guest_reads_catalog_on_demo_workspace(self, client):
        """The Connectors page shows guests the catalog with a
        sign-in link instead of a connect button, so the catalog
        read must work on the public demo workspace. It carries no
        credentials and no connections."""
        if _local_mode():
            pytest.skip("shared mode only")
        demo = await client.get("/api/v1/demo/workspace")
        assert demo.status_code == 200, demo.text
        resp = await client.get(
            f"/api/v1/workspaces/{demo.json()['id']}/connectors"
        )
        assert resp.status_code == 200, resp.text
        connectors = resp.json()["connectors"]
        assert {c["id"] for c in connectors} == {
            "http", "github", "slack", "telegram", "discord",
            "notion", "google", "postgres", "whatsapp",
        }
        for connector in connectors:
            assert connector["connected"] is False
            assert connector["connections"] == []
        assert TOKEN not in resp.text

    async def test_guest_cannot_connect_test_or_run_on_demo(self, client):
        """Guest catalog read does not open the write paths."""
        if _local_mode():
            pytest.skip("shared mode only")
        demo = await client.get("/api/v1/demo/workspace")
        demo_id = demo.json()["id"]
        resp = await client.post(
            f"/api/v1/workspaces/{demo_id}/connectors/github/connect",
            json={"credentials": {"token": TOKEN}},
        )
        assert resp.status_code == 401
        resp = await client.post(
            f"/api/v1/workspaces/{demo_id}/connectors/"
            "connections/some-id/test"
        )
        assert resp.status_code == 401
        resp = await client.post(
            f"/api/v1/workspaces/{demo_id}/connectors/"
            "connections/some-id/actions/list_repos",
            json={"params": {}},
        )
        assert resp.status_code == 401
        resp = await client.delete(
            f"/api/v1/workspaces/{demo_id}/connectors/connections/some-id"
        )
        assert resp.status_code == 401

    async def test_signed_in_catalog_on_demo_is_404(
        self, client, auth_headers
    ):
        """Demo is guest-only: signed-in callers get 404 on the
        catalog too, same as agents/stats demo reads."""
        if _local_mode():
            pytest.skip("shared mode only")
        demo = await client.get("/api/v1/demo/workspace")
        resp = await client.get(
            f"/api/v1/workspaces/{demo.json()['id']}/connectors",
            headers=auth_headers,
        )
        assert resp.status_code == 404

    async def test_unknown_action_and_bad_params(
        self, client, auth_headers, test_workspace
    ):
        connection = await connect(
            client, auth_headers, test_workspace, "github", {"token": TOKEN}
        )
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{connection['id']}/actions/nope",
            json={"params": {}}, headers=auth_headers,
        )
        assert resp.status_code == 404
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{connection['id']}/actions/get_repo",
            json={"params": {"owner": "me"}}, headers=auth_headers,
        )
        assert resp.status_code == 400


# ─── HTTP connector + SSRF ─────────────────────────────────────────


class TestHttpConnector:
    async def test_request_sends_auth_header_and_body(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("POST", "93.184.216.34/echo", {"echo": True})
        connection = await connect(
            client, auth_headers, test_workspace, "http",
            {"api_key": TOKEN, "auth_header": "X-Api-Key", "base_url": "https://93.184.216.34"},
        )
        outcome = await run_action(
            client, auth_headers, test_workspace, connection["id"], "request",
            {"method": "POST", "url": "https://93.184.216.34/echo",
             "query": {"a": "1"}, "body": {"hello": "world"}},
        )
        assert outcome["ok"] is True
        assert outcome["result"]["status_code"] == 200
        assert outcome["result"]["body"] == {"echo": True}
        call = upstream.calls[0]
        assert call["headers"]["X-Api-Key"] == TOKEN
        assert call["json"] == {"hello": "world"}
        assert call["params"] == {"a": "1"}

    @pytest.mark.parametrize("url", [
        "http://127.0.0.1/admin",
        "http://10.0.0.5/internal",
        "http://192.168.1.1/router",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/admin",
        "http://localhost:8000/admin",
        "file:///etc/passwd",
    ])
    async def test_ssrf_targets_blocked(
        self, client, auth_headers, test_workspace, upstream, url
    ):
        connection = await connect(
            client, auth_headers, test_workspace, "http", {}
        )
        outcome = await run_action(
            client, auth_headers, test_workspace, connection["id"], "request",
            {"method": "GET", "url": url},
        )
        assert outcome["ok"] is False
        assert upstream.calls == []

    async def test_redirect_to_private_blocked(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("GET", "93.184.216.34/redir", {}, status=302,
                     headers={"location": "http://127.0.0.1/admin"})
        connection = await connect(
            client, auth_headers, test_workspace, "http", {"api_key": TOKEN, "base_url": "https://93.184.216.34"}
        )
        outcome = await run_action(
            client, auth_headers, test_workspace, connection["id"], "request",
            {"method": "GET", "url": "https://93.184.216.34/redir"},
        )
        assert outcome["ok"] is False
        assert len(upstream.calls) == 1

    async def test_upstream_error_redacts_key(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("GET", "93.184.216.34/fail",
                     {"message": f"bad key {TOKEN}"}, status=401)
        connection = await connect(
            client, auth_headers, test_workspace, "http", {"api_key": TOKEN, "base_url": "https://93.184.216.34"}
        )
        outcome = await run_action(
            client, auth_headers, test_workspace, connection["id"], "request",
            {"method": "GET", "url": "https://93.184.216.34/fail"},
        )
        assert outcome["ok"] is False
        assert outcome["result"]["status_code"] == 401
        assert TOKEN not in json.dumps(outcome)


# ─── GitHub / Slack / Telegram / Discord / Notion ──────────────────


class TestGitHub:
    async def test_actions_and_test(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("GET", "api.github.com/user/repos",
                     [{"full_name": "me/repo", "private": True}])
        upstream.add("GET", "api.github.com/repos/me/repo/issues",
                     [{"number": 3, "title": "Bug", "state": "open",
                       "user": {"login": "me"}, "labels": [{"name": "bug"}]}])
        upstream.add("POST", "api.github.com/repos/me/repo/issues",
                     {"number": 4, "title": "New", "state": "open",
                      "html_url": "https://github.com/me/repo/issues/4"},
                     status=201)
        upstream.add("GET", "api.github.com/repos/me/repo",
                     {"full_name": "me/repo", "default_branch": "main"})
        upstream.add("GET", "api.github.com/user", {"login": "me"})
        connection = await connect(
            client, auth_headers, test_workspace, "github", {"token": TOKEN}
        )
        cid = connection["id"]

        test = (await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{cid}/test", headers=auth_headers,
        )).json()
        assert test == {"ok": True, "detail": "Authenticated as me"}

        out = await run_action(client, auth_headers, test_workspace, cid,
                               "list_repos")
        assert out["result"]["repos"][0]["full_name"] == "me/repo"
        assert upstream.calls_to("/user/repos")[0]["headers"][
            "Authorization"] == f"Bearer {TOKEN}"

        out = await run_action(client, auth_headers, test_workspace, cid,
                               "list_issues", {"owner": "me", "repo": "repo"})
        assert out["result"]["issues"][0]["labels"] == ["bug"]

        out = await run_action(
            client, auth_headers, test_workspace, cid, "create_issue",
            {"owner": "me", "repo": "repo", "title": "New", "body": "text"},
        )
        assert out["result"]["number"] == 4

        out = await run_action(client, auth_headers, test_workspace, cid,
                               "get_repo", {"owner": "me", "repo": "repo"})
        assert out["result"]["default_branch"] == "main"

    async def test_error_maps_and_redacts(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("GET", "api.github.com/user/repos",
                     {"message": f"Bad credentials {TOKEN}"}, status=401)
        connection = await connect(
            client, auth_headers, test_workspace, "github", {"token": TOKEN}
        )
        out = await run_action(client, auth_headers, test_workspace,
                               connection["id"], "list_repos")
        assert out["ok"] is False
        assert out["result"]["status_code"] == 401
        assert out["result"]["retryable"] is False
        assert TOKEN not in json.dumps(out)


class TestSlack:
    async def test_actions_and_test(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("POST", "slack.com/api/auth.test",
                     {"ok": True, "user": "bot", "team": "Acme"})
        upstream.add("GET", "slack.com/api/conversations.list",
                     {"ok": True, "channels": [
                         {"id": "C1", "name": "general", "is_member": True}]})
        upstream.add("POST", "slack.com/api/chat.postMessage",
                     {"ok": True, "channel": "C1", "ts": "123.45"})
        connection = await connect(
            client, auth_headers, test_workspace, "slack",
            {"bot_token": TOKEN},
        )
        cid = connection["id"]
        test = (await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{cid}/test", headers=auth_headers,
        )).json()
        assert test["ok"] is True and "Acme" in test["detail"]

        out = await run_action(client, auth_headers, test_workspace, cid,
                               "list_channels")
        assert out["result"]["channels"][0]["name"] == "general"

        out = await run_action(client, auth_headers, test_workspace, cid,
                               "post_message",
                               {"channel": "C1", "text": "hello"})
        assert out["result"]["ts"] == "123.45"

    async def test_slack_ok_false_is_error(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("GET", "slack.com/api/conversations.list",
                     {"ok": False, "error": "invalid_auth"})
        connection = await connect(
            client, auth_headers, test_workspace, "slack",
            {"bot_token": TOKEN},
        )
        out = await run_action(client, auth_headers, test_workspace,
                               connection["id"], "list_channels")
        assert out["ok"] is False
        assert "invalid_auth" in out["result"]["error"]


class TestTelegram:
    async def test_actions_and_test(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("POST", "/getMe",
                     {"ok": True, "result": {"username": "mybot"}})
        upstream.add("POST", "/sendMessage",
                     {"ok": True, "result": {"message_id": 9,
                                             "chat": {"id": 42},
                                             "date": 1700000000}})
        upstream.add("POST", "/getUpdates",
                     {"ok": True, "result": [{"update_id": 1}]})
        connection = await connect(
            client, auth_headers, test_workspace, "telegram",
            {"bot_token": TOKEN},
        )
        cid = connection["id"]
        test = (await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{cid}/test", headers=auth_headers,
        )).json()
        assert test == {"ok": True, "detail": "Authenticated as @mybot"}

        out = await run_action(client, auth_headers, test_workspace, cid,
                               "send_message",
                               {"chat_id": "42", "text": "hi"})
        assert out["result"]["message_id"] == 9

        out = await run_action(client, auth_headers, test_workspace, cid,
                               "get_updates", {"limit": 5})
        assert out["result"]["count"] == 1

    async def test_error_never_leaks_token_in_url(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("POST", "/sendMessage",
                     {"ok": False, "error_code": 400,
                      "description": "chat not found"}, status=400)
        connection = await connect(
            client, auth_headers, test_workspace, "telegram",
            {"bot_token": TOKEN},
        )
        out = await run_action(client, auth_headers, test_workspace,
                               connection["id"], "send_message",
                               {"chat_id": "42", "text": "hi"})
        assert out["ok"] is False
        assert TOKEN not in json.dumps(out)


class TestDiscord:
    async def test_actions_and_test(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("GET", "discord.com/api/v10/users/@me/guilds",
                     [{"id": "1", "name": "Guild", "owner": False}])
        upstream.add("GET", "discord.com/api/v10/users/@me",
                     {"username": "botty"})
        upstream.add("POST", "discord.com/api/v10/channels/123/messages",
                     {"id": "m1", "channel_id": "123",
                      "timestamp": "2026-01-01T00:00:00Z"})
        connection = await connect(
            client, auth_headers, test_workspace, "discord",
            {"bot_token": TOKEN},
        )
        cid = connection["id"]
        test = (await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{cid}/test", headers=auth_headers,
        )).json()
        assert test["ok"] is True and "botty" in test["detail"]

        out = await run_action(client, auth_headers, test_workspace, cid,
                               "list_guilds")
        assert out["result"]["guilds"][0]["name"] == "Guild"
        assert upstream.calls_to("/guilds")[0]["headers"][
            "Authorization"] == f"Bot {TOKEN}"

        out = await run_action(client, auth_headers, test_workspace, cid,
                               "send_message",
                               {"channel_id": "123", "content": "hello"})
        assert out["result"]["id"] == "m1"

        out = await run_action(client, auth_headers, test_workspace, cid,
                               "send_message",
                               {"channel_id": "not-numeric", "content": "x"})
        assert out["ok"] is False

    async def test_error_maps(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("GET", "discord.com/api/v10/users/@me/guilds",
                     {"message": "401: Unauthorized"}, status=401)
        connection = await connect(
            client, auth_headers, test_workspace, "discord",
            {"bot_token": TOKEN},
        )
        out = await run_action(client, auth_headers, test_workspace,
                               connection["id"], "list_guilds")
        assert out["ok"] is False
        assert out["result"]["status_code"] == 401


class TestNotion:
    async def test_actions_and_test(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("GET", "api.notion.com/v1/users/me", {"name": "Bot"})
        upstream.add("POST", "api.notion.com/v1/search", {
            "results": [{
                "id": "p1", "object": "page", "url": "https://notion.so/p1",
                "properties": {"Name": {"type": "title", "title": [
                    {"plain_text": "Roadmap"}]}},
            }],
            "has_more": False,
        })
        upstream.add("POST", "api.notion.com/v1/pages",
                     {"id": "p2", "object": "page",
                      "url": "https://notion.so/p2"})
        connection = await connect(
            client, auth_headers, test_workspace, "notion", {"token": TOKEN}
        )
        cid = connection["id"]
        test = (await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{cid}/test", headers=auth_headers,
        )).json()
        assert test["ok"] is True

        out = await run_action(client, auth_headers, test_workspace, cid,
                               "search", {"query": "road"})
        assert out["result"]["results"][0]["title"] == "Roadmap"
        assert upstream.calls_to("/search")[0]["headers"][
            "Notion-Version"] == "2022-06-28"

        out = await run_action(
            client, auth_headers, test_workspace, cid, "create_page",
            {"parent_id": "db1", "parent_type": "database",
             "title": "Task", "content": "Do it"},
        )
        assert out["result"]["id"] == "p2"
        body = upstream.calls_to("/pages")[0]["json"]
        assert body["parent"] == {"database_id": "db1"}
        assert body["properties"]["Name"]["title"][0]["text"][
            "content"] == "Task"
        assert body["children"][0]["type"] == "paragraph"

    async def test_error_maps(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("POST", "api.notion.com/v1/search",
                     {"message": "API token is invalid"}, status=401)
        connection = await connect(
            client, auth_headers, test_workspace, "notion", {"token": TOKEN}
        )
        out = await run_action(client, auth_headers, test_workspace,
                               connection["id"], "search", {})
        assert out["ok"] is False
        assert out["result"]["status_code"] == 401


# ─── Google ────────────────────────────────────────────────────────

GOOGLE_CREDS = {
    "client_id": "client-id-123",
    "client_secret": "client-secret-456",
    "refresh_token": "refresh-token-789",
}


def google_upstream(upstream):
    upstream.add("POST", "oauth2.googleapis.com/token",
                 {"access_token": "access-token-abc", "expires_in": 3600})
    return upstream


class TestGoogle:
    async def test_token_refresh_and_gmail_list(
        self, client, auth_headers, test_workspace, upstream
    ):
        google_upstream(upstream)
        upstream.add("GET", "gmail/v1/users/me/messages/msg1", {
            "id": "msg1", "threadId": "t1", "snippet": "hello",
            "payload": {"headers": [
                {"name": "Subject", "value": "Hi"},
                {"name": "From", "value": "a@example.com"},
            ]},
        })
        upstream.add("GET", "gmail/v1/users/me/messages",
                     {"messages": [{"id": "msg1"}],
                      "resultSizeEstimate": 1})
        connection = await connect(
            client, auth_headers, test_workspace, "google", GOOGLE_CREDS
        )
        cid = connection["id"]

        test = (await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{cid}/test", headers=auth_headers,
        )).json()
        assert test["ok"] is True
        token_call = upstream.calls_to("oauth2.googleapis.com/token")[0]
        assert token_call["data"]["grant_type"] == "refresh_token"
        assert token_call["data"]["refresh_token"] == "refresh-token-789"

        out = await run_action(client, auth_headers, test_workspace, cid,
                               "gmail_list", {"query": "is:unread"})
        assert out["result"]["messages"][0]["subject"] == "Hi"
        gmail_call = upstream.calls_to("/messages/msg1")[0]
        assert gmail_call["headers"]["Authorization"] == (
            "Bearer access-token-abc"
        )

    async def test_gmail_send_calendar_drive_sheets(
        self, client, auth_headers, test_workspace, upstream
    ):
        google_upstream(upstream)
        upstream.add("POST", "gmail/v1/users/me/messages/send",
                     {"id": "sent1", "threadId": "t9"})
        upstream.add("GET", "calendar/v3/calendars/primary/events",
                     {"items": [{"id": "e1", "summary": "Standup",
                                 "start": {"dateTime": "2026-01-01T09:00:00Z"},
                                 "end": {"dateTime": "2026-01-01T09:30:00Z"}}]})
        upstream.add("POST", "calendar/v3/calendars/primary/events",
                     {"id": "e2", "summary": "Review",
                      "htmlLink": "https://calendar.google.com/e2"})
        upstream.add("GET", "drive/v3/files",
                     {"files": [{"id": "f1", "name": "Report"}]})
        upstream.add("GET", "v4/spreadsheets/sheet1/values/",
                     {"range": "Sheet1!A1:B2",
                      "values": [["a", "b"], ["1", "2"]]})
        connection = await connect(
            client, auth_headers, test_workspace, "google", GOOGLE_CREDS
        )
        cid = connection["id"]

        out = await run_action(
            client, auth_headers, test_workspace, cid, "gmail_send",
            {"to": "b@example.com", "subject": "Hello", "body": "Body text"},
        )
        assert out["result"]["id"] == "sent1"
        raw = upstream.calls_to("/messages/send")[0]["json"]["raw"]
        decoded = base64.urlsafe_b64decode(raw).decode()
        assert "To: b@example.com" in decoded
        assert "Subject: Hello" in decoded
        assert "Body text" in decoded

        out = await run_action(client, auth_headers, test_workspace, cid,
                               "calendar_list_events", {})
        assert out["result"]["events"][0]["summary"] == "Standup"

        out = await run_action(
            client, auth_headers, test_workspace, cid,
            "calendar_create_event",
            {"summary": "Review", "start": "2026-01-02T10:00:00Z",
             "end": "2026-01-02T11:00:00Z",
             "attendees": ["c@example.com"]},
        )
        assert out["result"]["id"] == "e2"
        body = [c for c in upstream.calls_to("/events")
                if c["method"] == "POST"][0]["json"]
        assert body["attendees"] == [{"email": "c@example.com"}]

        out = await run_action(client, auth_headers, test_workspace, cid,
                               "drive_list_files", {})
        assert out["result"]["files"][0]["name"] == "Report"

        out = await run_action(
            client, auth_headers, test_workspace, cid, "sheets_read",
            {"spreadsheet_id": "sheet1", "range": "Sheet1!A1:B2"},
        )
        assert out["result"]["values"] == [["a", "b"], ["1", "2"]]

    async def test_refresh_failure_is_clean_error(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("POST", "oauth2.googleapis.com/token",
                     {"error": "invalid_grant",
                      "error_description": "Token has been revoked"},
                     status=400)
        connection = await connect(
            client, auth_headers, test_workspace, "google", GOOGLE_CREDS
        )
        out = await run_action(client, auth_headers, test_workspace,
                               connection["id"], "gmail_list", {})
        assert out["ok"] is False
        assert "refresh-token-789" not in json.dumps(out)
        assert "client-secret-456" not in json.dumps(out)


# ─── Postgres ──────────────────────────────────────────────────────


class FakePgCursor:
    def __init__(self, recorder):
        self.recorder = recorder
        self.description = None
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        self.recorder["executed"].append((sql, params))
        lowered = sql.lower()
        if "statement_timeout" in lowered:
            self.description = None
            self._rows = []
        elif "information_schema" in lowered:
            self.description = [("table_schema",), ("table_name",),
                                ("table_type",)]
            self._rows = [("public", "users", "BASE TABLE")]
        elif "select 1" in lowered:
            self.description = [("ok",)]
            self._rows = [(1,)]
        else:
            self.description = [("id",), ("name",)]
            self._rows = [(1, "alice"), (2, "bob")]

    def fetchmany(self, size):
        return self._rows[:size]


class FakePgConnection:
    def __init__(self, recorder):
        self.recorder = recorder

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def set_read_only(self, value):
        self.recorder["read_only"] = value

    def cursor(self):
        return FakePgCursor(self.recorder)

    def rollback(self):
        self.recorder["rolled_back"] = True


@pytest.fixture
def fake_pg(monkeypatch):
    recorder = {"executed": [], "connect_args": []}
    module = types.ModuleType("psycopg")

    def connect(connection_string, **kwargs):
        recorder["connect_args"].append((connection_string, kwargs))
        return FakePgConnection(recorder)

    module.connect = connect
    monkeypatch.setitem(sys.modules, "psycopg", module)
    return recorder


PG_DSN = "postgresql://reader:pw123@db.example.com:5432/app"


class TestPostgres:
    async def test_query_list_tables_and_test(
        self, client, auth_headers, test_workspace, fake_pg
    ):
        connection = await connect(
            client, auth_headers, test_workspace, "postgres",
            {"connection_string": PG_DSN},
        )
        cid = connection["id"]

        test = (await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{cid}/test", headers=auth_headers,
        )).json()
        assert test["ok"] is True
        assert fake_pg["read_only"] is True

        out = await run_action(
            client, auth_headers, test_workspace, cid, "query",
            {"sql": "SELECT id, name FROM users WHERE id > %s",
             "params": [0], "limit": 10},
        )
        assert out["ok"] is True
        assert out["result"]["rows"] == [
            {"id": 1, "name": "alice"}, {"id": 2, "name": "bob"}
        ]
        executed = [sql for sql, _p in fake_pg["executed"]]
        assert any("WHERE id > %s" in sql for sql in executed)

        out = await run_action(client, auth_headers, test_workspace, cid,
                               "list_tables", {"schema": "public"})
        assert out["result"]["tables"][0]["table_name"] == "users"

    @pytest.mark.parametrize("sql", [
        "INSERT INTO users VALUES (1)",
        "UPDATE users SET name = 'x'",
        "DELETE FROM users",
        "DROP TABLE users",
        "SELECT * FROM users; DROP TABLE users",
        "WITH gone AS (DELETE FROM users RETURNING *) SELECT * FROM gone",
        "SELECT * INTO backup FROM users",
        "SELECT pg_sleep(10)",
        "SELECT * FROM users FOR UPDATE",
        "-- comment\nSELECT 1",
        "TRUNCATE users",
        "CREATE TABLE x (id int)",
    ])
    async def test_write_sql_rejected(
        self, client, auth_headers, test_workspace, fake_pg, sql
    ):
        connection = await connect(
            client, auth_headers, test_workspace, "postgres",
            {"connection_string": PG_DSN},
        )
        out = await run_action(
            client, auth_headers, test_workspace, connection["id"],
            "query", {"sql": sql},
        )
        assert out["ok"] is False, sql
        # Nothing reached the database.
        assert fake_pg["executed"] == []

    async def test_private_host_blocked(
        self, client, auth_headers, test_workspace, fake_pg
    ):
        connection = await connect(
            client, auth_headers, test_workspace, "postgres",
            {"connection_string":
             "postgresql://reader:pw123@127.0.0.1:5432/app"},
        )
        test = (await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{connection['id']}/test", headers=auth_headers,
        )).json()
        assert test["ok"] is False
        assert fake_pg["connect_args"] == []


# ─── Transport failures ────────────────────────────────────────────


class TestTransport:
    async def test_timeout_is_retryable_and_clean(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add_error(
            "GET", "api.github.com/user/repos",
            httpx.TimeoutException(f"timed out with {TOKEN}"),
        )
        connection = await connect(
            client, auth_headers, test_workspace, "github", {"token": TOKEN}
        )
        out = await run_action(client, auth_headers, test_workspace,
                               connection["id"], "list_repos")
        assert out["ok"] is False
        assert out["result"]["retryable"] is True
        assert TOKEN not in json.dumps(out)

    async def test_test_connection_failure_updates_status(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("GET", "api.github.com/user",
                     {"message": "Bad credentials"}, status=401)
        connection = await connect(
            client, auth_headers, test_workspace, "github", {"token": TOKEN}
        )
        test = (await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{connection['id']}/test", headers=auth_headers,
        )).json()
        assert test["ok"] is False
        connectors = await catalog(client, auth_headers, test_workspace)
        github = next(c for c in connectors if c["id"] == "github")
        assert github["connections"][0]["status"] == "error"


class TestHttpBaseUrlAndRedirects:
    async def test_base_url_path_and_test_ping(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("GET", "93.184.216.34/api/items", {"items": []})
        upstream.add("GET", "93.184.216.34/api", {"ok": True})
        connection = await connect(
            client, auth_headers, test_workspace, "http",
            {"api_key": TOKEN, "base_url": "https://93.184.216.34/api"},
        )
        cid = connection["id"]
        test = (await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{cid}/test", headers=auth_headers,
        )).json()
        assert test["ok"] is True

        out = await run_action(client, auth_headers, test_workspace, cid,
                               "request", {"path": "/items"})
        assert out["ok"] is True
        assert out["result"]["body"] == {"items": []}

    async def test_redirect_success_drops_auth_cross_host(
        self, client, auth_headers, test_workspace, upstream
    ):
        upstream.add("GET", "93.184.216.34/redir", {}, status=302,
                     headers={"location": "https://8.8.8.8/target"})
        upstream.add("GET", "8.8.8.8/target", {"landed": True})
        connection = await connect(
            client, auth_headers, test_workspace, "http",
            {"api_key": TOKEN, "base_url": "https://93.184.216.34"},
        )
        out = await run_action(
            client, auth_headers, test_workspace, connection["id"],
            "request", {"url": "https://93.184.216.34/redir"},
        )
        assert out["ok"] is True
        assert out["result"]["body"] == {"landed": True}
        second = upstream.calls[1]
        assert "X-API-Key" not in second["headers"]

    async def test_no_base_url_test_is_honest(
        self, client, auth_headers, test_workspace, upstream
    ):
        connection = await connect(
            client, auth_headers, test_workspace, "http", {}
        )
        test = (await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{connection['id']}/test", headers=auth_headers,
        )).json()
        assert test["ok"] is True
        assert "nothing to ping" in test["detail"]


class TestCredentialDecryptionFailure:
    async def test_corrupt_blob_fails_closed(
        self, client, auth_headers, test_workspace, db_session, upstream
    ):
        connection = await connect(
            client, auth_headers, test_workspace, "github", {"token": TOKEN}
        )
        row = db_session.get(CONNECTOR_CONNECTIONS, connection["id"])
        row["encrypted_credentials"] = "not-a-fernet-blob"
        db_session.set(CONNECTOR_CONNECTIONS, connection["id"], row)
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{connection['id']}/actions/list_repos",
            json={"params": {}}, headers=auth_headers,
        )
        assert resp.status_code == 500
        assert TOKEN not in resp.text
