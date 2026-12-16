"""Batch 4 backlog: click-to-map tokens, draft publish review,
RAG citation parse preview, connectors GraphQL.

API tests reuse the fake Firestore client; connector upstream HTTP
is mocked through the sdk transport seam. No network, no real keys.
"""

import json

import pytest
from httpx import AsyncClient

from app.core.collections import MEMBERS, RUNS
from app.core.db import stamp
from app.core.enums import AgentStatus
from app.schemas.agent import AgentCreate
from app.services import agent_runtime, agent_service
from app.services.connectors import sdk as connector_sdk
from app.services.execution_engine import _render_template
from tests.gateway_fake import record_ledger_row

TOKEN = "ghp_testtoken1234567890"


def _raw_response(content="ok"):
    return {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "message": {"role": "assistant", "content": content, "tool_calls": []},
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        "cost_usd": 0.0001,
    }


async def _add_member(db_session, workspace_id, user_id, role):
    db_session.add(MEMBERS, stamp({
        "workspace_id": str(workspace_id),
        "user_id": str(user_id),
        "role": role,
    }))


async def _create_agent(client, headers, workspace, **overrides):
    body = {
        "name": "Draft Agent",
        "description": "live description",
        "system_prompt": "You are live.",
        "model_provider": "groq",
        "model_name": "llama-3.3-70b-versatile",
    }
    body.update(overrides)
    resp = await client.post(
        f"/api/v1/workspaces/{workspace['id']}/agents/",
        json=body, headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# ─── Click-to-map tokens resolve in the real renderer ──────────────


class TestClickToMapTokens:
    def test_trigger_form_and_node_field_tokens(self):
        context = {
            "trigger": {"input": "hello", "form": {"email": "a@example.com"}},
            "node-1": {"response": "draft text", "score": 7},
        }
        out = _render_template(
            "Mail {{trigger.form.email}} score {{node-1.score}}: {{node-1.response}}",
            context, {"input": "hello"},
        )
        assert out == "Mail a@example.com score 7: draft text"

    def test_unknown_token_left_visible(self):
        out = _render_template("Hi {{nope.field}}", {}, {})
        assert out == "Hi {{nope.field}}"


# ─── Draft publish review ──────────────────────────────────────────


class TestAgentDraft:
    async def test_draft_does_not_touch_live_until_publish(
        self, client, auth_headers, test_workspace
    ):
        agent = await _create_agent(client, auth_headers, test_workspace)
        base = f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}"
        resp = await client.put(
            f"{base}/draft",
            json={"fields": {"system_prompt": "You are draft.\nBe brief.",
                             "name": "Renamed"}},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        review = resp.json()
        assert review["has_draft"] is True
        fields = {c["field"] for c in review["changes"]}
        assert fields == {"system_prompt", "name"}
        prompt_change = next(
            c for c in review["changes"] if c["field"] == "system_prompt"
        )
        assert prompt_change["line_diff"]

        live = (await client.get(base, headers=auth_headers)).json()
        assert live["name"] == "Draft Agent"
        assert live["system_prompt"] == "You are live."

        published = await client.post(f"{base}/draft/publish", headers=auth_headers)
        assert published.status_code == 200, published.text
        assert published.json()["name"] == "Renamed"
        assert published.json()["system_prompt"] == "You are draft.\nBe brief."
        after = (await client.get(f"{base}/draft", headers=auth_headers)).json()
        assert after["has_draft"] is False

    async def test_discard_and_unknown_field_and_no_draft_publish(
        self, client, auth_headers, test_workspace
    ):
        agent = await _create_agent(client, auth_headers, test_workspace)
        base = f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}"
        bad = await client.put(
            f"{base}/draft",
            json={"fields": {"status": "active", "workspace_id": "x"}},
            headers=auth_headers,
        )
        assert bad.status_code == 400
        missing = await client.post(f"{base}/draft/publish", headers=auth_headers)
        assert missing.status_code == 404
        await client.put(
            f"{base}/draft", json={"fields": {"name": "Nope"}},
            headers=auth_headers,
        )
        discarded = await client.delete(f"{base}/draft", headers=auth_headers)
        assert discarded.json() == {"discarded": True}
        live = (await client.get(base, headers=auth_headers)).json()
        assert live["name"] == "Draft Agent"

    async def test_viewer_cannot_draft(
        self, client, auth_headers, test_workspace, second_user, db_session
    ):
        agent = await _create_agent(client, auth_headers, test_workspace)
        await _add_member(
            db_session, test_workspace["id"], second_user["id"], "viewer"
        )
        base = f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}"
        resp = await client.put(
            f"{base}/draft", json={"fields": {"name": "Viewer edit"}},
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 403


class TestWorkflowAndPromptDraft:
    async def test_workflow_draft_publish(self, client, auth_headers, test_workspace):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/workflows/",
            json={"name": "Live Flow", "description": "live"},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        wf = resp.json()
        base = f"/api/v1/workspaces/{test_workspace['id']}/workflows/{wf['id']}"
        saved = await client.put(
            f"{base}/draft",
            json={"fields": {"name": "Draft Flow", "description": "draft"}},
            headers=auth_headers,
        )
        assert saved.status_code == 200, saved.text
        live = (await client.get(base, headers=auth_headers)).json()
        assert live["name"] == "Live Flow"
        published = await client.post(f"{base}/draft/publish", headers=auth_headers)
        assert published.status_code == 200, published.text
        assert published.json()["name"] == "Draft Flow"

    async def test_prompt_draft_publishes_as_next_version(
        self, client, auth_headers, test_workspace
    ):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/prompts",
            json={"name": "Greeting", "initial_content": "Hello {{name}}"},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        prompt = resp.json()
        assert prompt["current_version"] == 1
        saved = await client.put(
            f"/api/v1/prompts/{prompt['id']}/draft",
            json={"fields": {"content": "Hi {{name}}, welcome",
                             "commit_message": "friendlier"}},
            headers=auth_headers,
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["changes"][0]["field"] == "content"
        current = await client.get(
            f"/api/v1/prompts/{prompt['id']}/versions/1", headers=auth_headers
        )
        assert current.json()["content"] == "Hello {{name}}"
        published = await client.post(
            f"/api/v1/prompts/{prompt['id']}/draft/publish", headers=auth_headers
        )
        assert published.status_code == 200, published.text
        assert published.json()["current_version"] == 2
        v2 = await client.get(
            f"/api/v1/prompts/{prompt['id']}/versions/2", headers=auth_headers
        )
        assert v2.json()["content"] == "Hi {{name}}, welcome"
        assert v2.json()["commit_message"] == "friendlier"


# ─── Knowledge: parse preview, ingest, citations ───────────────────

DOC = (
    "# Refund policy\n\n"
    "Refunds are issued within 14 days of approval.\n\n"
    "# Shipping\n\n"
    "Orders ship in two business days by courier.\n"
)


class TestKnowledge:
    async def test_preview_stores_nothing_then_ingest_and_search_cites(
        self, client, auth_headers, test_workspace
    ):
        base = f"/api/v1/workspaces/{test_workspace['id']}/knowledge"
        preview = await client.post(
            f"{base}/parse-preview",
            json={"name": "policy.md", "content": DOC},
            headers=auth_headers,
        )
        assert preview.status_code == 200, preview.text
        body = preview.json()
        assert body["chunk_count"] >= 2
        assert body["chunks"][0]["heading"] == "Refund policy"
        assert body["chunks"][0]["char_start"] == 0
        docs = (await client.get(f"{base}/documents", headers=auth_headers)).json()
        assert docs["documents"] == []

        ingested = await client.post(
            f"{base}/documents",
            json={"name": "policy.md", "content": DOC},
            headers=auth_headers,
        )
        assert ingested.status_code == 201, ingested.text
        doc_id = ingested.json()["id"]
        assert ingested.json()["chunk_count"] == body["chunk_count"]

        found = await client.get(
            f"{base}/search", params={"q": "refund days"}, headers=auth_headers
        )
        assert found.status_code == 200, found.text
        citations = found.json()["citations"]
        assert found.json()["sufficient"] is True
        assert citations[0]["n"] == 1
        assert citations[0]["document_name"] == "policy.md"
        assert "14 days" in citations[0]["excerpt"]

        missing = await client.get(
            f"{base}/search", params={"q": "quantum bananas"},
            headers=auth_headers,
        )
        assert missing.json() == {
            "query": "quantum bananas", "citations": [], "sufficient": False,
        }

        deleted = await client.delete(
            f"{base}/documents/{doc_id}", headers=auth_headers
        )
        assert deleted.status_code == 200
        after = await client.get(
            f"{base}/search", params={"q": "refund"}, headers=auth_headers
        )
        assert after.json()["citations"] == []

    async def test_empty_and_binary_rejected_and_workspace_isolation(
        self, client, auth_headers, test_workspace, second_user
    ):
        base = f"/api/v1/workspaces/{test_workspace['id']}/knowledge"
        empty = await client.post(
            f"{base}/parse-preview",
            json={"name": "x.txt", "content": "   "}, headers=auth_headers,
        )
        assert empty.status_code == 400
        binary = await client.post(
            f"{base}/documents",
            json={"name": "x.bin", "content": "abc\x00def"},
            headers=auth_headers,
        )
        assert binary.status_code == 400
        await client.post(
            f"{base}/documents",
            json={"name": "policy.md", "content": DOC}, headers=auth_headers,
        )
        other_ws = await client.post(
            "/api/v1/workspaces/", json={"name": "Other"},
            headers=second_user["auth_headers"],
        )
        other = await client.get(
            f"/api/v1/workspaces/{other_ws.json()['id']}/knowledge/search",
            params={"q": "refund"}, headers=second_user["auth_headers"],
        )
        assert other.json()["citations"] == []

    async def test_agent_run_injects_numbered_citations(
        self, client, auth_headers, test_workspace, db_session, test_user,
        monkeypatch,
    ):
        base = f"/api/v1/workspaces/{test_workspace['id']}/knowledge"
        await client.post(
            f"{base}/documents",
            json={"name": "policy.md", "content": DOC}, headers=auth_headers,
        )
        agent = await agent_service.create_agent(
            db_session, test_workspace["id"],
            AgentCreate(
                name="Knowledge Agent", system_prompt="Answer briefly.",
                model_provider="groq", model_name="llama-3.3-70b-versatile",
                config={"knowledge_enabled": True},
            ),
        )
        agent["status"] = AgentStatus.ACTIVE.value
        db_session.set(agent_service.AGENTS, agent["id"], agent)
        calls = []

        async def fake_raw(db, request, **kwargs):
            calls.append([m.model_dump() for m in request.messages])
            resp = _raw_response("Refunds land in 14 days [1].")
            record_ledger_row(db, request, resp, kwargs)
            return resp

        async def fake_plain(db, request, **kwargs):
            calls.append([m.model_dump() for m in request.messages])
            from datetime import datetime, timezone

            from app.core.enums import LLMProvider
            from app.schemas.mcp import ChatCompletionResponse

            return ChatCompletionResponse(
                id="chatcmpl-fake",
                model=request.model,
                provider=LLMProvider.GROQ,
                choices=[{
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "Refunds land in 14 days [1].",
                    },
                    "finish_reason": "stop",
                }],
                usage={
                    "prompt_tokens": 10, "completion_tokens": 5,
                    "total_tokens": 15,
                },
                cost_usd=0.0001,
                created=datetime.now(timezone.utc),
            )

        monkeypatch.setattr(
            agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw
        )
        monkeypatch.setattr(
            agent_runtime.mcp_service, "route_chat_completion", fake_plain
        )
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}/runs",
            json={"input": "How fast are refunds?", "mode": "sync"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert calls, resp.text
        system_text = "\n".join(
            str(m.get("content") or "") for m in calls[0]
            if m.get("role") == "system"
        )
        assert "[1] policy.md" in system_text
        assert "Cite every claim" in system_text
        run = db_session.get(RUNS, resp.json()["run_id"])
        assert run["citations"][0]["document_name"] == "policy.md"


# ─── Connectors GraphQL ────────────────────────────────────────────


class _FakeResponse:
    def __init__(self, status_code=200, json_data=None):
        self.status_code = status_code
        self.headers = {}
        self.text = json.dumps(json_data or {})

    def json(self):
        return json.loads(self.text)


@pytest.fixture
def upstream(monkeypatch):
    calls = []

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def request(self, method, url, headers=None, params=None,
                          json=None, data=None):
            calls.append({"method": method, "url": url, "json": json})
            from urllib.parse import urlparse

            host = urlparse(url).hostname
            if host == "api.github.com" and method == "GET":
                return _FakeResponse(200, [{"name": "repo-one"}])
            if host == "api.github.com" and method == "POST":
                return _FakeResponse(201, {"number": 42, "title": (json or {}).get("title")})
            return _FakeResponse(404, {"message": "no fake route"})

    monkeypatch.setattr(
        connector_sdk, "_async_client_factory",
        lambda *a, **k: FakeAsyncClient()
    )
    return calls


async def _gql(client, query, headers, variables=None):
    body = {"query": query}
    if variables is not None:
        body["variables"] = variables
    resp = await client.post("/graphql", json=body, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _connect_github(client, headers, workspace):
    resp = await client.post(
        f"/api/v1/workspaces/{workspace['id']}/connectors/github/connect",
        json={"credentials": {"token": TOKEN}}, headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _api_key_headers(client, headers, scopes):
    resp = await client.post(
        "/api/v1/api-keys/", json={"name": "Batch4", "scopes": scopes},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return {"X-API-Key": resp.json()["full_key"]}


class TestConnectorsGraphQL:
    async def test_list_and_read_action_no_secrets(
        self, client, auth_headers, test_workspace, upstream
    ):
        connection = await _connect_github(client, auth_headers, test_workspace)
        key_headers = await _api_key_headers(
            client, auth_headers, ["read", "write"]
        )
        listed = await _gql(
            client,
            "query($ws: ID!) { connectors(workspaceId: $ws) "
            "{ id connected actions { name write } connections { id status } } }",
            key_headers, {"ws": test_workspace["id"]},
        )
        assert "errors" not in listed, listed
        github = next(
            c for c in listed["data"]["connectors"] if c["id"] == "github"
        )
        assert github["connected"] is True
        assert github["connections"][0]["id"] == connection["id"]
        assert TOKEN not in json.dumps(listed)

        ran = await _gql(
            client,
            "mutation($ws: ID!, $conn: ID!) { invokeConnectorAction("
            "workspaceId: $ws, connectionId: $conn, actionName: \"list_repos\") "
            "{ ok status result approvalId } }",
            key_headers,
            {"ws": test_workspace["id"], "conn": connection["id"]},
        )
        assert "errors" not in ran, ran
        result = ran["data"]["invokeConnectorAction"]
        assert result["ok"] is True, result
        assert result["status"] == "completed"
        assert TOKEN not in json.dumps(ran)

    async def test_write_parks_for_approval_and_four_eyes(
        self, client, auth_headers, test_workspace, second_user, db_session,
        upstream,
    ):
        connection = await _connect_github(client, auth_headers, test_workspace)
        await _add_member(
            db_session, test_workspace["id"], second_user["id"], "member"
        )
        key_headers = await _api_key_headers(
            client, auth_headers, ["read", "write"]
        )
        parked = await _gql(
            client,
            "mutation($ws: ID!, $conn: ID!, $params: JSON) { "
            "invokeConnectorAction(workspaceId: $ws, connectionId: $conn, "
            "actionName: \"create_issue\", params: $params) "
            "{ ok status approvalId detail } }",
            key_headers,
            {
                "ws": test_workspace["id"],
                "conn": connection["id"],
                "params": {"owner": "o", "repo": "r", "title": "Bug"},
            },
        )
        assert "errors" not in parked, parked
        result = parked["data"]["invokeConnectorAction"]
        assert result["status"] == "approval_required"
        assert result["ok"] is False
        approval_id = result["approvalId"]
        assert not any(c["method"] == "POST" for c in upstream)

        # Requester cannot approve their own write.
        base = f"/api/v1/workspaces/{test_workspace['id']}/connectors"
        self_approve = await client.post(
            f"{base}/approvals/{approval_id}/approve", headers=auth_headers
        )
        assert self_approve.status_code == 403

        approved = await client.post(
            f"{base}/approvals/{approval_id}/approve",
            headers=second_user["auth_headers"],
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "completed", approved.text
        assert approved.json()["result"]["result"]["number"] == 42

        polled = await _gql(
            client,
            "query($ws: ID!, $id: ID!) { connectorApproval("
            "workspaceId: $ws, approvalId: $id) { status actionName } }",
            key_headers, {"ws": test_workspace["id"], "id": approval_id},
        )
        assert polled["data"]["connectorApproval"]["status"] == "completed"

    async def test_read_scope_key_and_viewer_cannot_invoke(
        self, client, auth_headers, test_workspace, second_user, db_session,
        upstream,
    ):
        connection = await _connect_github(client, auth_headers, test_workspace)
        read_key = await _api_key_headers(client, auth_headers, ["read"])
        denied = await _gql(
            client,
            "mutation($ws: ID!, $conn: ID!) { invokeConnectorAction("
            "workspaceId: $ws, connectionId: $conn, actionName: \"list_repos\") "
            "{ ok status } }",
            read_key, {"ws": test_workspace["id"], "conn": connection["id"]},
        )
        assert denied.get("errors"), denied

        await _add_member(
            db_session, test_workspace["id"], second_user["id"], "viewer"
        )
        viewer_denied = await _gql(
            client,
            "mutation($ws: ID!, $conn: ID!) { invokeConnectorAction("
            "workspaceId: $ws, connectionId: $conn, actionName: \"list_repos\") "
            "{ ok status } }",
            second_user["auth_headers"],
            {"ws": test_workspace["id"], "conn": connection["id"]},
        )
        assert viewer_denied.get("errors"), viewer_denied

    async def test_cross_workspace_connection_not_found(
        self, client, auth_headers, test_workspace, second_user, upstream
    ):
        connection = await _connect_github(client, auth_headers, test_workspace)
        other_ws = await client.post(
            "/api/v1/workspaces/", json={"name": "Other"},
            headers=second_user["auth_headers"],
        )
        denied = await _gql(
            client,
            "mutation($ws: ID!, $conn: ID!) { invokeConnectorAction("
            "workspaceId: $ws, connectionId: $conn, actionName: \"list_repos\") "
            "{ ok status } }",
            second_user["auth_headers"],
            {"ws": other_ws.json()["id"], "conn": connection["id"]},
        )
        assert denied.get("errors"), denied
        assert "not found" in denied["errors"][0]["message"].lower()
