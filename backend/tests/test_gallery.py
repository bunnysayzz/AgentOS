"""Gallery: publish, browse, and clone community agents (Firestore-backed).

Guest vs local mode: the public gallery stays public in both modes, but
cloning needs an account in shared mode while local mode clones as the
local user with no token (see test_clone_requires_auth).
"""

from datetime import datetime, timedelta, timezone

from tests.conftest import is_local_mode


async def _create_agent(client, auth_headers, workspace_id, name="Gallery Agent"):
    resp = await client.post(
        f"/api/v1/workspaces/{workspace_id}/agents/",
        json={
            "name": name,
            "description": "A public agent",
            "system_prompt": "You are helpful.",
            "model_name": "gpt-4o-mini",
        },
        headers=auth_headers,
    )
    assert resp.status_code == 201
    return resp.json()


async def _publish_active_agent(client, auth_headers, workspace_id, agent_id):
    """Activate + publish an agent; returns the publish response."""
    resp = await client.patch(
        f"/api/v1/workspaces/{workspace_id}/agents/{agent_id}",
        json={"status": "active"},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    resp = await client.post(
        f"/api/v1/workspaces/{workspace_id}/agents/{agent_id}/publish",
        headers=auth_headers,
    )
    assert resp.status_code == 200
    return resp.json()


async def test_gallery_is_public_and_seeded_for_guests(client):
    """First guest hit on the gallery lists the demo seed's published
    agents. The demo workspace seeds lazily; the gallery must ensure
    it instead of returning an empty list to a guest who lands
    straight on /gallery (no prior /demo/workspace call)."""
    resp = await client.get("/api/v1/gallery/")
    assert resp.status_code == 200
    rows = resp.json()
    demo_rows = [r for r in rows if r["workspace_name"] == "Demo Workspace"]
    assert len(demo_rows) >= 2
    assert all(r["author_username"] == "AgentOS" for r in demo_rows)


async def test_gallery_graphql_is_seeded_for_guests(client):
    """GraphQL twin of the above: galleryAgents as a guest, with no
    prior demo-workspace call, returns the seeded published agents."""
    resp = await client.post(
        "/graphql",
        json={"query": "{ galleryAgents(first: 10) { totalCount } }"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body, body
    assert body["data"]["galleryAgents"]["totalCount"] >= 2


async def test_signed_in_user_never_sees_demo_agents_in_gallery(client, auth_headers):
    """Demo agents are for guests only: a signed-in user sees none of
    them in the gallery, while a guest still sees them (authored by
    AgentOS, not @anonymous)."""
    resp = await client.get("/api/v1/demo/workspace")
    assert resp.status_code == 200, resp.text

    guest_rows = (await client.get("/api/v1/gallery/")).json()
    demo_rows = [r for r in guest_rows if r["workspace_name"] == "Demo Workspace"]
    assert demo_rows, "demo seed should publish demo agents for guests"
    assert all(r["author_username"] == "AgentOS" for r in demo_rows)

    signed_in_rows = (await client.get("/api/v1/gallery/", headers=auth_headers)).json()
    assert all(r["workspace_name"] != "Demo Workspace" for r in signed_in_rows)


async def test_cannot_publish_a_draft_agent(client, auth_headers, test_workspace):
    """Only ACTIVE agents may be published to the public gallery."""
    agent = await _create_agent(client, auth_headers, test_workspace["id"])
    resp = await client.post(
        f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}/publish",
        headers=auth_headers,
    )
    assert resp.status_code == 400
    assert "active" in resp.json()["detail"].lower()


async def test_publish_then_browse_as_guest(client, auth_headers, test_workspace):
    agent = await _create_agent(client, auth_headers, test_workspace["id"])
    published = await _publish_active_agent(
        client, auth_headers, test_workspace["id"], agent["id"]
    )
    assert published["published"] is True
    assert published["published_at"] is not None

    # Public listing shows it with author + workspace metadata (no auth).
    resp = await client.get("/api/v1/gallery/")
    assert resp.status_code == 200
    rows = [r for r in resp.json() if r["id"] == agent["id"]]
    assert len(rows) == 1
    # Username is derived from the email prefix (test@example.com -> "test").
    assert rows[0]["author_username"] == "test"
    assert rows[0]["workspace_name"] == "Test Workspace"
    assert rows[0]["model_name"] == "gpt-4o-mini"

    # Single-agent public view works too.
    resp = await client.get(f"/api/v1/gallery/{agent['id']}")
    assert resp.status_code == 200
    assert resp.json()["system_prompt"] == "You are helpful."


async def test_unpublish_removes_from_gallery(client, auth_headers, test_workspace):
    agent = await _create_agent(client, auth_headers, test_workspace["id"])
    await _publish_active_agent(client, auth_headers, test_workspace["id"], agent["id"])

    resp = await client.delete(
        f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}/publish",
        headers=auth_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["published"] is False

    rows = (await client.get("/api/v1/gallery/")).json()
    assert all(r["id"] != agent["id"] for r in rows)
    resp = await client.get(f"/api/v1/gallery/{agent['id']}")
    assert resp.status_code == 404


async def test_clone_into_second_users_workspace(client, auth_headers, second_user, test_workspace):
    agent = await _create_agent(client, auth_headers, test_workspace["id"])
    await _publish_active_agent(client, auth_headers, test_workspace["id"], agent["id"])

    resp = await client.post(
        f"/api/v1/gallery/{agent['id']}/clone",
        headers=second_user["auth_headers"],
    )
    assert resp.status_code == 201
    clone = resp.json()
    assert clone["id"] != agent["id"]
    assert clone["name"] == agent["name"]
    assert clone["status"] == "draft"
    assert clone["published"] is False

    # The clone lands in the second user's own workspace.
    workspaces = await client.get("/api/v1/workspaces/", headers=second_user["auth_headers"])
    assert workspaces.status_code == 200
    ws_ids = {w["id"] for w in workspaces.json()}
    assert clone["workspace_id"] in ws_ids


async def test_clone_strips_secrets_and_tools(client, auth_headers, second_user, test_workspace):
    """Secrets and tool bindings are workspace-scoped and never copied."""
    agent = await _create_agent(client, auth_headers, test_workspace["id"])
    tool_resp = await client.post(
        f"/api/v1/workspaces/{test_workspace['id']}/tools",
        json={"name": "Secret Tool", "description": "workspace only"},
        headers=auth_headers,
    )
    assert tool_resp.status_code == 201, tool_resp.text
    resp = await client.patch(
        f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}",
        json={
            "status": "active",
            "tool_ids": [tool_resp.json()["id"]],
            "config": {"injected_secrets": ["sec-1"], "temperature_override": 0.2},
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200
    await client.post(
        f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}/publish",
        headers=auth_headers,
    )

    resp = await client.post(
        f"/api/v1/gallery/{agent['id']}/clone",
        headers=second_user["auth_headers"],
    )
    assert resp.status_code == 201
    clone = resp.json()
    assert clone["tool_ids"] == []
    clone_config = clone["config"] or {}
    assert "injected_secrets" not in clone_config
    # Non-secret config survives the clone.
    assert clone_config.get("temperature_override") == 0.2


async def test_clone_requires_auth(client, auth_headers, test_workspace):
    agent = await _create_agent(client, auth_headers, test_workspace["id"])
    await _publish_active_agent(client, auth_headers, test_workspace["id"], agent["id"])

    resp = await client.post(f"/api/v1/gallery/{agent['id']}/clone")
    if is_local_mode():
        # No account in local mode: the clone succeeds as the local user
        # and lands in the default "local" workspace.
        assert resp.status_code == 201, resp.text
        assert resp.json()["workspace_id"] is not None
    else:
        assert resp.status_code == 401


async def test_clone_twice_returns_same_draft(client, auth_headers, second_user, test_workspace):
    """Cloning the same gallery agent twice returns the same draft."""
    agent = await _create_agent(client, auth_headers, test_workspace["id"])
    await _publish_active_agent(client, auth_headers, test_workspace["id"], agent["id"])

    first = await client.post(
        f"/api/v1/gallery/{agent['id']}/clone",
        headers=second_user["auth_headers"],
    )
    assert first.status_code == 201
    second = await client.post(
        f"/api/v1/gallery/{agent['id']}/clone",
        headers=second_user["auth_headers"],
    )
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]

    # Exactly one clone in the target workspace.
    workspaces = await client.get("/api/v1/workspaces/", headers=second_user["auth_headers"])
    ws_id = first.json()["workspace_id"]
    assert ws_id in {w["id"] for w in workspaces.json()}
    rows = await client.get(
        f"/api/v1/workspaces/{ws_id}/agents/",
        headers=second_user["auth_headers"],
    )
    assert rows.status_code == 200
    clones = [r for r in rows.json() if r["name"] == agent["name"]]
    assert len(clones) == 1


async def test_clone_concurrent_requests_create_one(client, auth_headers, second_user, test_workspace):
    """Two clone requests racing each other still create a single draft."""
    import asyncio

    agent = await _create_agent(client, auth_headers, test_workspace["id"])
    await _publish_active_agent(client, auth_headers, test_workspace["id"], agent["id"])

    first, second = await asyncio.gather(
        client.post(f"/api/v1/gallery/{agent['id']}/clone", headers=second_user["auth_headers"]),
        client.post(f"/api/v1/gallery/{agent['id']}/clone", headers=second_user["auth_headers"]),
    )
    assert {first.status_code, second.status_code} == {200, 201}
    assert first.json()["id"] == second.json()["id"]

    ws_id = first.json()["workspace_id"]
    rows = await client.get(
        f"/api/v1/workspaces/{ws_id}/agents/",
        headers=second_user["auth_headers"],
    )
    clones = [r for r in rows.json() if r["name"] == agent["name"]]
    assert len(clones) == 1


async def test_clone_twice_after_source_id_rotates_returns_same_draft(client, auth_headers, second_user, test_workspace):
    """A second clone after the demo reset rotated the source id.

    The hourly demo reset deletes the public demo workspace and re-seeds
    it, so the published gallery agent gets a brand-new id. A clone made
    before the reset carries a ``cloned_from`` that will never match
    again, so the second clone must match by name among gallery clones
    instead of stacking a second identical draft.
    """
    agent = await _create_agent(client, auth_headers, test_workspace["id"])
    await _publish_active_agent(client, auth_headers, test_workspace["id"], agent["id"])

    first = await client.post(
        f"/api/v1/gallery/{agent['id']}/clone",
        headers=second_user["auth_headers"],
    )
    assert first.status_code == 201

    # Simulate the reset: the same gallery agent, re-seeded under a new id.
    rotated = await _create_agent(client, auth_headers, test_workspace["id"])
    await _publish_active_agent(client, auth_headers, test_workspace["id"], rotated["id"])
    assert rotated["id"] != agent["id"]

    second = await client.post(
        f"/api/v1/gallery/{rotated['id']}/clone",
        headers=second_user["auth_headers"],
    )
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]

    ws_id = first.json()["workspace_id"]
    rows = await client.get(
        f"/api/v1/workspaces/{ws_id}/agents/",
        headers=second_user["auth_headers"],
    )
    clones = [r for r in rows.json() if r["name"] == agent["name"]]
    assert len(clones) == 1


