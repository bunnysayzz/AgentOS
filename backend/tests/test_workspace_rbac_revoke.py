"""RBAC revoke tests: who can remove or re-role whom, leaving,
invite revoke/resend, transfer, audit log, and immediate loss of
access (session and API key) after removal."""

import pytest

from tests.conftest import is_local_mode

pytestmark = pytest.mark.skipif(
    is_local_mode(), reason="one implicit user in local mode"
)


async def _make_user(client, email):
    token = f"firebase.{email}"
    resp = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    return {
        "id": data["id"],
        "email": data["email"],
        "auth_headers": {"Authorization": f"Bearer {token}"},
    }


async def _add(client, headers, ws_id, user_id, role):
    body = {"user_id": user_id, "role": role}
    if role == "admin":
        body["reauth_token"] = await _admin_grant_token(client, headers)
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/members",
        json=body,
        headers=headers,
    )

async def _admin_grant_token(client, headers):
    """Mint an admin_grant reauth token for the signed-in owner via
    the real reauth endpoint with a fresh Firebase sign-in."""
    import time

    from app.core import firebase as firebase_core
    from tests.conftest import fake_firebase_uid

    me = (await client.get("/api/v1/auth/me", headers=headers)).json()
    original = firebase_core.verify_firebase_token
    firebase_core.verify_firebase_token = lambda token: {
        "uid": fake_firebase_uid(me["email"]), "email": me["email"],
        "email_verified": True, "auth_time": time.time() - 10,
    }
    try:
        resp = await client.post(
            "/api/v1/users/me/reauth/verify",
            json={"purpose": "admin_grant", "method": "firebase",
                  "firebase_id_token": "fresh"},
            headers=headers,
        )
    finally:
        firebase_core.verify_firebase_token = original
    assert resp.status_code == 200, resp.text
    return resp.json()["reauth_token"]

    assert resp.status_code == 201, resp.text
    return resp.json()


