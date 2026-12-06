"""Fresh-account default workspace: a logged-in user always lands on Personal.

Root cause of the Dec 6 bug: registration created no Personal workspace
in shared mode, so a fresh account's membership list was empty, the
frontend default logic had nothing to select, and every surface merged
the public demo workspace into the signed-in list instead. The demo was
the only workspace a fresh user ever saw, and /secrets gated with
"Select a workspace to view secrets".

The fix: the first list call creates the user's Personal workspace (the
same lazy pattern local mode already uses), the demo is never a default
and never appears in a signed-in response. Guests are unchanged: demo
only.
"""

from httpx import AsyncClient

from app.services import workspace_service


async def test_fresh_user_list_creates_personal_workspace(client: AsyncClient, auth_headers: dict):
    """A fresh account's first GET /workspaces/ returns exactly one
    workspace, named Personal, owned by them. A second call returns
    the same one: no duplicate Personal on repeat access."""
    first = await client.get("/api/v1/workspaces/", headers=auth_headers)
    assert first.status_code == 200, first.text
    assert len(first.json()) == 1
    personal = first.json()[0]
    assert personal["name"] == "Personal"
    assert personal["role"] == "owner"

    second = await client.get("/api/v1/workspaces/", headers=auth_headers)
    assert second.status_code == 200, second.text
    assert len(second.json()) == 1
    assert second.json()[0]["id"] == personal["id"]


async def test_fresh_user_list_never_includes_demo(client: AsyncClient, auth_headers: dict):
    """Even once the public demo workspace exists (seeded by a guest
    visit), a signed-in user's list holds only their own Personal:
    the demo never appears in a signed-in list response."""
    demo = await client.get("/api/v1/demo/workspace")
    assert demo.status_code == 200, demo.text
    demo_id = demo.json()["id"]

    listing = await client.get("/api/v1/workspaces/", headers=auth_headers)
    assert listing.status_code == 200, listing.text
    ids = [ws["id"] for ws in listing.json()]
    assert ids == [listing.json()[0]["id"]]
    assert demo_id not in ids
    assert listing.json()[0]["name"] == "Personal"


def test_pick_default_workspace_returns_none_for_all_demo():
    """The backend default is the oldest own non-demo workspace. A list
    of only demo entries has no default for a signed-in user: None,
    never the demo. A list with Personal returns Personal."""
    demo = {"id": "demo-1", "name": "Demo Workspace", "is_demo": True, "created_at": "2026-01-01T00:00:00Z"}
    assert workspace_service.pick_default_workspace([demo]) is None
    assert workspace_service.pick_default_workspace([]) is None

    personal = {"id": "ws-1", "name": "Personal", "created_at": "2026-01-02T00:00:00Z"}
    assert workspace_service.pick_default_workspace([demo, personal]) == personal


async def test_fresh_user_dashboard_stats_never_mentions_demo(client: AsyncClient, auth_headers: dict):
    """Dashboard stats for a fresh signed-in user report Personal only:
    no demo_workspace entry, workspace_count 1, first_ws Personal.
    A stale demo workspace id passed in heals to Personal too."""
    demo = await client.get("/api/v1/demo/workspace")
    assert demo.status_code == 200, demo.text
    demo_id = demo.json()["id"]

    stats = await client.get("/api/v1/dashboard/stats?days=7", headers=auth_headers)
    assert stats.status_code == 200, stats.text
    data = stats.json()
    assert data["demo_workspace"] is None
    assert data["workspace_count"] == 1
    assert len(data["workspaces"]) == 1
    assert data["workspaces"][0]["name"] == "Personal"
    personal_id = data["workspaces"][0]["id"]
    assert data["first_ws"] == personal_id

    stale = await client.get(
        f"/api/v1/dashboard/stats?days=7&workspace_id={demo_id}", headers=auth_headers
    )
    assert stale.status_code == 200, stale.text
    assert stale.json()["first_ws"] == personal_id
    assert stale.json()["demo_workspace"] is None


async def test_guest_still_gets_demo_only(client: AsyncClient, auth_headers: dict):
    """The signed-in change must not leak into guest mode: a guest's
    dashboard stats still show the demo workspace only, and a guest
    still reads the demo detail."""
    demo = await client.get("/api/v1/demo/workspace")
    assert demo.status_code == 200, demo.text
    demo_id = demo.json()["id"]

    stats = await client.get("/api/v1/dashboard/stats?days=7")
    assert stats.status_code == 200, stats.text
    assert stats.json()["is_guest"] is True
    assert [w["id"] for w in stats.json()["workspaces"]] == [demo_id]

    detail = await client.get(f"/api/v1/workspaces/{demo_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["is_demo"] is True