async def test_clone_does_not_return_handmade_agent_with_same_name(client, auth_headers, second_user, test_workspace):
    """The name match only applies among gallery clones.

    A hand-made agent that happens to share the gallery agent's name is
    not a clone (no ``cloned_from``), so cloning must create a new draft
    instead of returning the user's own agent.
    """
    agent = await _create_agent(client, auth_headers, test_workspace["id"])
    await _publish_active_agent(client, auth_headers, test_workspace["id"], agent["id"])

    resp = await client.post(
        "/api/v1/workspaces/",
        json={"name": "Personal"},
        headers=second_user["auth_headers"],
    )
    assert resp.status_code == 201
    own_ws = resp.json()["id"]
    handmade = await _create_agent(
        client, second_user["auth_headers"], own_ws, name="Gallery Agent"
    )

    clone = await client.post(
        f"/api/v1/gallery/{agent['id']}/clone",
        headers=second_user["auth_headers"],
    )
    assert clone.status_code == 201
    assert clone.json()["id"] != handmade["id"]

    rows = await client.get(
        f"/api/v1/workspaces/{own_ws}/agents/",
        headers=second_user["auth_headers"],
    )
    same_name = [r for r in rows.json() if r["name"] == "Gallery Agent"]
    assert len(same_name) == 2


