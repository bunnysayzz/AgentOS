"""Prompts detail page interconnection tests (repro for the Dec 6 browser find).

The signed-in browser re-test found the Prompts detail page broken for the
demo workspace prompt "Code Review Notes": Version History empty, the prompt
body nowhere visible, and Render producing nothing. The prompt list itself
loads (it uses workspace_access(allow_demo_read=True), which lets signed-in users read
the public demo workspace), but every per-prompt endpoint goes through
get_prompt_or_404, which only grants demo-workspace access to guests and
403s signed-in non-members. The frontend swallows those failures, so the
page looks structurally fine with empty sections.
"""

import pytest
from httpx import AsyncClient


async def _demo_workspace(client: AsyncClient) -> dict:
    resp = await client.get("/api/v1/demo/workspace")
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _demo_prompt_id(client: AsyncClient, auth_headers: dict) -> str:
    demo = await _demo_workspace(client)
    listing = await client.get(
        f"/api/v1/workspaces/{demo['id']}/prompts", headers=auth_headers
    )
    assert listing.status_code == 200, listing.text
    prompts = [p for p in listing.json() if p["slug"] == "code-review-notes"]
    assert prompts, "demo seed has no Code Review Notes prompt"
    return prompts[0]["id"]


class TestSignedInDemoPromptDetail:
    async def test_signed_in_user_can_list_demo_prompt_versions(
        self, client: AsyncClient, auth_headers: dict
    ):
        pid = await _demo_prompt_id(client, auth_headers)
        resp = await client.get(f"/api/v1/prompts/{pid}/versions", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        versions = [v["version"] for v in resp.json()]
        assert 1 in versions

    async def test_signed_in_user_can_get_demo_prompt_version_body(
        self, client: AsyncClient, auth_headers: dict
    ):
        pid = await _demo_prompt_id(client, auth_headers)
        resp = await client.get(f"/api/v1/prompts/{pid}/versions/1", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        assert "{{diff}}" in resp.json()["content"]

    async def test_signed_in_user_can_render_demo_prompt(
        self, client: AsyncClient, auth_headers: dict
    ):
        pid = await _demo_prompt_id(client, auth_headers)
        resp = await client.post(
            f"/api/v1/prompts/{pid}/render",
            json={"diff": "fix the null check"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert "fix the null check" in resp.json()["content"]
        assert "{{diff}}" not in resp.json()["content"]

    async def test_signed_in_user_still_cannot_mutate_demo_prompt(
        self, client: AsyncClient, auth_headers: dict
    ):
        # Reads are open on the demo workspace, writes still need a membership.
        pid = await _demo_prompt_id(client, auth_headers)
        resp = await client.post(
            f"/api/v1/prompts/{pid}/versions",
            json={"content": "should not land"},
            headers=auth_headers,
        )
        assert resp.status_code == 403, resp.text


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
