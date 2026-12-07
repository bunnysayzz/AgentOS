"""Prompt Registry integration tests: versioning, rendering, rollback, public prompts."""

from app.services import auth_service


async def _make_superuser(db_session, test_user):
    """Flip the test user to superuser in the fake store (same as test_cost_scope)."""
    user = db_session.get_first(auth_service.USERS, "email", test_user["email"])
    assert user is not None
    user["is_superuser"] = True
    db_session.set(auth_service.USERS, user["id"], user)


class TestPromptEditAuth:
    """B-P0-1: editing a prompt needs admin (workspace) or superuser (global).

    Before this fix every mutation depended only on get_prompt_or_404,
    which hands a public prompt to any caller including guests and
    checks only that a membership exists for workspace prompts, so a
    guest could PATCH/DELETE a public prompt and a viewer could
    PATCH/DELETE a workspace prompt. The edit gate mirrors the tools
    one: guests 401, viewers/members 403, admins and owners 200,
    superusers 200 on global prompts.
    """

    async def _add_viewer(self, client, auth_headers, test_workspace, second_user):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": second_user["id"], "role": "viewer"},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text

    async def _make_prompt(self, client, auth_headers, test_workspace, name="Editable"):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/prompts",
            json={"name": name, "initial_content": "v1"},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        return resp.json()

    async def _make_global_prompt(self, client, auth_headers, name="Global"):
        resp = await client.post(
            "/api/v1/prompts",
            json={"name": name, "initial_content": "v1"},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        return resp.json()

    async def test_guest_patch_delete_401(
        self, client, auth_headers, test_workspace
    ):
        prompt = await self._make_prompt(client, auth_headers, test_workspace)
        patch = await client.patch(
            f"/api/v1/prompts/{prompt['id']}", json={"name": "Hacked"}
        )
        assert patch.status_code == 401, patch.text
        delete = await client.delete(f"/api/v1/prompts/{prompt['id']}")
        assert delete.status_code == 401, delete.text
        # Nothing changed: the prompt is still there, unchanged.
        one = await client.get(f"/api/v1/prompts/{prompt['id']}", headers=auth_headers)
        assert one.status_code == 200 and one.json()["name"] == "Editable"

    async def test_guest_version_mutations_401(
        self, client, auth_headers, test_workspace
    ):
        prompt = await self._make_prompt(client, auth_headers, test_workspace)
        version = await client.post(
            f"/api/v1/prompts/{prompt['id']}/versions", json={"content": "v2"}
        )
        assert version.status_code == 401, version.text
        rollback = await client.post(f"/api/v1/prompts/{prompt['id']}/rollback/1")
        assert rollback.status_code == 401, rollback.text

    async def test_viewer_patch_delete_403(
        self, client, auth_headers, test_workspace, second_user
    ):
        await self._add_viewer(client, auth_headers, test_workspace, second_user)
        prompt = await self._make_prompt(client, auth_headers, test_workspace)
        viewer = second_user["auth_headers"]
        patch = await client.patch(
            f"/api/v1/prompts/{prompt['id']}",
            json={"name": "Hacked"},
            headers=viewer,
        )
        assert patch.status_code == 403, patch.text
        delete = await client.delete(f"/api/v1/prompts/{prompt['id']}", headers=viewer)
        assert delete.status_code == 403, delete.text
        version = await client.post(
            f"/api/v1/prompts/{prompt['id']}/versions",
            json={"content": "v2"},
            headers=viewer,
        )
        assert version.status_code == 403, version.text
        rollback = await client.post(
            f"/api/v1/prompts/{prompt['id']}/rollback/1", headers=viewer
        )
        assert rollback.status_code == 403, rollback.text

    async def test_owner_patch_delete_200(
        self, client, auth_headers, test_workspace
    ):
        prompt = await self._make_prompt(client, auth_headers, test_workspace)
        patch = await client.patch(
            f"/api/v1/prompts/{prompt['id']}",
            json={"name": "Renamed"},
            headers=auth_headers,
        )
        assert patch.status_code == 200, patch.text
        assert patch.json()["name"] == "Renamed"
        version = await client.post(
            f"/api/v1/prompts/{prompt['id']}/versions",
            json={"content": "v2"},
            headers=auth_headers,
        )
        assert version.status_code == 201, version.text
        rollback = await client.post(
            f"/api/v1/prompts/{prompt['id']}/rollback/1", headers=auth_headers
        )
        assert rollback.status_code == 200, rollback.text
        delete = await client.delete(f"/api/v1/prompts/{prompt['id']}", headers=auth_headers)
        assert delete.status_code == 204, delete.text

    async def test_superuser_edits_global_prompt(
        self, client, auth_headers, test_user, db_session
    ):
        prompt = await self._make_global_prompt(client, auth_headers)
        await _make_superuser(db_session, test_user)
        patch = await client.patch(
            f"/api/v1/prompts/{prompt['id']}",
            json={"name": "Renamed Global"},
            headers=auth_headers,
        )
        assert patch.status_code == 200, patch.text
        assert patch.json()["name"] == "Renamed Global"
        delete = await client.delete(f"/api/v1/prompts/{prompt['id']}", headers=auth_headers)
        assert delete.status_code == 204, delete.text

    async def test_member_cannot_edit_global_prompt(self, client, auth_headers):
        prompt = await self._make_global_prompt(client, auth_headers)
        patch = await client.patch(
            f"/api/v1/prompts/{prompt['id']}",
            json={"name": "Hacked"},
            headers=auth_headers,
        )
        assert patch.status_code == 403, patch.text
        delete = await client.delete(f"/api/v1/prompts/{prompt['id']}", headers=auth_headers)
        assert delete.status_code == 403, delete.text

    async def test_guest_can_still_read_public_prompt(self, client, auth_headers):
        prompt = await self._make_global_prompt(client, auth_headers)
        resp = await client.get(f"/api/v1/prompts/{prompt['id']}")
        assert resp.status_code == 200, resp.text
        assert resp.json()["name"] == "Global"


class TestPromptCRUD:
    async def test_create_prompt_with_initial_version(self, client, auth_headers, test_workspace):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/prompts",
            json={
                "name": "Code Reviewer",
                "initial_content": "You are a {{role}} reviewer for {{language}}.",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["name"] == "Code Reviewer"
        assert data["current_version"] == 1

    async def test_duplicate_slug_conflict(self, client, auth_headers, test_workspace):
        payload = {"name": "Dup Prompt", "slug": "dup-prompt", "initial_content": "x"}
        r1 = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/prompts", json=payload, headers=auth_headers
        )
        assert r1.status_code == 201
        r2 = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/prompts", json=payload, headers=auth_headers
        )
        assert r2.status_code == 409

    async def test_list_and_get(self, client, auth_headers, test_workspace):
        await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/prompts",
            json={"name": "Listable", "initial_content": "hi"},
            headers=auth_headers,
        )
        listing = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/prompts", headers=auth_headers
        )
        assert listing.status_code == 200
        assert len(listing.json()) == 1
        pid = listing.json()[0]["id"]
        one = await client.get(f"/api/v1/prompts/{pid}", headers=auth_headers)
        assert one.status_code == 200 and one.json()["name"] == "Listable"


