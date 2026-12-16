"""Account pre-claim hole: unverified email must claim nothing.

Before this, auth_service found or created the account by email,
overwrote firebase_uid/oidc_sub with whatever subject arrived, and
never required a verified email. Anyone could register an unverified
account with someone else's address and take their invite or the
admin seat, or link an SSO identity they control onto a victim
account. Now: verified claim required to create, link, accept an
invite, or claim admin; provider subject binds immutably; missing
SSO email_verified means unverified; local signup is unverified and
never admin by email match.
"""

import pytest

from app.core import deployment as deployment_module
from app.core.config import settings
from app.services import auth_service, team_service
from app.services.workspace_service import WorkspaceError


def _fb(email="victim@example.com", uid="uid-1", verified=True):
    claims = {"uid": uid, "email": email, "name": "Victim"}
    if verified is not None:
        claims["email_verified"] = verified
    return claims


def _sso(email="victim@example.com", sub="sub-1", verified=True,
         issuer="https://idp.example.com"):
    claims = {"email": email, "name": "Victim", "sub": sub, "issuer": issuer}
    if verified is not None:
        claims["email_verified"] = verified
    return claims


class TestUnverifiedCreatesNothing:
    def test_firebase_unverified_refused(self, db_session):
        with pytest.raises(auth_service.EmailNotVerifiedError):
            auth_service.get_or_create_user_from_firebase(
                db_session, _fb(verified=False)
            )
        assert db_session.query("users", "email", "victim@example.com") == []

    def test_firebase_missing_claim_refused(self, db_session):
        with pytest.raises(auth_service.EmailNotVerifiedError):
            auth_service.get_or_create_user_from_firebase(
                db_session, _fb(verified=None)
            )
        assert db_session.query("users", "email", "victim@example.com") == []

    def test_sso_missing_claim_is_unverified(self, db_session):
        with pytest.raises(auth_service.EmailNotVerifiedError):
            auth_service.get_or_create_user_from_sso(
                db_session, _sso(verified=None)
            )
        assert db_session.query("users", "email", "victim@example.com") == []

    def test_sso_false_claim_refused(self, db_session):
        with pytest.raises(auth_service.EmailNotVerifiedError):
            auth_service.get_or_create_user_from_sso(
                db_session, _sso(verified=False)
            )

    def test_sso_string_true_claim_accepted(self, db_session):
        # Some IdPs send the string form; that one spelling counts.
        user = auth_service.get_or_create_user_from_sso(
            db_session, _sso(verified="true")
        )
        assert user["is_verified"] is True
        assert user["oidc_sub"] == "sub-1"

    def test_unverified_cannot_link_onto_existing_account(self, db_session):
        owner = auth_service.get_or_create_user_from_firebase(db_session, _fb())
        with pytest.raises(auth_service.EmailNotVerifiedError):
            auth_service.get_or_create_user_from_sso(
                db_session, _sso(sub="attacker-sub", verified=False)
            )
        stored = db_session.get("users", owner["id"])
        assert not stored.get("oidc_sub")
        assert stored["firebase_uid"] == "uid-1"


class TestSubjectBinding:
    def test_same_subject_relogin_ok(self, db_session):
        first = auth_service.get_or_create_user_from_firebase(db_session, _fb())
        again = auth_service.get_or_create_user_from_firebase(db_session, _fb())
        assert again["id"] == first["id"]
        assert again["is_verified"] is True

    def test_different_firebase_uid_refused_not_overwritten(self, db_session):
        owner = auth_service.get_or_create_user_from_firebase(db_session, _fb())
        with pytest.raises(auth_service.ProviderSubjectMismatchError):
            auth_service.get_or_create_user_from_firebase(
                db_session, _fb(uid="uid-attacker")
            )
        stored = db_session.get("users", owner["id"])
        assert stored["firebase_uid"] == "uid-1"

    def test_same_uid_different_email_refused(self, db_session):
        auth_service.get_or_create_user_from_firebase(db_session, _fb())
        with pytest.raises(auth_service.ProviderSubjectMismatchError):
            auth_service.get_or_create_user_from_firebase(
                db_session, _fb(email="other@example.com")
            )
        assert db_session.query("users", "email", "other@example.com") == []

    def test_verified_sso_links_once_then_binds(self, db_session):
        owner = auth_service.get_or_create_user_from_firebase(db_session, _fb())
        linked = auth_service.get_or_create_user_from_sso(db_session, _sso())
        assert linked["id"] == owner["id"]
        assert linked["oidc_sub"] == "sub-1"
        with pytest.raises(auth_service.ProviderSubjectMismatchError):
            auth_service.get_or_create_user_from_sso(
                db_session, _sso(sub="sub-attacker")
            )
        stored = db_session.get("users", owner["id"])
        assert stored["oidc_sub"] == "sub-1"

    def test_same_sub_different_issuer_refused(self, db_session):
        auth_service.get_or_create_user_from_sso(db_session, _sso())
        with pytest.raises(auth_service.ProviderSubjectMismatchError):
            auth_service.get_or_create_user_from_sso(
                db_session, _sso(issuer="https://evil-idp.example.com")
            )

    def test_verified_link_onto_unverified_local_refused(self, db_session):
        # Attacker pre-claims the email with a local password; the real
        # owner arriving verified must not inherit that account (the
        # attacker password would still work), and the attacker must
        # not gain a verified account.
        auth_service.create_local_user(
            db_session, "first@example.com", "Str0ng-pass!"
        )
        auth_service.create_local_user(
            db_session, "victim@example.com", "Str0ng-pass!"
        )
        with pytest.raises(auth_service.ProviderSubjectMismatchError):
            auth_service.get_or_create_user_from_firebase(db_session, _fb())
        rows = db_session.query("users", "email", "victim@example.com")
        assert len(rows) == 1
        assert rows[0]["is_verified"] is False
        assert not rows[0].get("firebase_uid")


