"""Member role, invite and ownership transfer security hardening.

Only the owner grants admin (with fresh reauth) or starts an
ownership transfer. Admins invite and manage viewers/members only.
Transfer is multi-step: reauth plus typed confirm, new owner
accepts, 24 hour cooling, then it completes. Instant transfer is
gone from REST, GraphQL and the service layer.
"""

import time
from datetime import datetime, timedelta, timezone

import pytest

from app.core import firebase as firebase_core
from app.core.collections import TEAM_INVITES, WORKSPACES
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
        "id": data["id"], "email": data["email"],
        "auth_headers": {"Authorization": f"Bearer {token}"},
    }


async def _reauth(client, headers, monkeypatch, purpose, email="test@example.com"):
    from tests.conftest import fake_firebase_uid

    monkeypatch.setattr(
        firebase_core, "verify_firebase_token",
        lambda token: {"uid": fake_firebase_uid(email), "email": email,
                       "email_verified": True,
                       "auth_time": time.time() - 10},
    )
    resp = await client.post(
        "/api/v1/users/me/reauth/verify",
        json={"purpose": purpose, "method": "firebase",
              "firebase_id_token": "fresh"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["reauth_token"]


async def _add(client, headers, ws_id, user_id, role, monkeypatch=None):
    body = {"user_id": user_id, "role": role}
    if role == "admin":
        body["reauth_token"] = await _reauth(
            client, headers, monkeypatch, "admin_grant")
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/members", json=body, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _roles(client, headers, ws_id):
    resp = await client.get(
        f"/api/v1/workspaces/{ws_id}/members", headers=headers)
    assert resp.status_code == 200, resp.text
    return {m["user_id"]: m["role"] for m in resp.json()}


async def _activity(client, headers, ws_id):
    resp = await client.get(
        f"/api/v1/workspaces/{ws_id}/team/activity", headers=headers)
    assert resp.status_code == 200, resp.text
    return [a["action"] for a in resp.json()]


class TestAdminGrant:
    async def test_admin_cannot_promote_member_to_admin(
        self, client, auth_headers, second_user, test_workspace, monkeypatch
    ):
        third = await _make_user(client, "third@example.com")
        await _add(client, auth_headers, test_workspace["id"],
                   second_user["id"], "admin", monkeypatch)
        await _add(client, auth_headers, test_workspace["id"],
                   third["id"], "member")
        for url in (
            f"/api/v1/workspaces/{test_workspace['id']}/members/{third['id']}",
            f"/api/v1/workspaces/{test_workspace['id']}/team/members/{third['id']}/role",
        ):
            resp = await client.patch(
                url, json={"role": "admin"},
                headers=second_user["auth_headers"])
            assert resp.status_code == 403, resp.text
        roles = await _roles(client, auth_headers, test_workspace["id"])
        assert roles[third["id"]] == "member"
        assert "escalation_blocked" in await _activity(
            client, auth_headers, test_workspace["id"])

    async def test_admin_cannot_add_or_invite_admin(
        self, client, auth_headers, second_user, test_workspace, monkeypatch
    ):
        third = await _make_user(client, "third@example.com")
        await _add(client, auth_headers, test_workspace["id"],
                   second_user["id"], "admin", monkeypatch)
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": third["id"], "role": "admin"},
            headers=second_user["auth_headers"])
        assert resp.status_code == 403, resp.text
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites",
            json={"email": "new@example.com", "role": "admin"},
            headers=second_user["auth_headers"])
        assert resp.status_code == 403, resp.text
        # Member invite by admin still works.
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites",
            json={"email": "new@example.com", "role": "member"},
            headers=second_user["auth_headers"])
        assert resp.status_code == 200, resp.text

    async def test_owner_admin_grant_needs_purpose_reauth(
        self, client, auth_headers, second_user, test_workspace, monkeypatch
    ):
        await _add(client, auth_headers, test_workspace["id"],
                   second_user["id"], "member")
        url = f"/api/v1/workspaces/{test_workspace['id']}/members/{second_user['id']}"
        resp = await client.patch(url, json={"role": "admin"},
                                  headers=auth_headers)
        assert resp.status_code == 403, resp.text
        # A token for another purpose does not count.
        wrong = await _reauth(client, auth_headers, monkeypatch, "export")
        resp = await client.patch(
            url, json={"role": "admin", "reauth_token": wrong},
            headers=auth_headers)
        assert resp.status_code == 403, resp.text
        token = await _reauth(client, auth_headers, monkeypatch, "admin_grant")
        resp = await client.patch(
            url, json={"role": " Admin ", "reauth_token": token},
            headers=auth_headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["role"] == "admin"

    async def test_owner_invite_admin_needs_reauth_and_admin_cannot_resend_it(
        self, client, auth_headers, second_user, test_workspace, monkeypatch
    ):
        await _add(client, auth_headers, test_workspace["id"],
                   second_user["id"], "admin", monkeypatch)
        url = f"/api/v1/workspaces/{test_workspace['id']}/team/invites"
        resp = await client.post(
            url, json={"email": "boss@example.com", "role": "admin"},
            headers=auth_headers)
        assert resp.status_code == 403, resp.text
        token = await _reauth(client, auth_headers, monkeypatch, "admin_grant")
        resp = await client.post(
            url, json={"email": "boss@example.com", "role": "admin",
                       "reauth_token": token},
            headers=auth_headers)
        assert resp.status_code == 200, resp.text
        invite = resp.json()
        assert "token_hash" not in invite
        for verb in ("resend", "cancel"):
            resp = await client.post(
                f"{url}/{invite['id']}/{verb}",
                headers=second_user["auth_headers"])
            assert resp.status_code == 403, resp.text

    async def test_mass_assignment_and_owner_role_rejected(
        self, client, auth_headers, second_user, test_workspace
    ):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": second_user["id"], "role": "member",
                  "is_superuser": True},
            headers=auth_headers)
        assert resp.status_code == 422, resp.text
        await _add(client, auth_headers, test_workspace["id"],
                   second_user["id"], "member")
        resp = await client.patch(
            f"/api/v1/workspaces/{test_workspace['id']}/members/{second_user['id']}",
            json={"role": "owner"}, headers=auth_headers)
        assert resp.status_code in (400, 422), resp.text
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites",
            json={"email": "x@example.com", "role": " OWNER "},
            headers=auth_headers)
        assert resp.status_code == 422, resp.text


