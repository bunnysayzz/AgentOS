"""Seed idempotency + per-tool read tests (two live bugs, Dec 6).

Bug 1: POST /demo/seed is not idempotent in practice. The public demo
already holds slug "demo-workspace", so a signed-in user's copy is created
as "demo-workspace-1" and the old exact-slug lookup never finds it. Every
"Load demo workspace" click created another full copy.

Bug 2: the same guest-only demo carve-out the prompts fix removed exists
in tools.get_tool_or_404, so a signed-in user who is not a demo member
could list the demo tools but got 403 on every per-tool read. The demo
is guest-only now: guests read its tools, a signed-in caller gets 404,
as if the tool did not exist.
"""

import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB
from app.schemas.workspace import WorkspaceCreate
from app.services import workspace_service


async def _public_demo(client: AsyncClient) -> dict:
    resp = await client.get("/api/v1/demo/workspace")
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _demo_tool_id(client: AsyncClient) -> str:
    # Guest listing: the per-tool endpoints are guest-readable on the
    # demo, and the list endpoint is too, so no auth headers here.
    demo = await _public_demo(client)
    listing = await client.get(f"/api/v1/workspaces/{demo['id']}/tools")
    assert listing.status_code == 200, listing.text
    # Workspace-scoped demo tools only: the list also includes public
    # tools (workspace_id None), which any user can already read.
    tools = [
        t for t in listing.json() if str(t.get("workspace_id") or "") == demo["id"]
    ]
    assert tools, "demo seed has no workspace-scoped tools"
    return tools[0]["id"]


class TestSeedIdempotentWithPublicDemoPresent:
    async def test_seed_twice_returns_one_copy(
        self, client: AsyncClient, auth_headers: dict
    ):
        # The public demo holds slug "demo-workspace": the user's copy is
        # created as "demo-workspace-1", and the old lookup missed it.
        await _public_demo(client)

        first = await client.post("/api/v1/demo/seed", headers=auth_headers)
        second = await client.post("/api/v1/demo/seed", headers=auth_headers)
        assert first.status_code == 201, first.text
        assert second.status_code == 201, second.text
        assert first.json()["id"] == second.json()["id"]
        assert first.json()["slug"] == "demo-workspace-1"

        ws_list = await client.get("/api/v1/workspaces/", headers=auth_headers)
        copies = [
            w
            for w in ws_list.json()
            if str(w.get("slug") or "").startswith("demo-workspace")
        ]
        assert len(copies) == 1

    async def test_seed_renames_legacy_duplicate_copies(
        self, client: AsyncClient, auth_headers: dict, test_user: dict, db_session: FirestoreDB
    ):
        # Legacy copies from before the fix: no demo_seed marker, suffixed
        # slugs, same owner, same name. Seeding must return the oldest and
        # rename the extras, never delete them and never create another.
        await _public_demo(client)
        owner = {"id": test_user["id"]}
        older = await workspace_service.create_workspace(
            db_session,
            WorkspaceCreate(name="Demo Workspace", slug="demo-workspace"),
            owner=owner,
        )
        newer = await workspace_service.create_workspace(
            db_session,
            WorkspaceCreate(name="Demo Workspace", slug="demo-workspace"),
            owner=owner,
        )
        assert older["slug"] == "demo-workspace-1"
        assert newer["slug"] == "demo-workspace-2"

        resp = await client.post("/api/v1/demo/seed", headers=auth_headers)
        assert resp.status_code == 201, resp.text
        assert resp.json()["id"] == older["id"]

        ws_list = await client.get("/api/v1/workspaces/", headers=auth_headers)
        copies = {
            w["id"]: w
            for w in ws_list.json()
            if str(w.get("slug") or "").startswith("demo-workspace")
        }
        assert len(copies) == 2
        assert copies[older["id"]]["name"] == "Demo Workspace"
        assert copies[newer["id"]]["name"] == "Demo Workspace (duplicate)"

        # A third click still finds the one canonical copy.
        third = await client.post("/api/v1/demo/seed", headers=auth_headers)
        assert third.json()["id"] == older["id"]


class TestSignedInDemoToolRead:
    async def test_signed_in_user_can_read_demo_tool(
        self, client: AsyncClient, auth_headers: dict
    ):
        # Guests read demo tools; a signed-in caller gets 404, as if
        # the tool did not exist.
        tool_id = await _demo_tool_id(client)
        resp = await client.get(f"/api/v1/tools/{tool_id}")
        assert resp.status_code == 200, resp.text

        signed_in = await client.get(f"/api/v1/tools/{tool_id}", headers=auth_headers)
        assert signed_in.status_code == 404, signed_in.text

    async def test_signed_in_user_can_list_demo_tool_executions(
        self, client: AsyncClient, auth_headers: dict
    ):
        tool_id = await _demo_tool_id(client)
        resp = await client.get(f"/api/v1/tools/{tool_id}/executions")
        assert resp.status_code == 200, resp.text

        signed_in = await client.get(
            f"/api/v1/tools/{tool_id}/executions", headers=auth_headers
        )
        assert signed_in.status_code == 404, signed_in.text

    async def test_signed_in_user_still_cannot_read_or_mutate_private_tool(
        self, client: AsyncClient, auth_headers: dict, second_user: dict
    ):
        # Another user's workspace is still closed, for reads and for
        # writes. (The demo is 404 for the same reason: nobody is a
        # member of it, and it is guest-only.)
        ws = await client.post(
            "/api/v1/workspaces/",
            json={"name": "Private Workspace"},
            headers=second_user["auth_headers"],
        )
        assert ws.status_code == 201, ws.text
        created = await client.post(
            f"/api/v1/workspaces/{ws.json()['id']}/tools",
            json={
                "name": "Private Tool",
                "tool_type": "http",
                "source": "https://api.example.com",
            },
            headers=second_user["auth_headers"],
        )
        assert created.status_code == 201, created.text
        tool_id = created.json()["id"]

        read = await client.get(f"/api/v1/tools/{tool_id}", headers=auth_headers)
        assert read.status_code == 403, read.text

        write = await client.patch(
            f"/api/v1/tools/{tool_id}",
            json={"description": "should not land"},
            headers=auth_headers,
        )
        assert write.status_code == 403, write.text
