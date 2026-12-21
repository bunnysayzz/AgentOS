"""Trash: list, restore and purge soft-deleted workspace items."""

import uuid


async def _create_agent(client, headers, ws_id, name="Trash Agent"):
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/agents/",
        json={"name": name, "model_name": "gpt-4o"},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _deleted_agent(client, headers, ws_id, name="Trash Agent"):
    agent = await _create_agent(client, headers, ws_id, name)
    resp = await client.delete(
        f"/api/v1/workspaces/{ws_id}/agents/{agent['id']}", headers=headers
    )
    assert resp.status_code == 200, resp.text
    return agent


class TestTrash:
    async def test_deleted_agent_listed_and_restored_as_draft(
        self, client, auth_headers, test_workspace
    ):
        ws = test_workspace["id"]
        agent = await _deleted_agent(client, auth_headers, ws)

        resp = await client.get(f"/api/v1/workspaces/{ws}/trash", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert "auto-deleted" in body["retention"]
        items = [i for i in body["items"] if i["id"] == agent["id"]]
        assert len(items) == 1
        assert items[0]["type"] == "agent"
        assert items[0]["name"] == "Trash Agent"
        # Names and dates only: no content fields ride along.
        assert set(items[0]) == {"id", "type", "name", "deleted_at", "created_at"}

        resp = await client.post(
            f"/api/v1/workspaces/{ws}/trash/agent/{agent['id']}/restore",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["restored"] is True

        resp = await client.get(
            f"/api/v1/workspaces/{ws}/agents/{agent['id']}", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "draft"
        assert resp.json()["published"] is False

        resp = await client.get(f"/api/v1/workspaces/{ws}/trash", headers=auth_headers)
        assert agent["id"] not in [i["id"] for i in resp.json()["items"]]

    async def test_purge_is_final(self, client, auth_headers, test_workspace):
        ws = test_workspace["id"]
        agent = await _deleted_agent(client, auth_headers, ws, "Purge Agent")

        resp = await client.delete(
            f"/api/v1/workspaces/{ws}/trash/agent/{agent['id']}", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["purged"] is True

        resp = await client.post(
            f"/api/v1/workspaces/{ws}/trash/agent/{agent['id']}/restore",
            headers=auth_headers,
        )
        assert resp.status_code == 404

    async def test_live_item_is_not_in_trash(self, client, auth_headers, test_workspace):
        ws = test_workspace["id"]
        agent = await _create_agent(client, auth_headers, ws, "Live Agent")
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/trash/agent/{agent['id']}/restore",
            headers=auth_headers,
        )
        assert resp.status_code == 404
        resp = await client.delete(
            f"/api/v1/workspaces/{ws}/trash/agent/{agent['id']}", headers=auth_headers
        )
        assert resp.status_code == 404

    async def test_other_workspace_cannot_see_or_restore(
        self, client, auth_headers, second_user, test_workspace
    ):
        ws = test_workspace["id"]
        agent = await _deleted_agent(client, auth_headers, ws, "Private Agent")
        other = await client.post(
            "/api/v1/workspaces/",
            json={"name": "Other Trash WS"},
            headers=second_user["auth_headers"],
        )
        assert other.status_code == 201, other.text
        other_ws = other.json()["id"]

        resp = await client.get(
            f"/api/v1/workspaces/{other_ws}/trash",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 200, resp.text
        assert agent["id"] not in [i["id"] for i in resp.json()["items"]]

        resp = await client.post(
            f"/api/v1/workspaces/{other_ws}/trash/agent/{agent['id']}/restore",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 404

        # A non-member gets nothing from the owning workspace either.
        resp = await client.get(
            f"/api/v1/workspaces/{ws}/trash", headers=second_user["auth_headers"]
        )
        assert resp.status_code == 403

    async def test_member_cannot_use_trash(
        self, client, auth_headers, second_user, test_workspace
    ):
        ws = test_workspace["id"]
        await _deleted_agent(client, auth_headers, ws, "Member Blocked Agent")
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/members",
            json={"user_id": second_user["id"], "role": "member"},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        resp = await client.get(
            f"/api/v1/workspaces/{ws}/trash", headers=second_user["auth_headers"]
        )
        assert resp.status_code == 403

    async def test_unknown_type_and_id_404(self, client, auth_headers, test_workspace):
        ws = test_workspace["id"]
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/trash/secret/{uuid.uuid4()}/restore",
            headers=auth_headers,
        )
        assert resp.status_code == 404
