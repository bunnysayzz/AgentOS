"""BYOK tests: custom providers, secret refs, custom MCP servers.

Covers the adopted patterns from the BYOK/MCP research: any OpenAI-
compatible provider with a name + base URL + key + default model, loud
validation at add time (never silently dropped), Dify-style masked key
hints, a pluggable key-provider seam that keeps Fernet, workspace
scoping, server-side {{secrets.NAME}} resolution, MCP Verify Connection
(initialize + tools/list) with per-server timeouts and fail-loud
behavior, and the SSRF guardrail on user-supplied URLs.
"""

import httpx
import pytest

from app.core.db import FirestoreDB
from app.core.enums import LLMProvider
from app.schemas.mcp import (
    ChatCompletionRequest,
    ChatMessage,
    CustomMCPServerCreate,
    ProviderConfigCreate,
)
from app.schemas.secret import SecretCreate
from app.services import (
    custom_mcp_service,
    mcp_service,
    provider_service,
    secret_service,
)
from app.services.custom_mcp_service import CustomMCPError
from app.services.secret_service import SecretRefError
from app.services.ssrf_guard import SSRFBlockedError, check_url_allowed

# Public IP literal, so no DNS lookup happens in tests.
PUBLIC_URL = "https://93.184.216.34/v1"
MCP_URL = "https://93.184.216.34/mcp"


# ─── SSRF guardrail ──────────────────────────────────────────


class TestSSRFGuard:
    @pytest.mark.parametrize(
        "url",
        [
            "http://localhost:11434/v1",
            "http://localhost:9000/mcp",
            "http://127.0.0.1:8080/v1",
            "http://10.0.0.5/v1",
            "http://192.168.1.10/v1",
            "http://172.16.0.9/v1",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]/v1",
            "ftp://93.184.216.34/v1",
            "https://",
            "not-a-url",
        ],
    )
    def test_blocked_targets(self, url):
        with pytest.raises(SSRFBlockedError):
            check_url_allowed(url)

    def test_public_ip_literal_allowed(self):
        assert check_url_allowed(PUBLIC_URL) == PUBLIC_URL

    def test_public_hostname_with_public_dns(self, monkeypatch):
        monkeypatch.setattr(
            "app.services.ssrf_guard._resolve_host",
            lambda host: ["93.184.216.34"],
        )
        assert check_url_allowed("https://gateway.example.com/v1").startswith("https://")

    def test_hostname_resolving_private_is_blocked(self, monkeypatch):
        monkeypatch.setattr(
            "app.services.ssrf_guard._resolve_host",
            lambda host: ["10.1.2.3"],
        )
        with pytest.raises(SSRFBlockedError):
            check_url_allowed("https://gateway.example.com/v1")

    def test_egress_proxy_addresses_are_not_blocked(self, monkeypatch):
        # Sandboxed DNS and egress proxies answer 198.18/15 (benchmarking)
        # for every public host. That range cannot address an internal
        # service, so it must not reject legitimate providers.
        monkeypatch.setattr(
            "app.services.ssrf_guard._resolve_host",
            lambda host: ["198.18.83.196"],
        )
        assert check_url_allowed("https://api.groq.com/openai/v1").startswith("https://")

    def test_unresolvable_host_is_blocked(self, monkeypatch):
        monkeypatch.setattr("app.services.ssrf_guard._resolve_host", lambda host: [])
        with pytest.raises(SSRFBlockedError):
            check_url_allowed("https://no-such-host.example/v1")

    def test_allow_private_override_allows_loopback(self):
        # Local mode passes allow_private=True (the operator runs the
        # server themselves); hosted mode never does.
        assert check_url_allowed("http://127.0.0.1:8080/v1", allow_private=True) == "http://127.0.0.1:8080/v1"
        assert check_url_allowed("http://localhost:11434/v1", allow_private=True) == "http://localhost:11434/v1"


# ─── Key provider seam + masking ───────────────────────────


class TestKeyProvider:
    def test_fernet_round_trip_both_scopes(self):
        assert provider_service._decrypt_key(
            provider_service._encrypt_key("sk-test-key")
        ) == "sk-test-key"
        assert secret_service.decrypt_value(
            secret_service.encrypt_value("my-secret")
        ) == "my-secret"

    def test_masked_hint_dify_style(self):
        hint = provider_service.masked_key_hint(
            provider_service._encrypt_key("ab123456yz")
        )
        assert hint == "ab***yz"
        assert "123456" not in hint

    def test_masked_hint_short_key(self):
        assert provider_service.masked_key_hint(
            provider_service._encrypt_key("abc")
        ) == "****"

    def test_unknown_key_provider_type_fails_fast(self, monkeypatch):
        from app.core.config import settings
        from app.services import key_provider

        monkeypatch.setattr(settings, "AGENTOS_KEY_PROVIDER_TYPE", "vault-that-does-not-exist")
        with pytest.raises(RuntimeError, match="Unknown AGENTOS_KEY_PROVIDER_TYPE"):
            key_provider.get_key_provider()