class TestVersioning:
    async def test_create_version_increments(self, client, auth_headers, test_workspace):
        prompt = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/prompts",
                json={"name": "Versioned", "initial_content": "v1"},
                headers=auth_headers,
            )
        ).json()
        resp = await client.post(
            f"/api/v1/prompts/{prompt['id']}/versions",
            json={"content": "v2 content", "commit_message": "second cut"},
            headers=auth_headers,
        )
        assert resp.status_code == 201
        assert resp.json()["version"] == 2

    async def test_list_versions(self, client, auth_headers, test_workspace):
        prompt = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/prompts",
                json={"name": "Many Versions", "initial_content": "v1"},
                headers=auth_headers,
            )
        ).json()
        await client.post(
            f"/api/v1/prompts/{prompt['id']}/versions", json={"content": "v2"}, headers=auth_headers
        )
        listing = await client.get(f"/api/v1/prompts/{prompt['id']}/versions", headers=auth_headers)
        assert listing.status_code == 200
        versions = [v["version"] for v in listing.json()]
        assert versions == [2, 1]

    async def test_get_specific_version(self, client, auth_headers, test_workspace):
        prompt = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/prompts",
                json={"name": "Get Ver", "initial_content": "v1"},
                headers=auth_headers,
            )
        ).json()
        resp = await client.get(f"/api/v1/prompts/{prompt['id']}/versions/1", headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json()["content"] == "v1"

    async def test_missing_version_404(self, client, auth_headers, test_workspace):
        prompt = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/prompts",
                json={"name": "No Ver", "initial_content": "v1"},
                headers=auth_headers,
            )
        ).json()
        resp = await client.get(f"/api/v1/prompts/{prompt['id']}/versions/99", headers=auth_headers)
        assert resp.status_code == 404


