"""Team invite flow tests (audit auth G1/G12).

Covers the fixed flow end to end through the API:
- create returns a one-time token and a 7 day expiry, never the hash;
- the invitee finds it under /invites/mine and previews it by token;
- accept is bound to the invited email and single use;
- cancel is scoped to the workspace and admin only;
- expired links are dead.
"""

import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB


async def _make_invite(client, ws_id, headers, email="other@example.com", role="member"):
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/team/invites",
        json={"email": email, "role": role},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _third_user(client):
    token = "firebase.third@example.com:Third User"
    resp = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    return {"id": data["id"], "email": data["email"], "auth_headers": {"Authorization": f"Bearer {token}"}}


class TestCreateInvite:
    async def test_create_returns_token_and_expiry_no_hash(
        self, client: AsyncClient, test_workspace: dict, auth_headers: dict
    ):
        data = await _make_invite(client, test_workspace["id"], auth_headers)
        assert data["email"] == "other@example.com"
        assert data["status"] == "pending"
        assert data["invite_token"], "create must return the one-time token"
        assert data["expires_at"], "expiry must be set (7 days)"
        assert "token_hash" not in data, "the hash must never leave the server"

    async def test_reinvite_rotates_token(
        self, client: AsyncClient, test_workspace: dict, auth_headers: dict
    ):
        first = await _make_invite(client, test_workspace["id"], auth_headers)
        second = await _make_invite(client, test_workspace["id"], auth_headers)
        assert second["id"] == first["id"], "same pending invite, no second row"
        assert second["invite_token"] != first["invite_token"], "token rotates"
        # The old token is dead after rotation.
        resp = await client.get(f"/api/v1/invites/{first['invite_token']}", headers=auth_headers)
        assert resp.status_code == 404

    async def test_non_admin_cannot_invite(
        self, client: AsyncClient, test_workspace: dict, second_user: dict
    ):
        # second_user is not a member at all: the workspace check 403s.
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites",
            json={"email": "third@example.com", "role": "member"},
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 403


class TestInviteeFlow:
    async def test_mine_preview_accept(
        self, client: AsyncClient, test_workspace: dict, second_user: dict, auth_headers: dict
    ):
        invite = await _make_invite(client, test_workspace["id"], auth_headers)
        token = invite["invite_token"]

        mine = await client.get("/api/v1/invites/mine", headers=second_user["auth_headers"])
        assert mine.status_code == 200, mine.text
        assert len(mine.json()) == 1
        assert mine.json()[0]["workspace_name"] == test_workspace["name"]

        preview = await client.get(f"/api/v1/invites/{token}", headers=second_user["auth_headers"])
        assert preview.status_code == 200, preview.text
        assert preview.json()["email"] == "other@example.com"
        assert preview.json()["workspace_name"] == test_workspace["name"]

        # The inviter's own account cannot accept an invite sent to someone else.
        wrong = await client.post(f"/api/v1/invites/{token}/accept", headers=auth_headers)
        assert wrong.status_code == 403

        accepted = await client.post(
            f"/api/v1/invites/{token}/accept", headers=second_user["auth_headers"]
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["user_id"] == second_user["id"]
        assert accepted.json()["role"] == "member"

        # Single use: the same token is dead now.
        again = await client.post(
            f"/api/v1/invites/{token}/accept", headers=second_user["auth_headers"]
        )
        assert again.status_code == 410

        mine_after = await client.get("/api/v1/invites/mine", headers=second_user["auth_headers"])
        assert mine_after.json() == []

    async def test_decline(
        self, client: AsyncClient, test_workspace: dict, auth_headers: dict
    ):
        third = await _third_user(client)
        invite = await _make_invite(
            client, test_workspace["id"], auth_headers, email="third@example.com"
        )
        resp = await client.post(
            f"/api/v1/invites/{invite['invite_token']}/decline",
            headers=third["auth_headers"],
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "declined"

        mine = await client.get("/api/v1/invites/mine", headers=third["auth_headers"])
        assert mine.json() == []

        # Declined is spent too.
        again = await client.post(
            f"/api/v1/invites/{invite['invite_token']}/accept",
            headers=third["auth_headers"],
        )
        assert again.status_code == 410

    async def test_expired_link_is_dead(
        self, client: AsyncClient, test_workspace: dict, second_user: dict,
        auth_headers: dict, db_session: FirestoreDB,
    ):
        invite = await _make_invite(client, test_workspace["id"], auth_headers)
        row = db_session.get("team_invites", invite["id"])
        row["expires_at"] = "2000-01-01T00:00:00+00:00"
        db_session.set("team_invites", invite["id"], row)

        preview = await client.get(
            f"/api/v1/invites/{invite['invite_token']}", headers=second_user["auth_headers"]
        )
        assert preview.status_code == 410
        accept = await client.post(
            f"/api/v1/invites/{invite['invite_token']}/accept",
            headers=second_user["auth_headers"],
        )
        assert accept.status_code == 410

    async def test_legacy_id_accept_binds_email(
        self, client: AsyncClient, test_workspace: dict, second_user: dict, auth_headers: dict
    ):
        invite = await _make_invite(client, test_workspace["id"], auth_headers)
        wrong = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites/accept",
            json={"invite_id": invite["id"]},
            headers=auth_headers,
        )
        assert wrong.status_code == 403
        ok = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites/accept",
            json={"invite_id": invite["id"]},
            headers=second_user["auth_headers"],
        )
        assert ok.status_code == 200, ok.text


class TestCancelInvite:
    async def test_cancel_scoped_to_workspace(
        self, client: AsyncClient, test_workspace: dict, auth_headers: dict
    ):
        invite = await _make_invite(client, test_workspace["id"], auth_headers)

        other_ws = await client.post(
            "/api/v1/workspaces/",
            json={"name": "Other Workspace"},
            headers=auth_headers,
        )
        assert other_ws.status_code in (200, 201), other_ws.text
        other_id = other_ws.json()["id"]

        # Cancelling from a different workspace must not touch the invite.
        cross = await client.post(
            f"/api/v1/workspaces/{other_id}/team/invites/{invite['id']}/cancel",
            headers=auth_headers,
        )
        assert cross.status_code == 404

        ok = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites/{invite['id']}/cancel",
            headers=auth_headers,
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["status"] == "cancelled"

        pending = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites", headers=auth_headers
        )
        assert pending.json() == []

    async def test_non_admin_cannot_cancel(
        self, client: AsyncClient, test_workspace: dict, second_user: dict, auth_headers: dict
    ):
        invite = await _make_invite(client, test_workspace["id"], auth_headers)
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites/{invite['id']}/cancel",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 403