async def test_dedupe_cloned_agents_groups_by_name_across_rotated_source_ids(client, auth_headers, second_user, test_workspace, db_session):
    """Startup dedupe groups by (workspace, name) among clones.

    The pre-fix state for issue #1: three clones of Research Analyst
    made across demo resets, each carrying a different ``cloned_from``.
    Grouping by ``cloned_from`` saw three groups of one and removed
    nothing; grouping by name removes two and keeps the oldest.
    """
    from app.services import agent_service

    sources = []
    for _ in range(3):
        agent = await _create_agent(client, auth_headers, test_workspace["id"])
        await _publish_active_agent(client, auth_headers, test_workspace["id"], agent["id"])
        sources.append(agent)

    first = await client.post(
        f"/api/v1/gallery/{sources[0]['id']}/clone",
        headers=second_user["auth_headers"],
    )
    assert first.status_code == 201
    ws_id = first.json()["workspace_id"]

    extras = []
    for source in sources[1:]:
        row = await agent_service.get_published_agent_by_id(db_session, source["id"])
        extras.append(await agent_service.clone_agent(db_session, row, ws_id))
    assert len({c["id"] for c in extras}) == 2
    # The direct clones sort after the API clone so "oldest" is the API one.
    # Dates are relative to now: hardcoded Dec 07/08 went stale the moment
    # the calendar passed them and the API clone stopped being oldest.
    now = datetime.now(timezone.utc)
    for clone, delta in zip(extras, (1, 2)):
        clone["created_at"] = (now + timedelta(days=delta)).isoformat()
        db_session.set(agent_service.AGENTS, clone["id"], clone)

    result = agent_service.dedupe_cloned_agents(db_session)
    assert result["removed"] == 2

    live, _ = await agent_service.list_workspace_agents(db_session, ws_id)
    kept = [r for r in live if r["name"] == sources[0]["name"]]
    assert len(kept) == 1
    assert kept[0]["id"] == first.json()["id"]

    # Idempotent: a second run removes nothing.
    assert agent_service.dedupe_cloned_agents(db_session)["removed"] == 0


