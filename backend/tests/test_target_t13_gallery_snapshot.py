"""T13 (G8): gallery publish writes a frozen snapshot, not the live row.

Publish used to flip ``published_at`` on the live agent row, so editing
a published agent silently changed what the gallery served. Publish now
freezes the agent's publishable fields into a ``gallery_snapshots`` row;
the gallery read path serves the snapshot, a live edit leaves it alone,
and republishing writes a new snapshot version. Cloning copies the
snapshot, not the live row.
"""

from app.services import agent_service


async def _create_agent(client, auth_headers, workspace_id, **overrides):
    body = {
        "name": "Gallery Agent",
        "description": "A public agent",
        "system_prompt": "You are helpful.",
        "model_name": "gpt-4o-mini",
    }
    body.update(overrides)
    resp = await client.post(
        f"/api/v1/workspaces/{workspace_id}/agents/",
        json=body,
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _publish_active_agent(client, auth_headers, workspace_id, agent_id):
    """Activate + publish an agent; returns the publish response."""
    resp = await client.patch(
        f"/api/v1/workspaces/{workspace_id}/agents/{agent_id}",
        json={"status": "active"},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    resp = await client.post(
        f"/api/v1/workspaces/{workspace_id}/agents/{agent_id}/publish",
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _gallery_rows(client, agent_id):
    """Guest gallery rows for one agent. The list also carries the
    seeded demo agents, so filter to the agent under test."""
    rows = (await client.get("/api/v1/gallery/")).json()
    return [r for r in rows if r["id"] == agent_id]


def _snapshots(db_session, agent_id):
    rows = db_session.query(agent_service.GALLERY_SNAPSHOTS, "agent_id", agent_id)
    rows.sort(key=lambda r: r.get("snapshot_version") or 0)
    return rows


async def test_publish_creates_frozen_snapshot_row(client, auth_headers, test_workspace, db_session):
    agent = await _create_agent(
        client, auth_headers, test_workspace["id"],
        config={"temperature_override": 0.2}, tool_ids=[],
    )
    await _publish_active_agent(client, auth_headers, test_workspace["id"], agent["id"])

    snaps = _snapshots(db_session, agent["id"])
    assert len(snaps) == 1
    snap = snaps[0]
    assert snap["snapshot_version"] == 1
    assert snap["published_at"] is not None
    # The publishable fields are frozen on the row.
    assert snap["name"] == "Gallery Agent"
    assert snap["description"] == "A public agent"
    assert snap["system_prompt"] == "You are helpful."
    assert snap["model_name"] == "gpt-4o-mini"
    assert snap["config"] == {"temperature_override": 0.2}
    assert snap["tool_ids"] == []


async def test_gallery_serves_snapshot_not_live_row(client, auth_headers, test_workspace, db_session):
    """Publish, edit the live agent, gallery still shows the old version."""
    agent = await _create_agent(client, auth_headers, test_workspace["id"])
    await _publish_active_agent(client, auth_headers, test_workspace["id"], agent["id"])

    resp = await client.patch(
        f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}",
        json={
            "name": "Edited Name",
            "description": "Edited description",
            "system_prompt": "You are edited.",
            "model_name": "gpt-4o",
            "config": {"temperature_override": 0.9},
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text

    # The snapshot row is untouched by the live edit.
    snaps = _snapshots(db_session, agent["id"])
    assert len(snaps) == 1
    assert snaps[0]["name"] == "Gallery Agent"
    assert snaps[0]["system_prompt"] == "You are helpful."
    assert snaps[0]["model_name"] == "gpt-4o-mini"
    assert snaps[0]["config"] is None

    # List and detail both serve the frozen version.
    rows = await _gallery_rows(client, agent["id"])
    assert len(rows) == 1
    assert rows[0]["name"] == "Gallery Agent"
    assert rows[0]["system_prompt"] == "You are helpful."
    assert rows[0]["model_name"] == "gpt-4o-mini"

    detail = await client.get(f"/api/v1/gallery/{agent['id']}")
    assert detail.status_code == 200
    assert detail.json()["name"] == "Gallery Agent"
    assert detail.json()["system_prompt"] == "You are helpful."

    # The live row itself did change.
    live = await client.get(
        f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}",
        headers=auth_headers,
    )
    assert live.json()["name"] == "Edited Name"


async def test_republish_writes_new_snapshot_version(client, auth_headers, test_workspace, db_session):
    agent = await _create_agent(client, auth_headers, test_workspace["id"])
    await _publish_active_agent(client, auth_headers, test_workspace["id"], agent["id"])

    resp = await client.patch(
        f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}",
        json={"name": "Second Version", "system_prompt": "You are v2."},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text

    # Gallery still serves v1 until the republish.
    rows = await _gallery_rows(client, agent["id"])
    assert rows[0]["name"] == "Gallery Agent"

    resp = await client.post(
        f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}/publish",
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text

    snaps = _snapshots(db_session, agent["id"])
    assert [s["snapshot_version"] for s in snaps] == [1, 2]
    assert snaps[1]["name"] == "Second Version"
    assert snaps[1]["system_prompt"] == "You are v2."

    rows = await _gallery_rows(client, agent["id"])
    assert len(rows) == 1
    assert rows[0]["name"] == "Second Version"
    assert rows[0]["system_prompt"] == "You are v2."


async def test_unpublish_drops_snapshots(client, auth_headers, test_workspace, db_session):
    agent = await _create_agent(client, auth_headers, test_workspace["id"])
    await _publish_active_agent(client, auth_headers, test_workspace["id"], agent["id"])
    assert len(_snapshots(db_session, agent["id"])) == 1

    resp = await client.delete(
        f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}/publish",
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    assert _snapshots(db_session, agent["id"]) == []
    assert await _gallery_rows(client, agent["id"]) == []


async def test_clone_copies_snapshot_not_live_row(client, auth_headers, second_user, test_workspace, db_session):
    """A clone of a published-then-edited agent copies the published version."""
    agent = await _create_agent(client, auth_headers, test_workspace["id"])
    await _publish_active_agent(client, auth_headers, test_workspace["id"], agent["id"])

    resp = await client.patch(
        f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}",
        json={"name": "Edited Name", "system_prompt": "You are edited."},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text

    resp = await client.post(
        f"/api/v1/gallery/{agent['id']}/clone",
        headers=second_user["auth_headers"],
    )
    assert resp.status_code == 201, resp.text
    clone = resp.json()
    assert clone["name"] == "Gallery Agent"
    assert clone["system_prompt"] == "You are helpful."
    # cloned_from is not exposed on AgentResponse; check the stored row.
    stored = await agent_service.get_agent_by_id(db_session, clone["id"])
    assert stored["cloned_from"] == agent["id"]


async def test_legacy_publish_without_snapshot_is_backfilled(client, auth_headers, test_workspace, db_session):
    """An agent published before snapshots existed still serves a frozen copy.

    Simulates the pre-T13 row (published flag set directly, no snapshot):
    the first gallery read freezes the live row as version 1, and a later
    live edit leaves that frozen copy alone.
    """
    agent = await _create_agent(client, auth_headers, test_workspace["id"])
    resp = await client.patch(
        f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}",
        json={"status": "active"},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text

    live = await agent_service.get_agent_by_id(db_session, agent["id"])
    live["published"] = True
    live["published_at"] = "2026-12-01T00:00:00+00:00"
    db_session.set(agent_service.AGENTS, live["id"], live)
    assert _snapshots(db_session, agent["id"]) == []

    rows = await _gallery_rows(client, agent["id"])
    assert len(rows) == 1
    assert rows[0]["name"] == "Gallery Agent"

    snaps = _snapshots(db_session, agent["id"])
    assert len(snaps) == 1
    assert snaps[0]["snapshot_version"] == 1

    resp = await client.patch(
        f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}",
        json={"name": "Edited After Backfill"},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    rows = await _gallery_rows(client, agent["id"])
    assert rows[0]["name"] == "Gallery Agent"


async def test_snapshot_config_is_deep_copied(client, auth_headers, test_workspace, db_session):
    """A live config edit must not mutate the frozen snapshot in place.

    The test store hands out the same dict objects, so a shallow copy
    would let a later in-place live edit rewrite the snapshot through
    the shared config reference.
    """
    agent = await _create_agent(
        client, auth_headers, test_workspace["id"],
        config={"nested": {"flag": True}},
    )
    await _publish_active_agent(client, auth_headers, test_workspace["id"], agent["id"])

    # In-place mutation of the live row's config, the way any code holding
    # the row dict would do it (a PATCH replace would swap the object and
    # would not catch a shallow snapshot copy).
    live = await agent_service.get_agent_by_id(db_session, agent["id"])
    live["config"]["nested"]["flag"] = False
    db_session.set(agent_service.AGENTS, live["id"], live)

    snaps = _snapshots(db_session, agent["id"])
    assert snaps[0]["config"] == {"nested": {"flag": True}}
    rows = await _gallery_rows(client, agent["id"])
    assert rows[0]["name"] == "Gallery Agent"
