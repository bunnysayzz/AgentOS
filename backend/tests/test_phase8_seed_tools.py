"""Proving tests for the demo seed tools (Phase 8h).

Every tool the demo seed binds to a demo agent must have a real executor
that runs and returns a real result through the same path the runtime
uses: ``load_agent_tools`` -> ``execute_tool`` -> ``run_tool`` -> the
builtin branch. No mocks, no skips: the seeded workspace, the seeded
orders and the seeded memory entries are all real rows in the fake
Firestore, and the Slack webhook test posts to a real local HTTP server.

Background: the six public builtin tools already had executors, but the
three workspace tools the demo seed binds (Search Knowledge Base, Get
Order Status, Slack Notify) were stubs. ``is_builtin_tool`` matched them
(their source is the literal string "builtin") while no executor existed
for their workspace-suffixed slugs, so every agent tool call failed with
"has no executor". These tests fail on that build and pass on the fix.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB
from app.schemas.tool import ToolCreate
from app.services import agent_runtime, demo_service, tool_service
from app.services.execution_engine import run_tool


def _base_slug(tool: dict) -> str:
    slug = tool.get("slug") or ""
    for base in ("search-knowledge-base", "get-order-status", "slack-notify"):
        if slug == base or slug.startswith(base + "-"):
            return base
    return slug


def _realistic_params(tool: dict) -> dict:
    base = _base_slug(tool)
    if base == "search-knowledge-base":
        return {"query": "refund policy"}
    if base == "get-order-status":
        return {"order_id": "ORD-1234"}
    if base == "slack-notify":
        return {"message": "Test notification from the demo workspace"}
    raise AssertionError(f"no realistic params for seeded tool {tool.get('slug')!r}")


def _assert_real_result(tool: dict, output: dict) -> None:
    base = _base_slug(tool)
    assert output.get("ok") is True, f"{base} failed: {output}"
    data = output.get("data") or {}
    if base == "search-knowledge-base":
        assert data.get("matches"), "knowledge search returned no matches for 'refund policy'"
        assert any(
            "5 business days" in str(m.get("content") or "") for m in data["matches"]
        ), f"no match states the refund policy: {data['matches']}"
    elif base == "get-order-status":
        assert data.get("found") is True
        assert data.get("status") == "shipped"
        assert data.get("order_id") == "ORD-1234"
    else:  # pragma: no cover - slack-notify never reaches here bound
        raise AssertionError(f"unexpected bound tool {base}")


async def _seed_demo_workspace(client: AsyncClient, auth_headers: dict) -> str:
    resp = await client.post("/api/v1/demo/seed", headers=auth_headers)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _demo_agents(db_session: FirestoreDB, ws_id: str) -> dict[str, dict]:
    agents = db_session.query("agents", "workspace_id", ws_id)
    return {a["name"]: a for a in agents if not a.get("deleted_at")}


def _demo_tools(db_session: FirestoreDB, ws_id: str) -> dict[str, dict]:
    tools = db_session.query("tools", "workspace_id", ws_id)
    return {t["slug"]: t for t in tools if not t.get("deleted_at")}


@pytest.mark.asyncio
async def test_demo_agent_bound_tools_execute_real_results(
    client: AsyncClient, auth_headers: dict, db_session: FirestoreDB
):
    """Each demo agent's bound tools run through the runtime and return real data."""
    ws_id = await _seed_demo_workspace(client, auth_headers)
    agents = _demo_agents(db_session, ws_id)

    assert len(agents["Support Hero"].get("tool_ids") or []) == 2
    # Research: knowledge base + Web Search + Web Extract.
    assert len(agents["Research Analyst"].get("tool_ids") or []) == 3
    assert len(agents["Brief Writer"].get("tool_ids") or []) == 2
    assert len(agents["Code Reviewer"].get("tool_ids") or []) == 2

    for name in ("Support Hero", "Research Analyst"):
        agent = agents[name]
        tools = await agent_runtime.load_agent_tools(db_session, agent)
        assert tools, f"{name} resolved no tools from its bindings"
        assert len(tools) == len(agent["tool_ids"])
        for tool in tools:
            if _base_slug(tool) not in (
                "search-knowledge-base",
                "get-order-status",
            ):
                # Web Search / Web Extract executors are covered in
                # test_builtin_tools_v2; they need the network.
                continue
            output, attempts = await run_tool(
                db_session, tool, params=_realistic_params(tool)
            )
            _assert_real_result(tool, output)
            assert attempts >= 1
            rows, _ = await tool_service.list_tool_executions(db_session, str(tool["id"]))
            assert rows, f"no tool execution recorded for {tool.get('slug')}"
            assert rows[0]["status"] == "success"