class TestInviteHardening:
    async def test_member_cannot_list_invites_or_activity(
        self, client, auth_headers, second_user, test_workspace
    ):
        await _add(client, auth_headers, test_workspace["id"],
                   second_user["id"], "member")
        for path in ("team/invites", "team/activity"):
            resp = await client.get(
                f"/api/v1/workspaces/{test_workspace['id']}/{path}",
                headers=second_user["auth_headers"])
            assert resp.status_code == 403, resp.text

    async def test_invite_existing_member_and_personal_blocked(
        self, client, auth_headers, second_user, test_workspace
    ):
        await _add(client, auth_headers, test_workspace["id"],
                   second_user["id"], "member")
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites",
            json={"email": second_user["email"], "role": "member"},
            headers=auth_headers)
        assert resp.status_code == 409, resp.text
        workspaces = (await client.get(
            "/api/v1/workspaces/", headers=auth_headers)).json()
        personal = next(w for w in workspaces if w.get("is_personal"))
        resp = await client.post(
            f"/api/v1/workspaces/{personal['id']}/team/invites",
            json={"email": "new@example.com", "role": "member"},
            headers=auth_headers)
        assert resp.status_code == 400, resp.text

    async def test_cross_workspace_invite_id_404(
        self, client, auth_headers, test_workspace
    ):
        other = (await client.post(
            "/api/v1/workspaces/", json={"name": "Other Ws"},
            headers=auth_headers)).json()
        invite = (await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites",
            json={"email": "new@example.com", "role": "member"},
            headers=auth_headers)).json()
        resp = await client.post(
            f"/api/v1/workspaces/{other['id']}/team/invites/{invite['id']}/cancel",
            headers=auth_headers)
        assert resp.status_code == 404, resp.text

    async def test_pending_invite_cap(
        self, client, auth_headers, test_workspace, db_session
    ):
        from app.core.db import stamp
        from app.services.team_service import INVITE_PENDING_CAP

        for i in range(INVITE_PENDING_CAP):
            db_session.add(TEAM_INVITES, stamp({
                "workspace_id": test_workspace["id"],
                "email": f"cap{i}@example.com", "role": "member",
                "status": "pending", "token_hash": f"hash{i}",
                "expires_at": (datetime.now(timezone.utc)
                               + timedelta(days=1)).isoformat(),
            }))
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites",
            json={"email": "one-more@example.com", "role": "member"},
            headers=auth_headers)
        assert resp.status_code == 429, resp.text

    async def test_accept_is_single_use(
        self, client, auth_headers, test_workspace, db_session
    ):
        invite = (await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/team/invites",
            json={"email": "joiner@example.com", "role": "member"},
            headers=auth_headers)).json()
        joiner = await _make_user(client, "joiner@example.com")
        resp = await client.post(
            f"/api/v1/invites/{invite['invite_token']}/accept",
            headers=joiner["auth_headers"])
        assert resp.status_code == 200, resp.text
        row = db_session.get(TEAM_INVITES, invite["id"])
        assert row["status"] == "accepted"
        resp = await client.post(
            f"/api/v1/invites/{invite['invite_token']}/accept",
            headers=joiner["auth_headers"])
        assert resp.status_code == 410, resp.text


