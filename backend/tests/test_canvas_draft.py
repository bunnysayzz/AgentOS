"""Canvas draft (#376): canvas edits land in the workflow draft,
the live DAG (what runs/triggers read) is untouched until publish,
discard walks away, and the review diff names node/edge changes.
"""

LIVE_DAG = {
    "nodes": [
        {"id": "a", "type": "agent", "name": "Triage",
         "position": {"x": 80, "y": 80}},
        {"id": "b", "type": "agent", "name": "Reply",
         "position": {"x": 380, "y": 80}},
    ],
    "edges": [{"source": "trigger", "target": "a"}, {"source": "a", "target": "b"}],
}

DRAFT_DAG = {
    "nodes": [
        {"id": "a", "type": "agent", "name": "Triage v2",
         "position": {"x": 80, "y": 80}},
        {"id": "c", "type": "agent", "name": "Escalate",
         "position": {"x": 380, "y": 240}},
    ],
    "edges": [{"source": "trigger", "target": "a"}, {"source": "a", "target": "c"}],
}


async def _workflow(client, headers, workspace):
    resp = await client.post(
        f"/api/v1/workspaces/{workspace['id']}/workflows/",
        json={"name": "Canvas Flow", "dag_definition": LIVE_DAG},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    wf = resp.json()
    return wf, f"/api/v1/workspaces/{workspace['id']}/workflows/{wf['id']}"


class TestCanvasDraft:
    async def test_canvas_edit_saves_to_draft_live_unchanged(
        self, client, auth_headers, test_workspace
    ):
        wf, base = await _workflow(client, auth_headers, test_workspace)
        saved = await client.put(
            f"{base}/draft",
            json={"fields": {"dag_definition": DRAFT_DAG}, "merge": True},
            headers=auth_headers,
        )
        assert saved.status_code == 200, saved.text
        review = saved.json()
        assert review["has_draft"] is True
        assert review["draft"]["fields"]["dag_definition"] == DRAFT_DAG

        live = (await client.get(base, headers=auth_headers)).json()
        assert live["dag_definition"] == LIVE_DAG
        assert live["version"] == wf["version"]

    async def test_review_diff_names_node_and_edge_changes(
        self, client, auth_headers, test_workspace
    ):
        _, base = await _workflow(client, auth_headers, test_workspace)
        await client.put(
            f"{base}/draft",
            json={"fields": {"dag_definition": DRAFT_DAG}, "merge": True},
            headers=auth_headers,
        )
        review = (await client.get(f"{base}/draft", headers=auth_headers)).json()
        change = next(c for c in review["changes"] if c["field"] == "dag_definition")
        assert change["before"] == {"nodes": 2, "edges": 2}
        assert change["after"] == {"nodes": 2, "edges": 2}
        diff = change["dag_diff"]
        assert [n["id"] for n in diff["nodes_added"]] == ["c"]
        assert [n["id"] for n in diff["nodes_removed"]] == ["b"]
        assert [n["id"] for n in diff["nodes_changed"]] == ["a"]
        assert diff["nodes_changed"][0]["position_only"] is False
        assert diff["edges_added"] == ["a -> c"]
        assert diff["edges_removed"] == ["a -> b"]

    async def test_publish_applies_dag_and_clears_draft(
        self, client, auth_headers, test_workspace
    ):
        wf, base = await _workflow(client, auth_headers, test_workspace)
        await client.put(
            f"{base}/draft",
            json={"fields": {"dag_definition": DRAFT_DAG}, "merge": True},
            headers=auth_headers,
        )
        published = await client.post(f"{base}/draft/publish", headers=auth_headers)
        assert published.status_code == 200, published.text
        assert published.json()["dag_definition"] == DRAFT_DAG
        assert published.json()["version"] > wf["version"]
        review = (await client.get(f"{base}/draft", headers=auth_headers)).json()
        assert review["has_draft"] is False
        assert review["changes"] == []

    async def test_discard_leaves_live_untouched(
        self, client, auth_headers, test_workspace
    ):
        wf, base = await _workflow(client, auth_headers, test_workspace)
        await client.put(
            f"{base}/draft",
            json={"fields": {"dag_definition": DRAFT_DAG}, "merge": True},
            headers=auth_headers,
        )
        discarded = await client.delete(f"{base}/draft", headers=auth_headers)
        assert discarded.json() == {"discarded": True}
        live = (await client.get(base, headers=auth_headers)).json()
        assert live["dag_definition"] == LIVE_DAG
        assert live["version"] == wf["version"]
        review = (await client.get(f"{base}/draft", headers=auth_headers)).json()
        assert review["has_draft"] is False

    async def test_merge_save_keeps_other_draft_fields(
        self, client, auth_headers, test_workspace
    ):
        _, base = await _workflow(client, auth_headers, test_workspace)
        # A name draft started on the detail page...
        await client.put(
            f"{base}/draft",
            json={"fields": {"name": "Renamed Flow"}},
            headers=auth_headers,
        )
        # ...survives a canvas autosave that only carries the DAG.
        saved = await client.put(
            f"{base}/draft",
            json={"fields": {"dag_definition": DRAFT_DAG}, "merge": True},
            headers=auth_headers,
        )
        fields = saved.json()["draft"]["fields"]
        assert fields["name"] == "Renamed Flow"
        assert fields["dag_definition"] == DRAFT_DAG
        published = await client.post(f"{base}/draft/publish", headers=auth_headers)
        assert published.json()["name"] == "Renamed Flow"
        assert published.json()["dag_definition"] == DRAFT_DAG

    async def test_invalid_dag_draft_fails_publish_and_stays(
        self, client, auth_headers, test_workspace
    ):
        _, base = await _workflow(client, auth_headers, test_workspace)
        cyclic = {
            "nodes": [{"id": "a", "type": "agent"}, {"id": "b", "type": "agent"}],
            "edges": [{"source": "a", "target": "b"}, {"source": "b", "target": "a"}],
        }
        await client.put(
            f"{base}/draft",
            json={"fields": {"dag_definition": cyclic}, "merge": True},
            headers=auth_headers,
        )
        published = await client.post(f"{base}/draft/publish", headers=auth_headers)
        assert published.status_code == 400, published.text
        live = (await client.get(base, headers=auth_headers)).json()
        assert live["dag_definition"] == LIVE_DAG
        review = (await client.get(f"{base}/draft", headers=auth_headers)).json()
        assert review["has_draft"] is True