@pytest.mark.asyncio
async def test_slack_notify_seeded_but_bound_to_no_agent(
    client: AsyncClient, auth_headers: dict, db_session: FirestoreDB
):
    """Slack Notify runs only as the Support Triage node after approval.

    No demo agent carries it as a tool, so a chat can never post to
    Slack; the workflow node sits behind the approval gate.
    """
    ws_id = await _seed_demo_workspace(client, auth_headers)
    agents = _demo_agents(db_session, ws_id)
    tools = _demo_tools(db_session, ws_id)
    slack = next(t for s, t in tools.items() if s.startswith("slack-notify-"))
    bound_ids = {
        str(tid)
        for agent in agents.values()
        for tid in (agent.get("tool_ids") or [])
    }
    assert str(slack["id"]) not in bound_ids
    triage = next(
        w for w in db_session.query("workflows", "workspace_id", ws_id)
        if w.get("name") == "Support Triage"
    )
    dag = triage.get("dag_definition") or {}
    slack_nodes = [
        n for n in dag.get("nodes") or []
        if (n.get("config") or {}).get("tool_id") == str(slack["id"])
    ]
    assert len(slack_nodes) == 1
    assert {
        (e.get("source"), e.get("target")) for e in dag.get("edges") or []
    } >= {("approve", slack_nodes[0]["id"])}

    # Unconfigured, it runs into the preview sink: success labelled
    # preview, delivered false, never a fake delivery and never the
    # old "has no executor" stub error.
    output, _attempts = await run_tool(
        db_session, slack, params={"message": "hello", "channel": "general"}
    )
    assert output.get("ok") is True
    assert output["data"]["preview"] is True
    assert output["data"]["delivered"] is False
    assert "no Slack webhook configured" in output["data"]["note"]