# ─── Custom provider: loud validation + probe + routing ───


def _custom_create(**overrides):
    data = {
        "provider": LLMProvider.CUSTOM,
        "api_key": "test-key-123",
        "base_url": PUBLIC_URL,
        "default_model": "my-model",
        "display_name": "My Box",
    }
    data.update(overrides)
    return ProviderConfigCreate(**data)


class TestCustomProviderValidation:
    async def test_missing_base_url_fails_loud(self, db_session: FirestoreDB):
        with pytest.raises(ValueError, match="base URL"):
            await provider_service.upsert_provider_config(
                db_session, _custom_create(base_url=None)
            )

    async def test_missing_default_model_fails_loud(self, db_session: FirestoreDB):
        with pytest.raises(ValueError, match="default model"):
            await provider_service.upsert_provider_config(
                db_session, _custom_create(default_model=None)
            )

    async def test_private_base_url_blocked(self, db_session: FirestoreDB):
        with pytest.raises(ValueError, match="non-public|localhost"):
            await provider_service.upsert_provider_config(
                db_session, _custom_create(base_url="http://127.0.0.1:8080/v1")
            )

    async def test_valid_custom_saves_with_display_name(
        self, db_session: FirestoreDB
    ):
        row = await provider_service.upsert_provider_config(
            db_session, _custom_create()
        )
        assert row["display_name"] == "My Box"
        assert row["base_url"] == PUBLIC_URL
        assert provider_service.masked_key_hint(row["encrypted_api_key"]) == "te***23"

    async def test_update_keeps_stored_base_url(self, db_session: FirestoreDB):
        await provider_service.upsert_provider_config(db_session, _custom_create())
        # An update that omits base_url keeps the stored one (no loud fail).
        row = await provider_service.upsert_provider_config(
            db_session,
            ProviderConfigCreate(
                provider=LLMProvider.CUSTOM,
                api_key="new-key-999",
                default_model="my-model-2",
            ),
        )
        assert row["base_url"] == PUBLIC_URL
        assert row["default_model"] == "my-model-2"


class FakeModelsClient:
    """httpx.AsyncClient stand-in returning a /models list."""

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, **kwargs):
        assert url == PUBLIC_URL + "/models"
        assert kwargs["headers"]["Authorization"] == "Bearer test-key-123"
        return _FakeResp(200, {"data": [{"id": "my-model"}, {"id": "my-model-2"}]})

    async def post(self, url, **kwargs):
        raise AssertionError("unexpected POST")


class _FakeResp:
    def __init__(self, status_code, json_data):
        self.status_code = status_code
        self._json = json_data
        self.headers = {}
        self.text = ""

    def json(self):
        return self._json


class TestCustomProviderProbe:
    async def test_probe_and_fetch_models(self, db_session: FirestoreDB, monkeypatch):
        await provider_service.upsert_provider_config(db_session, _custom_create())
        monkeypatch.setattr(httpx, "AsyncClient", FakeModelsClient)
        ok, err = await provider_service.test_connection(db_session, LLMProvider.CUSTOM)
        assert ok is True
        assert err == "Connection successful"
        models = await provider_service.fetch_provider_models(
            db_session, LLMProvider.CUSTOM
        )
        assert models == ["my-model", "my-model-2"]

    async def test_probe_without_base_url_fails_loud(self, db_session: FirestoreDB):
        # Stored directly (bypassing upsert validation) to test the probe.
        from app.core.db import AttrDict, new_id, now_iso

        db_session.set(
            provider_service.PROVIDER_CONFIGS,
            "custom",
            AttrDict({
                "id": new_id(),
                "provider": "custom",
                "encrypted_api_key": provider_service._encrypt_key("k"),
                "base_url": None,
                "default_model": "my-model",
                "is_active": True,
                "created_at": now_iso(),
            }),
        )
        ok, err = await provider_service.test_connection(db_session, LLMProvider.CUSTOM)
        assert ok is False
        assert "base URL" in (err or "")


def _chat_req(model):
    return ChatCompletionRequest(
        model=model, messages=[ChatMessage(role="user", content="Hello")]
    )