class TestDemotionScopesDown:
    async def test_demoted_admin_key_loses_admin_endpoints(
        self, client, auth_headers, second_user, test_workspace, monkeypatch
    ):
        await _add(client, auth_headers, test_workspace["id"],
                   second_user["id"], "admin", monkeypatch)
        key = (await client.post(
            "/api/v1/api-keys/",
            json={"name": "admin key", "scopes": ["read", "write", "admin"]},
            headers=second_user["auth_headers"])).json()["full_key"]
        # Keys authenticate on GraphQL only; REST refuses them outright.
        invites_q = (
            f'{{ invites(workspaceId: "{test_workspace["id"]}") '
            "{ totalCount } }"
        )
        body = (await client.post(
            "/graphql", json={"query": invites_q},
            headers={"X-API-Key": key})).json()
        assert "errors" not in body, body
        resp = await client.patch(
            f"/api/v1/workspaces/{test_workspace['id']}/members/{second_user['id']}",
            json={"role": "member"}, headers=auth_headers)
        assert resp.status_code == 200, resp.text
        # Same key, same session: admin surfaces close, read stays.
        body = (await client.post(
            "/graphql", json={"query": invites_q},
            headers={"X-API-Key": key})).json()
        assert body.get("errors"), body
        body = (await client.post(
            "/graphql",
            json={"query": f'{{ workspace(id: "{test_workspace["id"]}") {{ id }} }}'},
            headers={"X-API-Key": key})).json()
        assert "errors" not in body, body


async def _start_transfer(client, headers, ws, target, monkeypatch, **over):
    body = {
        "user_id": target["id"],
        "reauth_token": await _reauth(
            client, headers, monkeypatch, "ownership_transfer"),
        "confirm_workspace_name": ws["name"],
        "confirm_email": target["email"],
        "revoke_old_owner_keys": True,
    }
    body.update(over)
    return await client.post(
        f"/api/v1/workspaces/{ws['id']}/transfer", json=body, headers=headers)


