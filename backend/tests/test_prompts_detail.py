"""Prompts detail page interconnection tests (repro for the Dec 6 browser find).

The demo workspace is guest-only now: guests read its prompts (versions,
body, render), a signed-in caller gets 404 on every per-prompt call, as
if the prompt did not exist. The guest half below proves the detail page
still works for the only readers it has left; the signed-in half proves
the demo never leaks to a logged-in user.
"""

import pytest
from httpx import AsyncClient


async def _demo_workspace(client: AsyncClient) -> dict:
    resp = await client.get("/api/v1/demo/workspace")
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _demo_prompt_id(client: AsyncClient) -> str:
    # Guest listing: the per-prompt endpoints are guest-readable on the
    # demo, and the list endpoint is too, so no auth headers here.
    demo = await _demo_workspace(client)
    listing = await client.get(f"/api/v1/workspaces/{demo['id']}/prompts")
    assert listing.status_code == 200, listing.text
    prompts = [p for p in listing.json() if p["slug"] == "code-review-notes"]
    assert prompts, "demo seed has no Code Review Notes prompt"
    return prompts[0]["id"]


class TestDemoPromptDetailGuestOnly:
    async def test_guest_can_list_demo_prompt_versions(
        self, client: AsyncClient, auth_headers: dict
    ):
        pid = await _demo_prompt_id(client)
        resp = await client.get(f"/api/v1/prompts/{pid}/versions")
        assert resp.status_code == 200, resp.text
        versions = [v["version"] for v in resp.json()]
        assert 1 in versions

        signed_in = await client.get(f"/api/v1/prompts/{pid}/versions", headers=auth_headers)
        assert signed_in.status_code == 404, signed_in.text

    async def test_guest_can_get_demo_prompt_version_body(
        self, client: AsyncClient, auth_headers: dict
    ):
        pid = await _demo_prompt_id(client)
        resp = await client.get(f"/api/v1/prompts/{pid}/versions/1")
        assert resp.status_code == 200, resp.text
        assert "{{diff}}" in resp.json()["content"]

        signed_in = await client.get(f"/api/v1/prompts/{pid}/versions/1", headers=auth_headers)
        assert signed_in.status_code == 404, signed_in.text

    async def test_guest_can_render_demo_prompt(
        self, client: AsyncClient, auth_headers: dict
    ):
        pid = await _demo_prompt_id(client)
        resp = await client.post(
            f"/api/v1/prompts/{pid}/render",
            json={"diff": "fix the null check"},
        )
        assert resp.status_code == 200, resp.text
        assert "fix the null check" in resp.json()["content"]
        assert "{{diff}}" not in resp.json()["content"]

        signed_in = await client.post(
            f"/api/v1/prompts/{pid}/render",
            json={"diff": "fix the null check"},
            headers=auth_headers,
        )
        assert signed_in.status_code == 404, signed_in.text

    async def test_signed_in_user_cannot_mutate_demo_prompt(
        self, client: AsyncClient, auth_headers: dict
    ):
        # The demo workspace does not exist for a signed-in caller, so
        # a mutation 404s rather than 403ing as a non-member write.
        pid = await _demo_prompt_id(client)
        resp = await client.post(
            f"/api/v1/prompts/{pid}/versions",
            json={"content": "should not land"},
            headers=auth_headers,
        )
        assert resp.status_code == 404, resp.text


class TestPromptDetailInterconnection:
    async def test_create_then_detail_data_then_render(
        self, client: AsyncClient, auth_headers: dict, test_workspace: dict
    ):
        created = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/prompts",
            json={
                "name": "Detail Check",
                "initial_content": "You are a {{role}} reviewer for {{language}}.",
            },
            headers=auth_headers,
        )
        assert created.status_code == 201, created.text
        pid = created.json()["id"]
        assert created.json()["current_version"] == 1

        versions = await client.get(f"/api/v1/prompts/{pid}/versions", headers=auth_headers)
        assert versions.status_code == 200, versions.text
        assert [v["version"] for v in versions.json()] == [1]
        assert versions.json()[0]["content"] == (
            "You are a {{role}} reviewer for {{language}}."
        )

        body = await client.get(f"/api/v1/prompts/{pid}/versions/1", headers=auth_headers)
        assert body.status_code == 200, body.text
        assert body.json()["content"] == "You are a {{role}} reviewer for {{language}}."

        rendered = await client.post(
            f"/api/v1/prompts/{pid}/render",
            json={"role": "senior", "language": "Python"},
            headers=auth_headers,
        )
        assert rendered.status_code == 200, rendered.text
        assert rendered.json()["content"] == "You are a senior reviewer for Python."