class TestCustomProviderRouting:
    async def test_custom_model_routes_to_custom_first(
        self, db_session: FirestoreDB, monkeypatch
    ):
        await provider_service.upsert_provider_config(db_session, _custom_create())
        seen = []

        async def fake_call(api_key, messages, model, temperature, max_tokens, base_url="https://api.openai.com/v1", **kwargs):
            seen.append((base_url, model))
            return {
                "choices": [{"message": {"role": "assistant", "content": "hi from custom"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            }

        monkeypatch.setattr(mcp_service, "_call_openai_compatible", fake_call)
        resp = await mcp_service.route_chat_completion(db_session, _chat_req("my-model"))
        assert resp.provider == LLMProvider.CUSTOM
        assert resp.model == "my-model"
        assert resp.choices[0]["message"]["content"] == "hi from custom"
        assert seen[0] == (PUBLIC_URL, "my-model")

    async def test_custom_without_base_url_errors_clearly(
        self, db_session: FirestoreDB, monkeypatch
    ):
        from app.core.db import AttrDict, new_id, now_iso

        db_session.set(
            provider_service.PROVIDER_CONFIGS,
            "custom",
            AttrDict({
                "id": new_id(),
                "provider": "custom",
                "encrypted_api_key": provider_service._encrypt_key("k"),
                "base_url": None,
                "default_model": "my-model",
                "is_active": True,
                "created_at": now_iso(),
            }),
        )
        resp = await mcp_service.route_chat_completion(db_session, _chat_req("my-model"))
        assert "base URL" in resp.choices[0]["message"]["content"]


# ─── Secrets by reference ──────────────────────────────────


class TestSecretRefs:
    async def test_resolve_replaces_ref(self, db_session: FirestoreDB):
        await secret_service.create_secret(
            db_session, "ws1", SecretCreate(name="Key", slug="my_key", value="shh-value")
        )
        out = await secret_service.resolve_secret_refs(
            db_session, "ws1", "use {{secrets.my_key}} here"
        )
        assert out == "use shh-value here"

    async def test_unknown_secret_fails_loud(self, db_session: FirestoreDB):
        with pytest.raises(SecretRefError, match="nope"):
            await secret_service.resolve_secret_refs(
                db_session, "ws1", "use {{secrets.nope}} here"
            )

    async def test_no_refs_unchanged(self, db_session: FirestoreDB):
        assert (
            await secret_service.resolve_secret_refs(db_session, "ws1", "plain text")
            == "plain text"
        )

    async def test_resolve_in_dict(self, db_session: FirestoreDB):
        await secret_service.create_secret(
            db_session, "ws1", SecretCreate(name="K", slug="k", value="v1")
        )
        out = await secret_service.resolve_secret_refs_in_dict(
            db_session, "ws1", {"a": "Bearer {{secrets.k}}", "b": "plain"}
        )
        assert out == {"a": "Bearer v1", "b": "plain"}


# ─── Custom MCP servers ────────────────────────────────────


class FakeMCPClient:
    """httpx.AsyncClient stand-in speaking JSON-RPC to a fake MCP server."""

    def __init__(self, *args, **kwargs):
        self.posts = []
        self._calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, **kwargs):
        raise AssertionError("unexpected GET")

    async def post(self, url, **kwargs):
        self.posts.append((url, kwargs.get("json") or {}))
        self._calls += 1
        body = kwargs.get("json") or {}
        method = body.get("method")
        if method == "initialize":
            return _FakeResp(200, {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-03-26", "capabilities": {}, "serverInfo": {"name": "fake", "version": "1"}}})
        if method == "notifications/initialized":
            return _FakeResp(200, {})
        if method == "tools/list":
            return _FakeResp(200, {"jsonrpc": "2.0", "id": 2, "result": {"tools": [
                {"name": "search", "description": "Search the web", "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}}},
                {"name": "fetch", "description": "Fetch a URL", "inputSchema": {"type": "object", "properties": {}}},
            ]}})
        if method == "tools/call":
            return _FakeResp(200, {"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": "tool-result"}]}})
        return _FakeResp(200, {"jsonrpc": "2.0", "id": 1, "result": {}})

    def stream(self, *args, **kwargs):
        raise AssertionError("unexpected stream")


def _mcp_create(**overrides):
    data = {
        "name": "Fake Search",
        "url": MCP_URL,
        "transport": "streamable-http",
        "auth_type": "none",
    }
    data.update(overrides)
    return CustomMCPServerCreate(**data)


class TestCustomMCP:
    async def test_create_tests_and_lists_tools(self, db_session: FirestoreDB, monkeypatch):
        monkeypatch.setattr(httpx, "AsyncClient", FakeMCPClient)
        server, result = await custom_mcp_service.create_custom_mcp_server(
            db_session, "ws1", _mcp_create()
        )
        assert result["success"] is True
        assert len(result["tools"]) == 2
        assert server["tool_count"] == 2
        assert server["tools"][0]["name"] == "search"
        # No secret material in the public view.
        assert "encrypted_auth_token" not in server
        assert "auth_token" not in server

    async def test_private_url_blocked(self, db_session: FirestoreDB):
        with pytest.raises(CustomMCPError, match="non-public|localhost"):
            await custom_mcp_service.create_custom_mcp_server(
                db_session, "ws1", _mcp_create(url="http://127.0.0.1:9000/mcp")
            )

    async def test_stdio_disabled_by_default(self, db_session: FirestoreDB):
        with pytest.raises(CustomMCPError, match="disabled"):
            await custom_mcp_service.create_custom_mcp_server(
                db_session, "ws1", _mcp_create(transport="stdio", url=None, command="npx", args=["-y", "x"])
            )

    async def test_bearer_without_token_fails(self, db_session: FirestoreDB):
        with pytest.raises(CustomMCPError, match="token"):
            await custom_mcp_service.create_custom_mcp_server(
                db_session, "ws1", _mcp_create(auth_type="bearer", auth_token=None)
            )

    async def test_header_secret_ref_resolved_server_side(
        self, db_session: FirestoreDB, monkeypatch
    ):
        await secret_service.create_secret(
            db_session, "ws1", SecretCreate(name="MCP Key", slug="mcp_key", value="header-secret-1")
        )
        seen = {}

        class CapturingClient(FakeMCPClient):
            async def post(self, url, **kwargs):
                seen.update(kwargs.get("headers") or {})
                return await super().post(url, **kwargs)

        monkeypatch.setattr(httpx, "AsyncClient", CapturingClient)
        server, result = await custom_mcp_service.create_custom_mcp_server(
            db_session,
            "ws1",
            _mcp_create(auth_type="headers", headers={"X-Api-Key": "{{secrets.mcp_key}}"}),
        )
        assert result["success"] is True
        assert seen.get("X-Api-Key") == "header-secret-1"
        assert server["header_names"] == ["X-Api-Key"]

    async def test_verify_does_not_save(self, db_session: FirestoreDB, monkeypatch):
        monkeypatch.setattr(httpx, "AsyncClient", FakeMCPClient)
        result = await custom_mcp_service.verify_custom_mcp_server(
            db_session, "ws1", _mcp_create()
        )
        assert result["success"] is True
        assert len(result["tools"]) == 2
        assert await custom_mcp_service.list_custom_mcp_servers(db_session, "ws1") == []

    async def test_call_tool(self, db_session: FirestoreDB, monkeypatch):
        monkeypatch.setattr(httpx, "AsyncClient", FakeMCPClient)
        server, _ = await custom_mcp_service.create_custom_mcp_server(
            db_session, "ws1", _mcp_create()
        )
        out = await custom_mcp_service.call_custom_mcp_tool(
            db_session, "ws1", server["id"], "search", {"q": "cats"}
        )
        assert out["ok"] is True
        assert out["data"]["content"][0]["text"] == "tool-result"

    async def test_enabled_server_without_tools_isolates(
        self, db_session: FirestoreDB, monkeypatch
    ):
        # A server whose test failed at add time (unreachable host).
        class FailingClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, **kwargs):
                raise httpx.ConnectError("boom")

            async def post(self, url, **kwargs):
                raise httpx.ConnectError("boom")

        monkeypatch.setattr(httpx, "AsyncClient", FailingClient)
        server, result = await custom_mcp_service.create_custom_mcp_server(
            db_session, "ws1", _mcp_create()
        )
        assert result["success"] is False
        assert "Could not reach" in result["message"]
        assert server["last_error"]
        # Phase 2 (T-10): a dead server no longer fails every agent.
        # Its tools are skipped and it lands in `unavailable` naming
        # the server; the loud failure stays at add time, above.
        tools, unavailable = await custom_mcp_service.list_enabled_mcp_tools(
            db_session, "ws1"
        )
        assert tools == []
        assert len(unavailable) == 1
        assert unavailable[0]["server_name"] == "Fake Search"
        assert unavailable[0]["server_id"] == server["id"]

    async def test_disable_stops_tool_loading(self, db_session: FirestoreDB, monkeypatch):
        monkeypatch.setattr(httpx, "AsyncClient", FakeMCPClient)
        server, _ = await custom_mcp_service.create_custom_mcp_server(
            db_session, "ws1", _mcp_create()
        )
        tools, _unavailable = await custom_mcp_service.list_enabled_mcp_tools(db_session, "ws1")
        assert len(tools) == 2
        await custom_mcp_service.set_custom_mcp_server_enabled(
            db_session, await custom_mcp_service.get_custom_mcp_server(db_session, server["id"]), False
        )
        tools, _unavailable = await custom_mcp_service.list_enabled_mcp_tools(db_session, "ws1")
        assert tools == []

    async def test_per_server_timeout_used(self, db_session: FirestoreDB, monkeypatch):
        seen = {}

        class TimeoutCapturingClient(FakeMCPClient):
            def __init__(self, *args, **kwargs):
                seen["timeout"] = kwargs.get("timeout")
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(httpx, "AsyncClient", TimeoutCapturingClient)
        await custom_mcp_service.create_custom_mcp_server(
            db_session, "ws1", _mcp_create(timeout_seconds=42)
        )
        assert seen["timeout"] == 42


# ─── API surface ───────────────────────────────────────────


class TestBYOKApi:
    async def test_custom_provider_requires_fields(self, client, auth_headers):
        resp = await client.put(
            "/api/v1/mcp/providers/custom",
            json={"provider": "custom", "api_key": "k"},
            headers=auth_headers,
        )
        assert resp.status_code == 400
        assert "base URL" in resp.json()["detail"]

    async def test_custom_provider_save_returns_hint_not_key(
        self, client, auth_headers
    ):
        resp = await client.put(
            "/api/v1/mcp/providers/custom",
            json={
                "provider": "custom",
                "api_key": "test-key-123",
                "base_url": PUBLIC_URL,
                "default_model": "my-model",
                "display_name": "My Box",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["display_name"] == "My Box"
        assert data["key_hint"] == "te***23"
        assert "test-key-123" not in str(data)
        assert "encrypted_api_key" not in str(data)

    async def test_fetch_models_endpoint(self, client, auth_headers, monkeypatch):
        monkeypatch.setattr(httpx, "AsyncClient", FakeModelsClient)
        resp = await client.post(
            "/api/v1/mcp/providers/custom/fetch-models",
            json={"base_url": PUBLIC_URL, "api_key": "test-key-123"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["models"] == ["my-model", "my-model-2"]

    async def test_workspace_custom_override(
        self, client, auth_headers, test_workspace
    ):
        ws = test_workspace["id"]
        resp = await client.put(
            f"/api/v1/workspaces/{ws}/providers/custom",
            json={
                "provider": "custom",
                "api_key": "ws-key-789",
                "base_url": PUBLIC_URL,
                "default_model": "ws-model",
                "display_name": "WS Box",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["display_name"] == "WS Box"
        assert resp.json()["key_hint"] == "ws***89"

    async def test_mcp_server_crud_and_verify(
        self, client, auth_headers, test_workspace, monkeypatch
    ):
        monkeypatch.setattr(httpx, "AsyncClient", FakeMCPClient)
        ws = test_workspace["id"]

        # Verify first: handshake + tool discovery, nothing saved.
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/mcp-servers/verify",
            json={"name": "Fake Search", "url": MCP_URL, "transport": "streamable-http", "auth_type": "none"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["success"] is True
        assert len(resp.json()["tools"]) == 2
        resp = await client.get(f"/api/v1/workspaces/{ws}/mcp-servers", headers=auth_headers)
        assert resp.json() == []

        # Save: tested at add time, tools stored.
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/mcp-servers",
            json={"name": "Fake Search", "url": MCP_URL, "transport": "streamable-http", "auth_type": "none"},
            headers=auth_headers,
        )
        assert resp.status_code == 201
        assert resp.json()["tool_count"] == 2
        assert "encrypted_auth_token" not in resp.text
        server_id = resp.json()["id"]

        # Disable, then delete.
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/mcp-servers/{server_id}/disable",
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["enabled"] is False
        resp = await client.delete(
            f"/api/v1/workspaces/{ws}/mcp-servers/{server_id}",
            headers=auth_headers,
        )
        assert resp.status_code == 204

    async def test_instance_mcp_routes_need_superuser(
        self, client, auth_headers
    ):
        resp = await client.get("/api/v1/mcp/servers", headers=auth_headers)
        assert resp.status_code == 403

    async def test_mcp_server_private_url_rejected(
        self, client, auth_headers, test_workspace
    ):
        ws = test_workspace["id"]
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/mcp-servers",
            json={"name": "Local", "url": "http://127.0.0.1:9000/mcp", "transport": "streamable-http", "auth_type": "none"},
            headers=auth_headers,
        )
        assert resp.status_code == 400
