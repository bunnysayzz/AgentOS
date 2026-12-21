"""T16 (G28, G29): tool secrets.

G28: a registered tool's ``auth_config`` is Fernet-encrypted at rest,
with the same key and helpers the custom-MCP path uses. Plain legacy
rows are re-encrypted on first read. G29: secret refs are validated
at bind time, so binding a tool whose secret is already gone is a
400 naming the secret, while a run with a deleted secret still fails
gracefully at run time instead of crashing.
"""

import json

import httpx
import pytest

from app.core.collections import TOOLS
from app.core.db import FirestoreDB, stamp
from app.core.enums import ToolAuthType, ToolType
from app.schemas.agent import AgentCreate, AgentUpdate
from app.schemas.secret import SecretCreate
from app.schemas.tool import ToolCreate, ToolUpdate
from app.schemas.workspace import WorkspaceCreate
from app.services import (
    agent_service,
    execution_engine,
    secret_service,
    tool_service,
    workspace_service,
)
from app.services.tool_service import ToolError

# Obviously fake, never a real credential.
FAKE_TOKEN = "test-secret-value"


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="T16 WS", description="tool secrets tests"),
        owner=test_user,
    )


def _tool_create(**overrides):
    data = {
        "name": "Secret Tool",
        "slug": "secret-tool",
        "description": "Tool with a secret in its auth config.",
        "tool_type": ToolType.HTTP,
        "source": "https://api.example.com",
        "schema_definition": {
            "type": "object",
            "properties": {"word": {"type": "string"}},
            "required": ["word"],
        },
        "parameters": {
            "url_template": "/echo/{word}",
            "method": "GET",
            "headers": {"X-Tenant": "acme"},
            "timeout_seconds": 30,
        },
        "auth_type": ToolAuthType.BEARER,
        "auth_config": {"token": FAKE_TOKEN},
    }
    data.update(overrides)
    return ToolCreate(**data)


class _FakeHTTPResp:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text or ""

    def json(self):
        if self._payload is None:
            raise ValueError("no JSON body")
        return self._payload


class FakeHTTPClient:
    calls: list = []

    def __init__(self, *args, **kwargs):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def request(self, method, url, **kwargs):
        self.calls.append({
            "method": method,
            "url": url,
            "headers": dict(kwargs.get("headers") or {}),
            "json": kwargs.get("json"),
            "params": kwargs.get("params"),
        })
        FakeHTTPClient.calls.append(self.calls[-1])
        return _FakeHTTPResp(200, {"echo": url, "method": method})

    async def get(self, url, **kwargs):
        return await self.request("GET", url, **kwargs)

    async def post(self, url, **kwargs):
        return await self.request("POST", url, **kwargs)


@pytest.fixture(autouse=True)
def _reset_fake_calls():
    FakeHTTPClient.calls = []


def _raw_row(db_session, tool_id):
    """The stored row exactly as the store holds it."""
    return db_session.get(TOOLS, str(tool_id))


# ─── G28: auth_config encrypted at rest ─────────────────────────────


class TestAuthConfigEncryptedAtRest:
    async def test_create_stores_no_plaintext_secret(self, db_session, ws):
        tool = await tool_service.create_tool(
            db_session, _tool_create(), workspace_id=ws["id"]
        )
        raw = _raw_row(db_session, tool["id"])
        assert FAKE_TOKEN not in json.dumps(raw)
        assert raw.get("encrypted_auth_config")
        assert raw.get("auth_config") is None

    async def test_read_back_decrypts_for_use(self, db_session, ws):
        tool = await tool_service.create_tool(
            db_session, _tool_create(), workspace_id=ws["id"]
        )
        back = await tool_service.get_tool_by_id(db_session, tool["id"])
        assert back["auth_config"] == {"token": FAKE_TOKEN}
        rows, _ = await tool_service.list_workspace_tools(db_session, ws["id"])
        listed = next(r for r in rows if str(r["id"]) == str(tool["id"]))
        assert listed["auth_config"] == {"token": FAKE_TOKEN}
        by_slug = await tool_service.get_tool_by_slug(db_session, "secret-tool")
        assert by_slug["auth_config"] == {"token": FAKE_TOKEN}

    async def test_update_reencrypts_auth_config(self, db_session, ws):
        tool = await tool_service.create_tool(
            db_session, _tool_create(), workspace_id=ws["id"]
        )
        await tool_service.update_tool(
            db_session, tool, ToolUpdate(auth_config={"token": "test-secret-value-2"})
        )
        raw = _raw_row(db_session, tool["id"])
        assert "test-secret-value-2" not in json.dumps(raw)
        assert raw.get("encrypted_auth_config")
        back = await tool_service.get_tool_by_id(db_session, tool["id"])
        assert back["auth_config"] == {"token": "test-secret-value-2"}

    async def test_plain_legacy_row_reencrypted_on_first_read(self, db_session, ws):
        legacy = stamp({
            "workspace_id": str(ws["id"]),
            "name": "Legacy Tool",
            "slug": "legacy-tool",
            "description": "Written before T16, plain auth_config.",
            "tool_type": "http",
            "source": "https://api.example.com",
            "schema_definition": None,
            "parameters": {"url_template": "/echo", "method": "GET"},
            "retry_config": None,
            "auth_type": "bearer",
            "auth_config": {"token": FAKE_TOKEN},
            "is_public": False,
            "is_active": True,
            "version": 1,
            "tags": None,
        })
        db_session.add(TOOLS, legacy)
        assert FAKE_TOKEN in json.dumps(_raw_row(db_session, legacy["id"]))

        back = await tool_service.get_tool_by_id(db_session, legacy["id"])
        assert back["auth_config"] == {"token": FAKE_TOKEN}

        raw = _raw_row(db_session, legacy["id"])
        assert FAKE_TOKEN not in json.dumps(raw)
        assert raw.get("encrypted_auth_config")
        assert raw.get("auth_config") is None

        # A second read still decrypts fine after the migration.
        again = await tool_service.get_tool_by_id(db_session, legacy["id"])
        assert again["auth_config"] == {"token": FAKE_TOKEN}

    async def test_api_read_never_returns_auth_config(
        self, client, auth_headers, test_workspace
    ):
        created = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/tools",
                json={
                    "name": "Secret Tool",
                    "slug": "secret-tool",
                    "tool_type": "http",
                    "source": "https://api.example.com",
                    "auth_type": "bearer",
                    "auth_config": {"token": FAKE_TOKEN},
                },
                headers=auth_headers,
            )
        ).json()
        assert "auth_config" not in created
        assert created["has_auth_config"] is True
        assert FAKE_TOKEN not in str(created)
        fetched = await client.get(
            f"/api/v1/tools/{created['id']}", headers=auth_headers
        )
        assert fetched.status_code == 200
        assert "auth_config" not in fetched.json()
        assert fetched.json()["has_auth_config"] is True
        assert FAKE_TOKEN not in fetched.text