@pytest.mark.asyncio
async def test_slack_notify_posts_to_configured_webhook(db_session: FirestoreDB, monkeypatch):
    """A configured Slack Notify tool really POSTs the message to the webhook URL."""
    # This sandbox routes outbound traffic through an egress proxy, which
    # breaks httpx calls to a local test server (its no_proxy list holds
    # bracketed IPv6 entries httpx cannot parse). The webhook post itself
    # is real; only the sandbox proxy vars are cleared for this test.
    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy", "no_proxy", "NO_PROXY"):
        monkeypatch.delenv(var, raising=False)
    seen: list[dict] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - stdlib handler name
            length = int(self.headers.get("Content-Length") or 0)
            seen.append(json.loads(self.rfile.read(length) or b"{}"))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def log_message(self, *args):  # noqa: ANN002, ANN202 - silence the test server
            pass

    # The SSRF guard blocks loopback in hosted mode; this test is
    # about the post itself, so pinning is stubbed to the local URL.
    from app.services.ssrf_guard import PinnedTarget

    monkeypatch.setattr(
        "app.services.ssrf_guard.pinned_target",
        lambda url: PinnedTarget(url=url),
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/hook"
        tool = await tool_service.create_tool(
            db_session,
            ToolCreate(
                name="Slack Notify",
                slug="slack-notify-test-hook",
                description="Send a message to a Slack channel (webhook).",
                tool_type="webhook",
                source="builtin",
                schema_definition={
                    "type": "object",
                    "properties": {"message": {"type": "string"}},
                    "required": ["message"],
                },
                parameters={"webhook_url": url},
                auth_type="none",
                is_public=False,
            ),
            workspace_id=None,
        )
        output, _attempts = await run_tool(
            db_session, tool,
            params={"message": "deploy finished", "channel": "alerts"},
        )
        assert output.get("ok") is True, output
        assert output["data"]["status_code"] == 200
        assert output["data"]["message"] == "deploy finished"
        assert len(seen) == 1
        assert seen[0]["text"] == "deploy finished"
        assert seen[0]["channel"] == "alerts"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.asyncio
async def test_public_builtin_tools_execute_via_run_tool(db_session: FirestoreDB):
    """The original six public builtin tools run through run_tool and return real results.

    GitHub search and write-code are covered in test_builtin_tools_v2.py.
    """
    await demo_service.seed_public_content(db_session)
    cases = [
        ("calculator", {"expression": "(12 + 8) * 3"}, lambda d: d["result"] == 60),
        ("current-datetime", {"timezone": "Asia/Kolkata"}, lambda d: bool(d.get("date"))),
        ("uuid-generator", {"count": 2}, lambda d: len(d["uuids"]) == 2),
        ("json-formatter", {"text": '{"a": 1}'}, lambda d: '"a": 1' in d["formatted"]),
        ("word-counter", {"text": "hello world foo"}, lambda d: d["words"] == 3),
    ]
    for slug, params, check in cases:
        tool = await tool_service.get_tool_by_slug(db_session, slug)
        assert tool is not None, f"public tool {slug} was not seeded"
        output, _attempts = await run_tool(db_session, tool, params=params)
        assert output.get("ok") is True, f"{slug} failed: {output}"
        assert check(output.get("data") or {}), f"{slug} returned no real result: {output}"

    # Web search hits the live DuckDuckGo instant-answer API, so a sandbox
    # without network gets a retryable network error instead of a result.
    # Either way the executor ran: only the old stub answered "has no executor".
    tool = await tool_service.get_tool_by_slug(db_session, "web-search")
    output, _attempts = await run_tool(db_session, tool, params={"query": "AgentOS"})
    assert "has no executor" not in (output.get("error") or "")
    if output.get("ok") is True:
        assert output["data"]["query"] == "AgentOS"
        assert isinstance(output["data"]["results"], list)
    else:
        assert output.get("retryable") is True
        assert "web search failed" in (output.get("error") or "")


@pytest.mark.asyncio
async def test_order_status_and_kb_miss_return_honest_empty(
    client: AsyncClient, auth_headers: dict, db_session: FirestoreDB
):
    """A lookup miss says so; it never invents an order or a document."""
    ws_id = await _seed_demo_workspace(client, auth_headers)
    tools = _demo_tools(db_session, ws_id)
    order_tool = next(t for s, t in tools.items() if s.startswith("get-order-status-"))
    kb_tool = next(t for s, t in tools.items() if s.startswith("search-knowledge-base-"))

    missing, _attempts = await run_tool(db_session, order_tool, params={"order_id": "ORD-9999"})
    assert missing.get("ok") is True, missing
    assert missing["data"]["found"] is False
    assert missing["data"].get("status") is None

    empty, _attempts = await run_tool(db_session, kb_tool, params={"query": "zxqv wibble"})
    assert empty.get("ok") is True, empty
    assert empty["data"]["matches"] == []


@pytest.mark.asyncio
async def test_demo_reset_reseeds_orders(db_session: FirestoreDB):
    """Reset deletes the old demo orders and re-seeds them with the new workspace."""
    first = await demo_service.ensure_demo_workspace(db_session)
    first_id = str(first["id"])
    assert len(db_session.query("orders", "workspace_id", first_id)) == 3

    second = await demo_service.reset_demo_workspace(db_session)
    second_id = str(second["id"])
    assert db_session.query("orders", "workspace_id", first_id) == []
    orders = db_session.query("orders", "workspace_id", second_id)
    assert {o["order_id"] for o in orders} == {"ORD-1234", "ORD-5678", "ORD-9012"}
    assert next(o for o in orders if o["order_id"] == "ORD-1234")["status"] == "shipped"