class TestTransfer:
    async def test_old_one_click_body_cannot_transfer(
        self, client, auth_headers, second_user, test_workspace
    ):
        await _add(client, auth_headers, test_workspace["id"],
                   second_user["id"], "member")
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/transfer",
            json={"user_id": second_user["id"]}, headers=auth_headers)
        assert resp.status_code == 422, resp.text
        roles = await _roles(client, auth_headers, test_workspace["id"])
        assert roles[second_user["id"]] == "member"

    async def test_full_flow_accept_cooling_complete(
        self, client, auth_headers, second_user, test_workspace,
        monkeypatch, db_session
    ):
        await _add(client, auth_headers, test_workspace["id"],
                   second_user["id"], "member")
        key = (await client.post(
            "/api/v1/api-keys/", json={"name": "owner key"},
            headers=auth_headers)).json()["full_key"]
        review = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/transfer/review",
            headers=auth_headers)
        assert review.status_code == 200, review.text
        assert review.json()["cooling_hours"] == 24
        assert any(k["name"] == "owner key" for k in review.json()["api_keys"])

        # Typed confirmations must match exactly.
        resp = await _start_transfer(
            client, auth_headers, test_workspace, second_user, monkeypatch,
            confirm_workspace_name="Wrong Name")
        assert resp.status_code == 400, resp.text
        resp = await _start_transfer(
            client, auth_headers, test_workspace, second_user, monkeypatch)
        assert resp.status_code == 200, resp.text
        assert resp.json()["transfer"]["status"] == "pending_accept"
        # Nothing moved yet, and a second pending transfer is refused.
        roles = await _roles(client, auth_headers, test_workspace["id"])
        assert roles[second_user["id"]] == "member"
        resp = await _start_transfer(
            client, auth_headers, test_workspace, second_user, monkeypatch)
        assert resp.status_code == 409, resp.text
        # Only the named new owner can accept.
        third = await _make_user(client, "third@example.com")
        await _add(client, auth_headers, test_workspace["id"],
                   third["id"], "member")
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/transfer/accept",
            headers=third["auth_headers"])
        assert resp.status_code == 403, resp.text
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/transfer/accept",
            headers=second_user["auth_headers"])
        assert resp.status_code == 200, resp.text
        assert resp.json()["transfer"]["status"] == "cooling"
        # No owner powers early: still a member during cooling.
        roles = await _roles(client, auth_headers, test_workspace["id"])
        assert roles[second_user["id"]] == "member"
        assert list(roles.values()).count("owner") == 1

        # Fast-forward cooling; completion is lazy on next access.
        row = db_session.get(WORKSPACES, test_workspace["id"])
        row["ownership_transfer"]["completes_at"] = (
            datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        db_session.set(WORKSPACES, row["id"], row)
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}",
            headers=second_user["auth_headers"])
        assert resp.status_code == 200, resp.text
        roles = await _roles(client, second_user["auth_headers"],
                             test_workspace["id"])
        assert roles[second_user["id"]] == "owner"
        assert list(roles.values()).count("owner") == 1
        # Old owner keys revoked as chosen at initiation: the key no
        # longer reaches the workspace over GraphQL either.
        body = (await client.post(
            "/graphql",
            json={"query": f'{{ workspace(id: "{test_workspace["id"]}") {{ id }} }}'},
            headers={"X-API-Key": key})).json()
        assert body.get("errors"), body
        actions = await _activity(
            client, second_user["auth_headers"], test_workspace["id"])
        for action in ("ownership_transfer_initiated",
                       "ownership_transfer_accepted",
                       "ownership_transfer_completed"):
            assert action in actions

    async def test_decline_and_cancel_keep_owner(
        self, client, auth_headers, second_user, test_workspace, monkeypatch
    ):
        await _add(client, auth_headers, test_workspace["id"],
                   second_user["id"], "member")
        resp = await _start_transfer(
            client, auth_headers, test_workspace, second_user, monkeypatch)
        assert resp.status_code == 200, resp.text
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/transfer/decline",
            headers=second_user["auth_headers"])
        assert resp.status_code == 200, resp.text
        resp = await _start_transfer(
            client, auth_headers, test_workspace, second_user, monkeypatch)
        assert resp.status_code == 200, resp.text
        await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/transfer/accept",
            headers=second_user["auth_headers"])
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/transfer/cancel",
            headers=auth_headers)
        assert resp.status_code == 200, resp.text
        roles = await _roles(client, auth_headers, test_workspace["id"])
        assert roles[second_user["id"]] == "member"
        actions = await _activity(client, auth_headers, test_workspace["id"])
        assert "ownership_transfer_declined" in actions
        assert "ownership_transfer_cancelled" in actions

    async def test_admin_cannot_start_transfer_and_personal_blocked(
        self, client, auth_headers, second_user, test_workspace, monkeypatch
    ):
        third = await _make_user(client, "third@example.com")
        await _add(client, auth_headers, test_workspace["id"],
                   second_user["id"], "admin", monkeypatch)
        await _add(client, auth_headers, test_workspace["id"],
                   third["id"], "member")
        token = await _reauth(
            client, second_user["auth_headers"], monkeypatch,
            "ownership_transfer", email=second_user["email"])
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/transfer",
            json={"user_id": third["id"], "reauth_token": token,
                  "confirm_workspace_name": test_workspace["name"],
                  "confirm_email": third["email"]},
            headers=second_user["auth_headers"])
        assert resp.status_code == 403, resp.text
        workspaces = (await client.get(
            "/api/v1/workspaces/", headers=auth_headers)).json()
        personal = next(w for w in workspaces if w.get("is_personal"))
        resp = await _start_transfer(
            client, auth_headers, personal, second_user, monkeypatch)
        assert resp.status_code == 400, resp.text


class TestGraphQLParity:
    async def test_graphql_role_change_same_rules(
        self, client, auth_headers, second_user, test_workspace, monkeypatch
    ):
        await _add(client, auth_headers, test_workspace["id"],
                   second_user["id"], "member")

        async def gql(headers, extra=""):
            resp = await client.post(
                "/graphql",
                json={"query": f'''mutation {{
                  updateMemberRole(workspaceId: "{test_workspace["id"]}",
                    userId: "{second_user["id"]}", role: "admin"{extra}) {{
                    userId role }} }}'''},
                headers=headers)
            assert resp.status_code == 200, resp.text
            return resp.json()

        # Owner without reauth: blocked, same as REST.
        body = await gql(auth_headers)
        assert body.get("errors"), body
        token = await _reauth(client, auth_headers, monkeypatch, "admin_grant")
        body = await gql(auth_headers, f', reauthToken: "{token}"')
        assert body["data"]["updateMemberRole"]["role"] == "admin", body