# ─── G29: secret refs validated at bind time ────────────────────────


class TestBindTimeSecretValidation:
    async def test_create_missing_ref_in_parameters_400(self, db_session, ws):
        with pytest.raises(ToolError) as exc:
            await tool_service.create_tool(
                db_session,
                _tool_create(parameters={
                    "url_template": "/echo/{{secrets.gone_secret}}/{word}",
                    "method": "GET",
                }),
                workspace_id=ws["id"],
            )
        assert exc.value.status_code == 400
        assert "gone_secret" in exc.value.message

    async def test_create_missing_ref_in_headers_400(self, db_session, ws):
        with pytest.raises(ToolError) as exc:
            await tool_service.create_tool(
                db_session,
                _tool_create(parameters={
                    "url_template": "/echo/{word}",
                    "method": "GET",
                    "headers": {"X-Key": "{{secrets.gone_secret}}"},
                }),
                workspace_id=ws["id"],
            )
        assert exc.value.status_code == 400
        assert "gone_secret" in exc.value.message

    async def test_create_missing_ref_in_auth_config_400(self, db_session, ws):
        with pytest.raises(ToolError) as exc:
            await tool_service.create_tool(
                db_session,
                _tool_create(auth_config={"token": "{{secrets.gone_secret}}"}),
                workspace_id=ws["id"],
            )
        assert exc.value.status_code == 400
        assert "gone_secret" in exc.value.message

    async def test_create_missing_ref_400_via_api(
        self, client, auth_headers, test_workspace
    ):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/tools",
            json={
                "name": "Bad Ref Tool",
                "tool_type": "http",
                "source": "https://api.example.com",
                "auth_type": "bearer",
                "auth_config": {"token": "{{secrets.gone_secret}}"},
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400
        assert "gone_secret" in resp.json()["detail"]

    async def test_create_with_existing_secret_ref_succeeds(self, db_session, ws):
        await secret_service.create_secret(
            db_session, str(ws["id"]),
            SecretCreate(name="API Key", slug="my_api_key", value="test-secret-value"),
        )
        tool = await tool_service.create_tool(
            db_session,
            _tool_create(auth_config={"token": "{{secrets.my_api_key}}"}),
            workspace_id=ws["id"],
        )
        assert tool["auth_config"] == {"token": "{{secrets.my_api_key}}"}

    async def test_update_missing_ref_400(self, db_session, ws):
        tool = await tool_service.create_tool(
            db_session, _tool_create(), workspace_id=ws["id"]
        )
        with pytest.raises(ToolError) as exc:
            await tool_service.update_tool(
                db_session, tool,
                ToolUpdate(auth_config={"token": "{{secrets.gone_secret}}"}),
            )
        assert exc.value.status_code == 400
        assert "gone_secret" in exc.value.message

    async def test_update_missing_ref_400_via_api(
        self, client, auth_headers, test_workspace
    ):
        tool = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/tools",
                json={
                    "name": "Secret Tool",
                    "tool_type": "http",
                    "source": "https://api.example.com",
                },
                headers=auth_headers,
            )
        ).json()
        resp = await client.patch(
            f"/api/v1/tools/{tool['id']}",
            json={"parameters": {"headers": {"X-Key": "{{secrets.gone_secret}}"}}},
            headers=auth_headers,
        )
        assert resp.status_code == 400
        assert "gone_secret" in resp.json()["detail"]


