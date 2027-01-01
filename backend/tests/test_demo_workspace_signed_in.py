"""Signed-in access to the demo workspace + tool counts that agree with lists.

The demo workspace is guest-only: a signed-in user never sees it, not
as a readable workspace, not as a runnable one, not in any list. Direct
reads 404 (as if it did not exist), runs 404 before any model call, and
mutations still 403. Guests read it as before. The tool-count tests
below read the demo as a guest, which is the only read path left.
"""

import pytest
from httpx import AsyncClient

from app.core.collections import TOOLS
from app.core.db import FirestoreDB
from app.services import tool_service


async def _demo_workspace(client: AsyncClient) -> dict:
    resp = await client.get("/api/v1/demo/workspace")
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _own_workspace_id(client: AsyncClient, auth_headers: dict) -> str:
    resp = await client.post("/api/v1/demo/seed", headers=auth_headers)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _insert_invalid_public_tool(db: FirestoreDB) -> None:
    """The legacy bad doc: active + public (so the old count picked it up)
    but a non-UUID id and no version/created_at/updated_at (so the list
    validation drops it). Mirrors the seeded public tool that 500d
    /tools/public before PR #49."""
    db.set(TOOLS, "legacy-broken-tool", {
        "id": "legacy-broken-tool",
        "slug": "legacy-broken",
        "name": "Legacy broken tool",
        "is_public": True,
        "is_active": True,
    })


async def test_signed_in_user_cannot_read_demo_workspace(client: AsyncClient, auth_headers: dict):
    """A signed-in user hitting the public demo gets 404, as if it did
    not exist: demo is guest-only, never a readable workspace for a
    signed-in caller. The detail, agents and stats reads all 404."""
    demo = await _demo_workspace(client)
    demo_id = demo["id"]

    detail = await client.get(f"/api/v1/workspaces/{demo_id}", headers=auth_headers)
    assert detail.status_code == 404, detail.text

    agents = await client.get(f"/api/v1/workspaces/{demo_id}/agents", headers=auth_headers)
    assert agents.status_code == 404, agents.text

    stats = await client.get(f"/api/v1/workspaces/{demo_id}/stats", headers=auth_headers)
    assert stats.status_code == 404, stats.text


async def test_signed_in_user_still_cannot_read_other_workspaces(
    client: AsyncClient, auth_headers: dict, second_user: dict
):
    second_headers = second_user["auth_headers"]
    other_id = await _own_workspace_id(client, second_headers)

    detail = await client.get(f"/api/v1/workspaces/{other_id}", headers=auth_headers)
    assert detail.status_code == 403, detail.text

    agents = await client.get(f"/api/v1/workspaces/{other_id}/agents", headers=auth_headers)
    assert agents.status_code == 403, agents.text


async def test_signed_in_user_cannot_mutate_demo_workspace(client: AsyncClient, auth_headers: dict):
    # The demo is invisible to signed-in callers on every path, so a
    # mutation 404s rather than 403ing as a non-member write.
    demo = await _demo_workspace(client)
    demo_id = demo["id"]

    create = await client.post(
        f"/api/v1/workspaces/{demo_id}/agents",
        headers=auth_headers,
        json={"name": "Sneaky agent", "model_provider": "openai", "model_name": "gpt-4o"},
    )
    assert create.status_code == 404, create.text


async def test_signed_in_user_cannot_run_demo_agent(client: AsyncClient, auth_headers: dict, monkeypatch):
    """A signed-in user running a demo agent gets 404 before any model
    call: the demo is guest-only, and the workspace check rejects the
    run before the agent runtime is reached. The fake completion raises
    if it is ever called, so a pass proves no model spend happened."""
    from app.services import agent_runtime

    async def fake_completion(db, request, **kwargs):
        raise AssertionError("model must not be called for a blocked demo run")

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_completion)

    demo = await _demo_workspace(client)
    demo_id = demo["id"]
    brief = next(a for a in demo["published_agents"] if a["name"] == "Brief Writer")

    resp = await client.post(
        f"/api/v1/workspaces/{demo_id}/agents/{brief['id']}/runs",
        json={"input": "hi", "mode": "sync"},
        headers=auth_headers,
    )
    assert resp.status_code == 404, resp.text


