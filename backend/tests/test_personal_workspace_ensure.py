"""Every signed-in user has a Personal workspace and lands on it.

Regression: Personal was only created when the account had zero
workspaces, so an account that already had a seeded workspace (the
old seed_architecture script made one for a specific account) never
got a Personal workspace and defaulted to the seeded one. The rule
is: guest sees demo only, signed-in defaults to Personal, demo is
never shown to a signed-in user.
"""

from httpx import AsyncClient

from app.services.workspace_service import pick_default_workspace


async def _list(client: AsyncClient, headers: dict) -> list[dict]:
    resp = await client.get("/api/v1/workspaces/", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _personal(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r.get("is_personal") or r["name"] == "Personal"]


async def test_existing_non_personal_workspace_still_gets_personal(
    client: AsyncClient, auth_headers: dict
):
    # The seeded-account shape: a workspace exists before the first
    # workspace list, and it is not Personal.
    created = await client.post(
        "/api/v1/workspaces/",
        json={"name": "Architecture Studio"},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    seeded_id = created.json()["id"]

    rows = await _list(client, auth_headers)
    names = [r["name"] for r in rows]
    assert "Architecture Studio" in names
    personal = _personal(rows)
    assert len(personal) == 1
    assert personal[0]["is_personal"] is True
    assert personal[0]["id"] != seeded_id

    # The default pick is Personal, not the older seeded workspace.
    default = pick_default_workspace(rows)
    assert default is not None
    assert default["id"] == personal[0]["id"]


async def test_personal_ensure_is_idempotent(
    client: AsyncClient, auth_headers: dict
):
    await client.post(
        "/api/v1/workspaces/",
        json={"name": "Architecture Studio"},
        headers=auth_headers,
    )
    first = await _list(client, auth_headers)
    second = await _list(client, auth_headers)
    third = await _list(client, auth_headers)
    assert len(_personal(first)) == 1
    assert len(_personal(second)) == 1
    assert len(_personal(third)) == 1
    assert len(second) == len(first)
    assert _personal(second)[0]["id"] == _personal(first)[0]["id"]


async def test_fresh_user_gets_personal(
    client: AsyncClient, auth_headers: dict
):
    rows = await _list(client, auth_headers)
    personal = _personal(rows)
    assert len(personal) == 1
    assert personal[0]["is_personal"] is True
    default = pick_default_workspace(rows)
    assert default is not None
    assert default["id"] == personal[0]["id"]


async def test_demo_never_in_signed_in_list_and_guest_demo_unchanged(
    client: AsyncClient, auth_headers: dict
):
    demo = await client.get("/api/v1/demo/workspace")
    assert demo.status_code == 200, demo.text
    demo_id = demo.json()["id"]

    rows = await _list(client, auth_headers)
    assert demo_id not in [r["id"] for r in rows]
    assert not any(r.get("is_demo") for r in rows)
    assert len(_personal(rows)) == 1


async def test_other_users_personal_does_not_count(
    client: AsyncClient, auth_headers: dict, second_user: dict
):
    # Second user creates their Personal first.
    second_rows = await _list(client, second_user["auth_headers"])
    assert len(_personal(second_rows)) == 1

    # First user still gets their own Personal, a different workspace.
    rows = await _list(client, auth_headers)
    personal = _personal(rows)
    assert len(personal) == 1
    assert personal[0]["id"] != _personal(second_rows)[0]["id"]


def test_pick_default_prefers_renamed_personal_by_flag():
    rows = [
        {
            "id": "seeded",
            "name": "Architecture Studio",
            "created_at": "2026-08-01T00:00:00Z",
        },
        {
            "id": "mine",
            "name": "My Stuff",
            "is_personal": True,
            "created_at": "2026-12-15T00:00:00Z",
        },
    ]
    default = pick_default_workspace(rows)
    assert default is not None
    assert default["id"] == "mine"


async def test_invited_personal_is_not_the_default(client, auth_headers, second_user):
    """Someone else's Personal (invited as member) never becomes the
    default: the user's own Personal wins."""
    from app.services import workspace_service

    rows = [
        {"id": "theirs", "name": "Personal", "is_personal": True, "role": "member",
         "created_at": "2026-01-01T00:00:00Z"},
        {"id": "mine", "name": "Personal", "is_personal": True, "role": "owner",
         "created_at": "2026-12-15T00:00:00Z"},
    ]
    assert workspace_service.pick_default_workspace(rows)["id"] == "mine"