class TestAgentBindSecretValidation:
    async def _tool_with_secret_ref(self, db_session, ws):
        await secret_service.create_secret(
            db_session, str(ws["id"]),
            SecretCreate(name="API Key", slug="my_api_key", value="test-secret-value"),
        )
        tool = await tool_service.create_tool(
            db_session,
            _tool_create(auth_config={"token": "{{secrets.my_api_key}}"}),
            workspace_id=ws["id"],
        )
        secret = next(
            r for r in db_session.query(secret_service.SECRETS, "workspace_id", str(ws["id"]))
            if r.get("slug") == "my_api_key"
        )
        await secret_service.delete_secret(db_session, secret)
        return tool

    async def test_agent_create_bind_missing_secret_400(self, db_session, ws):
        tool = await self._tool_with_secret_ref(db_session, ws)
        with pytest.raises(agent_service.AgentError) as exc:
            await agent_service.create_agent(
                db_session, ws["id"],
                AgentCreate(
                    name="Bound Agent",
                    description="",
                    system_prompt="x",
                    model_provider="groq",
                    model_name="llama-3.3-70b-versatile",
                    tool_ids=[tool["id"]],
                ),
            )
        assert exc.value.status_code == 400
        assert "my_api_key" in exc.value.message

    async def test_agent_update_bind_missing_secret_400(self, db_session, ws):
        tool = await self._tool_with_secret_ref(db_session, ws)
        agent = await agent_service.create_agent(
            db_session, ws["id"],
            AgentCreate(
                name="Bound Agent",
                description="",
                system_prompt="x",
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
            ),
        )
        with pytest.raises(agent_service.AgentError) as exc:
            await agent_service.update_agent(
                db_session, agent, AgentUpdate(tool_ids=[tool["id"]])
            )
        assert exc.value.status_code == 400
        assert "my_api_key" in exc.value.message

    async def test_agent_bind_missing_secret_400_via_api(
        self, client, auth_headers, test_workspace
    ):
        ws_id = test_workspace["id"]
        await client.post(
            f"/api/v1/workspaces/{ws_id}/secrets",
            json={"name": "API Key", "slug": "my_api_key", "value": "test-secret-value"},
            headers=auth_headers,
        )
        tool = (
            await client.post(
                f"/api/v1/workspaces/{ws_id}/tools",
                json={
                    "name": "Secret Tool",
                    "tool_type": "http",
                    "source": "https://api.example.com",
                    "auth_type": "bearer",
                    "auth_config": {"token": "{{secrets.my_api_key}}"},
                },
                headers=auth_headers,
            )
        ).json()
        secrets = (
            await client.get(f"/api/v1/workspaces/{ws_id}/secrets", headers=auth_headers)
        ).json()
        secret_id = next(s["id"] for s in secrets if s["slug"] == "my_api_key")
        del_resp = await client.delete(
            f"/api/v1/workspaces/{ws_id}/secrets/{secret_id}", headers=auth_headers
        )
        assert del_resp.status_code in (200, 204)
        agent = (
            await client.post(
                f"/api/v1/workspaces/{ws_id}/agents",
                json={
                    "name": "Bound Agent",
                    "system_prompt": "x",
                    "model_provider": "groq",
                    "model_name": "llama-3.3-70b-versatile",
                },
                headers=auth_headers,
            )
        ).json()
        resp = await client.patch(
            f"/api/v1/workspaces/{ws_id}/agents/{agent['id']}",
            json={"tool_ids": [tool["id"]]},
            headers=auth_headers,
        )
        assert resp.status_code == 400
        assert "my_api_key" in resp.json()["detail"]


# ─── Run time: deleted secret still fails gracefully ────────────────


class TestRunTimeGracefulFailure:
    async def test_run_with_deleted_secret_fails_gracefully(
        self, db_session, ws, monkeypatch
    ):
        monkeypatch.setattr(httpx, "AsyncClient", FakeHTTPClient)
        await secret_service.create_secret(
            db_session, str(ws["id"]),
            SecretCreate(name="API Key", slug="my_api_key", value="test-secret-value"),
        )
        tool = await tool_service.create_tool(
            db_session,
            _tool_create(auth_config={"token": "{{secrets.my_api_key}}"}),
            workspace_id=ws["id"],
        )
        secret = next(
            r for r in db_session.query(secret_service.SECRETS, "workspace_id", str(ws["id"]))
            if r.get("slug") == "my_api_key"
        )
        await secret_service.delete_secret(db_session, secret)

        out, _attempts = await execution_engine.run_tool(
            db_session, tool, params={"word": "hi"}, workspace_id=str(ws["id"])
        )
        assert out["ok"] is False
        assert "my_api_key" in out["error"]
        assert FakeHTTPClient.calls == []