class TestRendering:
    async def test_render_current_version(self, client, auth_headers, test_workspace):
        prompt = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/prompts",
                json={"name": "Render", "initial_content": "Hello {{name}}, you are a {{role}}."},
                headers=auth_headers,
            )
        ).json()
        resp = await client.post(
            f"/api/v1/prompts/{prompt['id']}/render",
            json={"name": "Ada", "role": "scientist"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["content"] == "Hello Ada, you are a scientist."

    async def test_render_specific_version(self, client, auth_headers, test_workspace):
        prompt = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/prompts",
                json={"name": "Render V", "initial_content": "v1 {{x}}"},
                headers=auth_headers,
            )
        ).json()
        resp = await client.post(
            f"/api/v1/prompts/{prompt['id']}/render",
            json={"x": "value"},
            params={"version": 1},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["content"] == "v1 value"

    async def test_render_missing_version_404(self, client, auth_headers, test_workspace):
        prompt = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/prompts",
                json={"name": "Render Miss", "initial_content": "x"},
                headers=auth_headers,
            )
        ).json()
        resp = await client.post(
            f"/api/v1/prompts/{prompt['id']}/render",
            json={},
            params={"version": 42},
            headers=auth_headers,
        )
        assert resp.status_code == 404


class TestRollback:
    async def test_rollback_creates_new_version(self, client, auth_headers, test_workspace):
        prompt = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/prompts",
                json={"name": "Rollback", "initial_content": "original"},
                headers=auth_headers,
            )
        ).json()
        await client.post(
            f"/api/v1/prompts/{prompt['id']}/versions",
            json={"content": "changed content"},
            headers=auth_headers,
        )
        resp = await client.post(
            f"/api/v1/prompts/{prompt['id']}/rollback/1", headers=auth_headers
        )
        assert resp.status_code == 200
        assert resp.json()["version"] == 3
        assert resp.json()["content"] == "original"
        # Current version now points at the rollback
        render = await client.post(
            f"/api/v1/prompts/{prompt['id']}/render", json={}, headers=auth_headers
        )
        assert render.json()["content"] == "original"

    async def test_rollback_missing_version_404(self, client, auth_headers, test_workspace):
        prompt = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/prompts",
                json={"name": "No Rollback", "initial_content": "x"},
                headers=auth_headers,
            )
        ).json()
        resp = await client.post(
            f"/api/v1/prompts/{prompt['id']}/rollback/99", headers=auth_headers
        )
        assert resp.status_code == 404


class TestPublicPrompts:
    async def test_public_prompt_listing(self, client, auth_headers, test_workspace):
        await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/prompts",
            json={"name": "Public Prompt", "is_public": True, "initial_content": "x"},
            headers=auth_headers,
        )
        resp = await client.get("/api/v1/prompts/public", headers=auth_headers)
        assert resp.status_code == 200
        assert "Public Prompt" in [p["name"] for p in resp.json()]