async def test_signed_in_user_still_cannot_run_in_other_workspace(
    client: AsyncClient, auth_headers: dict, second_user: dict, monkeypatch
):
    """A signed-in user still gets 403 running an agent in someone
    else's private workspace. (The demo is 404 for the same reason:
    nobody is a member of it, and it is guest-only.)"""
    from datetime import datetime, timezone

    from app.core.enums import LLMProvider
    from app.schemas.mcp import ChatCompletionResponse
    from app.services import agent_runtime

    async def fake_completion(db, request, **kwargs):
        return ChatCompletionResponse(
            id="chatcmpl-test",
            model="deepseek/deepseek-v4-flash",
            provider=LLMProvider.AGENTROUTER,
            choices=[{"index": 0, "message": {"role": "assistant", "content": "Nope."}, "finish_reason": "stop"}],
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            cost_usd=0.0001,
            created=datetime.now(timezone.utc),
        )

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_completion)

    second_headers = second_user["auth_headers"]
    other_id = await _own_workspace_id(client, second_headers)
    agents = await client.get(f"/api/v1/workspaces/{other_id}/agents", headers=second_headers)
    assert agents.status_code == 200, agents.text
    assert len(agents.json()) >= 1
    agent_id = agents.json()[0]["id"]

    resp = await client.post(
        f"/api/v1/workspaces/{other_id}/agents/{agent_id}/runs",
        json={"input": "hi", "mode": "sync"},
        headers=auth_headers,
    )
    assert resp.status_code == 403, resp.text




async def test_demo_tool_count_skips_invalid_row(
    client: AsyncClient, auth_headers: dict, db_session: FirestoreDB
):
    # Demo tools are read as a guest now: signed-in callers 404 on the
    # public demo. The count invariant (summary == list) is the same.
    demo = await _demo_workspace(client)
    demo_id = demo["id"]

    before = await client.get(f"/api/v1/workspaces/{demo_id}/tools")
    assert before.status_code == 200, before.text
    valid_count = len(before.json())
    # The seed writes 10 public tools + 3 demo-workspace tools; the exact
    # number is the seed's business, the invariant is count == listed.
    assert valid_count == 13

    summary_before = await client.get("/api/v1/demo/workspace")
    assert summary_before.json()["counts"]["tools"] == valid_count

    _insert_invalid_public_tool(db_session)

    summary = await client.get("/api/v1/demo/workspace")
    assert summary.status_code == 200, summary.text
    assert summary.json()["counts"]["tools"] == valid_count

    after = await client.get(f"/api/v1/workspaces/{demo_id}/tools")
    assert after.status_code == 200, after.text
    assert len(after.json()) == valid_count

    assert await tool_service.count_workspace_tools(db_session, demo_id) == valid_count
    _rows, total = await tool_service.list_workspace_tools(db_session, demo_id)
    assert total == valid_count


async def test_stale_demo_membership_does_not_duplicate_workspace_list(
    client: AsyncClient, auth_headers: dict, db_session: FirestoreDB
):
    """Regression for the Dec 5 E2E run: /workspaces listed "Demo
    Workspace" twice, once as the read-only demo card and once as a bare
    "/undefined" row. The demo workspace is never a membership, so even a
    stale membership row left by an old seed or a reset must not surface
    it in GET /workspaces/. The user's own workspace is still listed."""
    demo = await _demo_workspace(client)
    demo_id = demo["id"]
    own_id = await _own_workspace_id(client, auth_headers)

    me = await client.get("/api/v1/auth/me", headers=auth_headers)
    assert me.status_code == 200, me.text
    user_id = me.json()["id"]

    # The stale row: a membership on the public demo workspace, which the
    # user does not own (owner is the demo seed user / system).
    db_session.add("workspace_members", {
        "workspace_id": demo_id,
        "user_id": user_id,
        "role": "viewer",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
    })

    listing = await client.get("/api/v1/workspaces/", headers=auth_headers)
    assert listing.status_code == 200, listing.text
    ids = [ws["id"] for ws in listing.json()]
    assert demo_id not in ids
    assert own_id in ids
    assert not any(ws.get("slug") is None for ws in listing.json())


async def test_personal_workspace_tool_count_agrees_with_list(
    client: AsyncClient, auth_headers: dict, db_session: FirestoreDB
):
    own_id = await _own_workspace_id(client, auth_headers)

    tools = await client.get(f"/api/v1/workspaces/{own_id}/tools", headers=auth_headers)
    assert tools.status_code == 200, tools.text
    listed = len(tools.json())

    _insert_invalid_public_tool(db_session)

    stats = await client.get(f"/api/v1/workspaces/{own_id}/stats", headers=auth_headers)
    assert stats.status_code == 200, stats.text
    assert stats.json()["tool_count"] == listed

    tools_after = await client.get(f"/api/v1/workspaces/{own_id}/tools", headers=auth_headers)
    assert tools_after.status_code == 200, tools_after.text
    assert len(tools_after.json()) == listed