async def _activity(client, headers, ws_id):
    resp = await client.get(
        f"/api/v1/workspaces/{ws_id}/team/activity", headers=headers
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


class TestWhoCanManageWhom:
    async def test_admin_can_remove_member_and_viewer(
        self, client, auth_headers, second_user, test_workspace
    ):
        third = await _make_user(client, "third@example.com")
        await _add(client, auth_headers, test_workspace["id"], second_user["id"], "admin")
        await _add(client, auth_headers, test_workspace["id"], third["id"], "viewer")
        resp = await client.delete(
            f"/api/v1/workspaces/{test_workspace['id']}/members/{third['id']}",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 204, resp.text

    async def test_admin_cannot_remove_or_demote_another_admin(
        self, client, auth_headers, second_user, test_workspace
    ):
        third = await _make_user(client, "third@example.com")
        await _add(client, auth_headers, test_workspace["id"], second_user["id"], "admin")
        await _add(client, auth_headers, test_workspace["id"], third["id"], "admin")
        resp = await client.delete(
            f"/api/v1/workspaces/{test_workspace['id']}/members/{third['id']}",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 403, resp.text
        resp = await client.patch(
            f"/api/v1/workspaces/{test_workspace['id']}/members/{third['id']}",
            json={"role": "viewer"},
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 403, resp.text
        # The owner still can.
        resp = await client.delete(
            f"/api/v1/workspaces/{test_workspace['id']}/members/{third['id']}",
            headers=auth_headers,
        )
        assert resp.status_code == 204, resp.text

    async def test_admin_cannot_remove_or_demote_self(
        self, client, auth_headers, second_user, test_workspace
    ):
        await _add(client, auth_headers, test_workspace["id"], second_user["id"], "admin")
        resp = await client.delete(
            f"/api/v1/workspaces/{test_workspace['id']}/members/{second_user['id']}",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 400, resp.text
        resp = await client.patch(
            f"/api/v1/workspaces/{test_workspace['id']}/members/{second_user['id']}",
            json={"role": "member"},
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 400, resp.text

    async def test_member_and_viewer_cannot_manage_members(
        self, client, auth_headers, second_user, test_workspace
    ):
        third = await _make_user(client, "third@example.com")
        await _add(client, auth_headers, test_workspace["id"], second_user["id"], "member")
        await _add(client, auth_headers, test_workspace["id"], third["id"], "viewer")
        for headers in (second_user["auth_headers"], third["auth_headers"]):
            resp = await client.delete(
                f"/api/v1/workspaces/{test_workspace['id']}/members/{third['id']}",
                headers=headers,
            )
            assert resp.status_code == 403, resp.text
            resp = await client.patch(
                f"/api/v1/workspaces/{test_workspace['id']}/members/{third['id']}",
                json={"role": "admin"},
                headers=headers,
            )
            assert resp.status_code == 403, resp.text


class TestRemovalRevokesAccess:
    async def test_removed_member_loses_session_and_api_key_access(
        self, client, auth_headers, second_user, test_workspace
    ):
        await _add(client, auth_headers, test_workspace["id"], second_user["id"], "admin")
        key = (
            await client.post(
                "/api/v1/api-keys/",
                json={"name": "member key"},
                headers=second_user["auth_headers"],
            )
        ).json()["full_key"]
        url = f"/api/v1/workspaces/{test_workspace['id']}"
        assert (await client.get(url, headers=second_user["auth_headers"])).status_code == 200
        # The key reaches the workspace over GraphQL (never REST).
        ws_q = {"query": f'{{ workspace(id: "{test_workspace["id"]}") {{ id }} }}'}
        body = (await client.post(
            "/graphql", json=ws_q, headers={"X-API-Key": key})).json()
        assert "errors" not in body, body

        resp = await client.delete(
            f"{url}/members/{second_user['id']}", headers=auth_headers
        )
        assert resp.status_code == 204, resp.text

        # Same session, same key: both stop reaching this workspace.
        assert (await client.get(url, headers=second_user["auth_headers"])).status_code == 403
        body = (await client.post(
            "/graphql", json=ws_q, headers={"X-API-Key": key})).json()
        assert body.get("errors"), body
        # Their own account and Personal workspace are untouched.
        assert (
            await client.get("/api/v1/workspaces/", headers=second_user["auth_headers"])
        ).status_code == 200

    async def test_removal_cancels_pending_invite_for_that_email(
        self, client, auth_headers, second_user, test_workspace
    ):
        invite = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/team/invites",
                json={"email": second_user["email"], "role": "member"},
                headers=auth_headers,
            )
        ).json()
        await _add(client, auth_headers, test_workspace["id"], second_user["id"], "member")
        await client.delete(
            f"/api/v1/workspaces/{test_workspace['id']}/members/{second_user['id']}",
            headers=auth_headers,
        )
        resp = await client.post(
            f"/api/v1/invites/{invite['invite_token']}/accept",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code in (404, 410), resp.text


class TestLeave:
    async def test_member_can_leave_and_loses_access(
        self, client, auth_headers, second_user, test_workspace
    ):
        await _add(client, auth_headers, test_workspace["id"], second_user["id"], "member")
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/leave",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 204, resp.text
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 403

    async def test_owner_cannot_leave(self, client, auth_headers, test_workspace):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/leave", headers=auth_headers
        )
        assert resp.status_code == 400, resp.text
        assert "Transfer ownership" in resp.json()["detail"]

    async def test_non_member_cannot_leave(
        self, client, second_user, test_workspace
    ):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/leave",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 403, resp.text


class TestTransfer:
    async def test_old_one_click_transfer_is_gone(
        self, client, auth_headers, second_user, test_workspace
    ):
        await _add(client, auth_headers, test_workspace["id"], second_user["id"], "member")
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/transfer",
            json={"user_id": second_user["id"]},
            headers=auth_headers,
        )
        # Reauth plus typed confirm are required now; nothing moved.
        assert resp.status_code == 422, resp.text
        members = (
            await client.get(
                f"/api/v1/workspaces/{test_workspace['id']}/members",
                headers=auth_headers,
            )
        ).json()
        roles = {m["user_id"]: m["role"] for m in members}
        assert roles[second_user["id"]] == "member"
        assert list(roles.values()).count("owner") == 1

    async def test_admin_cannot_transfer(
        self, client, auth_headers, second_user, test_workspace
    ):
        third = await _make_user(client, "third@example.com")
        await _add(client, auth_headers, test_workspace["id"], second_user["id"], "admin")
        await _add(client, auth_headers, test_workspace["id"], third["id"], "member")
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/transfer",
            json={"user_id": third["id"], "reauth_token": "x",
                  "confirm_workspace_name": test_workspace["name"],
                  "confirm_email": third["email"]},
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 403, resp.text


class TestInviteRevokeResend:
    async def _invite(self, client, headers, ws_id, email="new@example.com"):
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/team/invites",
            json={"email": email, "role": "member"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        return resp.json()

    async def test_revoke_kills_link_and_logs(
        self, client, auth_headers, test_workspace
    ):
        invite = await self._invite(client, auth_headers, test_workspace["id"])
        invitee = await _make_user(client, "new@example.com")
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites/{invite['id']}/cancel",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        resp = await client.post(
            f"/api/v1/invites/{invite['invite_token']}/accept",
            headers=invitee["auth_headers"],
        )
        assert resp.status_code in (404, 410), resp.text
        actions = [a["action"] for a in await _activity(client, auth_headers, test_workspace["id"])]
        assert "invite_revoked" in actions

    async def test_resend_issues_fresh_link_and_kills_old(
        self, client, auth_headers, test_workspace
    ):
        invite = await self._invite(client, auth_headers, test_workspace["id"])
        invitee = await _make_user(client, "new@example.com")
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites/{invite['id']}/resend",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        fresh = resp.json()
        assert fresh["invite_token"] != invite["invite_token"]
        resp = await client.post(
            f"/api/v1/invites/{invite['invite_token']}/accept",
            headers=invitee["auth_headers"],
        )
        assert resp.status_code == 404, resp.text
        resp = await client.post(
            f"/api/v1/invites/{fresh['invite_token']}/accept",
            headers=invitee["auth_headers"],
        )
        assert resp.status_code == 200, resp.text
        actions = [a["action"] for a in await _activity(client, auth_headers, test_workspace["id"])]
        assert "invite_resent" in actions

    async def test_resend_revoked_invite_fails(
        self, client, auth_headers, test_workspace
    ):
        invite = await self._invite(client, auth_headers, test_workspace["id"])
        await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites/{invite['id']}/cancel",
            headers=auth_headers,
        )
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites/{invite['id']}/resend",
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text

    async def test_member_cannot_revoke_or_resend(
        self, client, auth_headers, second_user, test_workspace
    ):
        await _add(client, auth_headers, test_workspace["id"], second_user["id"], "member")
        invite = await self._invite(client, auth_headers, test_workspace["id"])
        for verb in ("cancel", "resend"):
            resp = await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/team/invites/{invite['id']}/{verb}",
                headers=second_user["auth_headers"],
            )
            assert resp.status_code == 403, resp.text


class TestAuditLog:
    async def test_remove_and_role_change_are_logged(
        self, client, auth_headers, second_user, test_workspace
    ):
        await _add(client, auth_headers, test_workspace["id"], second_user["id"], "viewer")
        await client.patch(
            f"/api/v1/workspaces/{test_workspace['id']}/members/{second_user['id']}",
            json={"role": "member"},
            headers=auth_headers,
        )
        await client.delete(
            f"/api/v1/workspaces/{test_workspace['id']}/members/{second_user['id']}",
            headers=auth_headers,
        )
        entries = await _activity(client, auth_headers, test_workspace["id"])
        actions = [a["action"] for a in entries]
        assert "member_added" in actions
        assert "role_changed" in actions
        assert "member_removed" in actions
        removed = next(a for a in entries if a["action"] == "member_removed")
        assert second_user["email"] in removed["details"]

    async def test_members_list_carries_last_active(
        self, client, auth_headers, second_user, test_workspace
    ):
        await _add(client, auth_headers, test_workspace["id"], second_user["id"], "member")
        members = (
            await client.get(
                f"/api/v1/workspaces/{test_workspace['id']}/members",
                headers=auth_headers,
            )
        ).json()
        row = next(m for m in members if m["user_id"] == second_user["id"])
        assert "last_active_at" in row