async def test_dedupe_cloned_agents_keeps_oldest(client, auth_headers, second_user, test_workspace, db_session):
    """Startup dedupe keeps the oldest clone and soft-deletes the extras."""
    from app.services import agent_service

    agent = await _create_agent(client, auth_headers, test_workspace["id"])
    await _publish_active_agent(client, auth_headers, test_workspace["id"], agent["id"])

    # Build the pre-fix state: one API clone (creates the workspace and
    # is the oldest) plus two direct clones that bypass the guard.
    first = await client.post(
        f"/api/v1/gallery/{agent['id']}/clone",
        headers=second_user["auth_headers"],
    )
    assert first.status_code == 201
    ws_id = first.json()["workspace_id"]
    source = await agent_service.get_published_agent_by_id(db_session, agent["id"])
    extras = [await agent_service.clone_agent(db_session, source, ws_id) for _ in range(2)]
    assert len({c["id"] for c in extras}) == 2
    # The direct clones sort after the API clone so "oldest" is the API one.
    # Dates are relative to now: hardcoded Dec 07/08 went stale the moment
    # the calendar passed them and the API clone stopped being oldest.
    now = datetime.now(timezone.utc)
    for clone, delta in zip(extras, (1, 2)):
        clone["created_at"] = (now + timedelta(days=delta)).isoformat()
        db_session.set(agent_service.AGENTS, clone["id"], clone)

    result = agent_service.dedupe_cloned_agents(db_session)
    assert result["removed"] == 2

    live, _ = await agent_service.list_workspace_agents(db_session, ws_id)
    kept = [r for r in live if r["name"] == agent["name"]]
    assert len(kept) == 1
    assert kept[0]["id"] == first.json()["id"]

    # Idempotent: a second run removes nothing.
    assert agent_service.dedupe_cloned_agents(db_session)["removed"] == 0
