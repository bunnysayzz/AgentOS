"""A pending invite bypasses closed registration for the invited email.

Live bug Dec 15: registration was closed, a workspace invite was sent,
the invited account was created and verified in Firebase, then every
backend call 401d with "Registration is closed" because the backend
user row is only created on first sign-in and that creation was
gated. The frontend treated the 401 as an expired session and dropped
the user to the guest demo seconds after sign-in. The invite is the
whole point of closed registration, so it must be the way in.
"""

from httpx import AsyncClient

from app.core import deployment as deployment_module
from app.core.db import FirestoreDB


def _close_registration(db: FirestoreDB) -> None:
    db.set(
        deployment_module.DEPLOYMENT_SETTINGS,
        deployment_module.DEPLOYMENT_DOC_ID,
        {"registration_open": False, "allow_user_provider_keys": True},
    )


async def _make_invite(client, ws_id, headers, email):
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/team/invites",
        json={"email": email, "role": "member"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_invited_email_signs_in_and_accepts_with_registration_closed(
    client: AsyncClient,
    test_workspace: dict,
    auth_headers: dict,
    db_session: FirestoreDB,
):
    invite = await _make_invite(
        client, test_workspace["id"], auth_headers, "invited@example.com"
    )
    _close_registration(db_session)

    headers = {"Authorization": "Bearer firebase.invited@example.com"}
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["email"] == "invited@example.com"

    # The invite is visible on the invites surface, not empty.
    mine = await client.get("/api/v1/invites/mine", headers=headers)
    assert mine.status_code == 200, mine.text
    assert len(mine.json()) == 1
    assert mine.json()[0]["workspace_id"] == test_workspace["id"]

    # Session persists across surfaces: workspaces list works and the
    # signed-in default Personal exists alongside the invited one.
    accepted = await client.post(
        f"/api/v1/invites/{invite['invite_token']}/accept", headers=headers
    )
    assert accepted.status_code == 200, accepted.text

    listing = await client.get("/api/v1/workspaces/", headers=headers)
    assert listing.status_code == 200, listing.text
    names = [ws["name"] for ws in listing.json()]
    assert "Personal" in names
    assert test_workspace["name"] in names

    me_again = await client.get("/api/v1/auth/me", headers=headers)
    assert me_again.status_code == 200, me_again.text


async def test_non_invited_email_still_blocked_and_gets_403_not_401(
    client: AsyncClient,
    test_workspace: dict,
    auth_headers: dict,
    db_session: FirestoreDB,
):
    await _make_invite(
        client, test_workspace["id"], auth_headers, "invited@example.com"
    )
    _close_registration(db_session)

    resp = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer firebase.stranger@example.com"},
    )
    # 403, not 401: a valid token plus an operator decision must not
    # look like an expired session to the frontend.
    assert resp.status_code == 403, resp.text
    assert "Registration is closed" in resp.text


async def test_expired_invite_does_not_bypass(
    client: AsyncClient,
    test_workspace: dict,
    auth_headers: dict,
    db_session: FirestoreDB,
):
    invite = await _make_invite(
        client, test_workspace["id"], auth_headers, "late@example.com"
    )
    row = db_session.get("team_invites", invite["id"])
    row["expires_at"] = "2020-01-01T00:00:00+00:00"
    db_session.set("team_invites", invite["id"], row)
    _close_registration(db_session)

    resp = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer firebase.late@example.com"},
    )
    assert resp.status_code == 403, resp.text