class TestAdminClaim:
    def test_unverified_admin_email_not_promoted(self, db_session, monkeypatch):
        monkeypatch.setattr(settings, "FIRST_SUPERUSER_EMAIL", "boss@example.com")
        with pytest.raises(auth_service.EmailNotVerifiedError):
            auth_service.get_or_create_user_from_firebase(
                db_session, _fb(email="boss@example.com", verified=False)
            )
        assert db_session.query("users", "email", "boss@example.com") == []

    def test_verified_admin_email_promoted(self, db_session, monkeypatch):
        monkeypatch.setattr(settings, "FIRST_SUPERUSER_EMAIL", "boss@example.com")
        user = auth_service.get_or_create_user_from_firebase(
            db_session, _fb(email="boss@example.com")
        )
        assert user["is_superuser"] is True
        assert user["is_verified"] is True

    def test_local_signup_with_admin_email_not_admin(self, db_session, monkeypatch):
        monkeypatch.setattr(settings, "FIRST_SUPERUSER_EMAIL", "boss@example.com")
        auth_service.create_local_user(
            db_session, "first@example.com", "Str0ng-pass!"
        )
        user = auth_service.create_local_user(
            db_session, "boss@example.com", "Str0ng-pass!"
        )
        assert user["is_superuser"] is False
        assert user["is_verified"] is False

    def test_local_admin_email_no_closed_registration_bypass(self, db_session):
        auth_service.create_local_user(
            db_session, "first@example.com", "Str0ng-pass!"
        )
        db_session.set(
            deployment_module.DEPLOYMENT_SETTINGS,
            deployment_module.DEPLOYMENT_DOC_ID,
            {"registration_open": False, "admin_email": "boss@example.com"},
        )
        with pytest.raises(auth_service.RegistrationClosedError):
            auth_service.create_local_user(
                db_session, "boss@example.com", "Str0ng-pass!"
            )

    def test_operator_claimed_local_admin(self, db_session):
        auth_service.create_local_user(
            db_session, "first@example.com", "Str0ng-pass!"
        )
        db_session.set(
            deployment_module.DEPLOYMENT_SETTINGS,
            deployment_module.DEPLOYMENT_DOC_ID,
            {"registration_open": False},
        )
        user = auth_service.create_local_user(
            db_session,
            "boss@example.com",
            "Str0ng-pass!",
            operator_claimed=True,
        )
        assert user["is_superuser"] is True
        assert user["is_verified"] is True

    async def test_setup_unverified_id_token_refused_before_saving(
        self, client, monkeypatch
    ):
        from app.api import admin as admin_module
        from tests.conftest import fake_verify_firebase_token

        monkeypatch.setattr(
            admin_module, "verify_firebase_token", fake_verify_firebase_token
        )
        monkeypatch.setenv("AGENTOS_SETUP_TOKEN", "setup-test-token")
        resp = await client.post(
            "/api/v1/admin/setup",
            json={
                "admin_email": "boss@example.com",
                "setup_token": "setup-test-token",
                "id_token": "firebase.boss@example.com:Boss!unverified",
            },
        )
        assert resp.status_code == 403, resp.text
        assert "verified" in resp.text.lower()
        # Nothing was saved: setup is still available for the real admin.
        status = await client.get("/api/v1/admin/setup/status")
        assert status.json()["setup_available"] is True


class TestInviteAccept:
    def _invite(self, db_session, workspace, email="invited@example.com"):
        return team_service.create_invite(
            db_session, workspace["id"], email, role="member",
            invited_by=workspace["owner_id"],
        )

    def test_unverified_accept_by_id_refused(
        self, db_session, test_workspace
    ):
        invite = self._invite(db_session, test_workspace)
        attacker = {
            "id": "attacker-1",
            "email": "invited@example.com",
            "is_verified": False,
        }
        with pytest.raises(WorkspaceError) as exc:
            team_service.accept_invite(db_session, invite["id"], attacker)
        assert exc.value.status_code == 403
        row = db_session.get("team_invites", invite["id"])
        assert row["status"] == "pending"

    def test_verified_accept_by_id_ok(self, db_session, test_workspace, second_user):
        invite = self._invite(
            db_session, test_workspace["id"], email=second_user["email"]
        )
        user = {**second_user, "is_verified": True}
        membership = team_service.accept_invite(db_session, invite["id"], user)
        assert membership["user_id"] == second_user["id"]

    def test_unverified_external_token_accept_refused(
        self, db_session, test_workspace
    ):
        invite = self._invite(db_session, test_workspace)
        attacker = {
            "id": "attacker-1",
            "email": "invited@example.com",
            "is_verified": False,
        }
        with pytest.raises(WorkspaceError) as exc:
            team_service.accept_invite_by_token(
                db_session, invite["invite_token"], attacker
            )
        assert exc.value.status_code == 403

    def test_local_invitee_verifies_with_invite_token(
        self, db_session, test_workspace
    ):
        # Local accounts have no mail verification; the invite link
        # token plus the matching email is the proof, and accepting
        # marks the account verified.
        auth_service.create_local_user(
            db_session, "first@example.com", "Str0ng-pass!"
        )
        invitee = auth_service.create_local_user(
            db_session, "invited@example.com", "Str0ng-pass!"
        )
        assert invitee["is_verified"] is False
        invite = self._invite(db_session, test_workspace)
        membership = team_service.accept_invite_by_token(
            db_session, invite["invite_token"], invitee
        )
        assert membership["user_id"] == invitee["id"]
        stored = db_session.get("users", invitee["id"])
        assert stored["is_verified"] is True
