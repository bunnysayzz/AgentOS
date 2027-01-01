"""Hosted free tier phases 2-4, demo-only gated.

Gate proof first: outside demo/hosted mode the hosted endpoints
404, caps do not bind even with switches stored on, and
registration behaves as before. Inside hosted mode with switches
off, signup and credits stay closed. Switches on in tests only,
with readiness faked by operator attestation, never on live.
"""

import pytest

from app.core import deployment
from app.core.collections import (
    AGENTS,
    HOSTED_SIGNUPS,
    TOOLS,
    USERS,
    WORKFLOWS,
    WORKSPACES,
)
from app.core.config import settings
from app.core.db import FirestoreDB, stamp
from app.services import auth_service, hosted_caps, hosted_service


def _db(firestore_client):
    return FirestoreDB(client=firestore_client)


def _set_mode(db, mode):
    doc = deployment.raw_stored_doc(db)
    doc["mode"] = mode
    db.set(deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID, doc)


def _open_signup(db, monkeypatch, **plan):
    """Hosted mode, signup on, readiness attested for the test."""
    _set_mode(db, "demo")
    monkeypatch.setattr(settings, "AGENTOS_HOSTED_PERSISTENT_STORAGE", True)
    patch = {"switches": {"hosted_signup_enabled": True}}
    if plan:
        patch["plan_caps"] = plan
    hosted_caps.update_caps(db, patch)


class TestGateProof:
    @pytest.mark.parametrize("mode", ["shared", "server", "local"])
    def test_caps_inert_outside_hosted_mode(self, firestore_client, mode):
        db = _db(firestore_client)
        _set_mode(db, mode)
        hosted_caps.update_caps(db, {
            "switches": {
                "hosted_signup_enabled": True,
                "free_credits_enabled": True,
            },
            "plan_caps": {"daily_spend_usd": 0.0},
        })
        caps = hosted_caps.get_caps(db)
        assert hosted_caps.credits_active(caps, db) is False
        assert hosted_caps.signup_active(caps, db) is False
        assert hosted_caps.hosted_live(db) is False
        # Tool volume caps do not bind either.
        tool = {"slug": "web-search", "tool_type": "builtin"}
        for _ in range(30):
            assert hosted_service.check_and_record_tool_call(db, tool, "u1") is None

    async def test_hosted_endpoints_404_outside_hosted(
        self, client, auth_headers, firestore_client
    ):
        db = _db(firestore_client)
        _set_mode(db, "shared")
        for path in (
            "/api/v1/hosted/usage",
            "/api/v1/hosted/tool-samples",
            "/api/v1/admin/hosted-caps",
            "/api/v1/admin/hosted-metrics",
            "/api/v1/admin/hosted-waitlist",
        ):
            resp = await client.get(path, headers=auth_headers)
            assert resp.status_code == 404, path
        resp = await client.post(
            "/api/v1/hosted/waitlist", json={"email": "a@example.com"}
        )
        assert resp.status_code == 404

    def test_registration_unchanged_outside_hosted(self, firestore_client):
        db = _db(firestore_client)
        _set_mode(db, "server")
        deployment.save_stored_settings(db, {"registration_open": False})
        # Registration closed, hosted switches stored on
        # do not open it on self-host.
        hosted_caps.update_caps(
            db, {"switches": {"hosted_signup_enabled": True}}
        )
        # Operator bootstraps first (existing server behavior), then
        # registration is closed for everyone else.
        auth_service.create_local_user(
            db, "boss@example.com", "Str0ng-pass!", signup_ip="1.2.3.4"
        )
        with pytest.raises(auth_service.RegistrationClosedError):
            auth_service.create_local_user(
                db, "new@example.com", "Str0ng-pass!", signup_ip="1.2.3.4"
            )
        # Operator opens registration the normal way: signup works,
        # no hosted ledger row is written.
        deployment.save_stored_settings(db, {"registration_open": True})
        user = auth_service.create_local_user(
            db, "new@example.com", "Str0ng-pass!", signup_ip="1.2.3.4"
        )
        assert user["email"] == "new@example.com"
        assert db.query(HOSTED_SIGNUPS) == []

    def test_switches_off_signup_closed_in_hosted(self, firestore_client):
        db = _db(firestore_client)
        _set_mode(db, "demo")
        # Even with generic registration open, hosted signup switch
        # off means closed.
        deployment.save_stored_settings(db, {"registration_open": True})
        with pytest.raises(auth_service.RegistrationClosedError):
            auth_service.create_local_user(
                db, "new@example.com", "Str0ng-pass!", signup_ip="1.2.3.4"
            )
        with pytest.raises(auth_service.RegistrationClosedError):
            auth_service.get_or_create_user_from_firebase(db, {
                "uid": "g1", "email": "g@example.com",
                "name": "G", "email_verified": True,
            }, signup_ip="1.2.3.4")

    def test_switch_on_refused_before_readiness(self, firestore_client, monkeypatch):
        db = _db(firestore_client)
        _set_mode(db, "demo")
        monkeypatch.setattr(settings, "AGENTOS_HOSTED_PERSISTENT_STORAGE", False)
        monkeypatch.setattr(settings, "STORAGE_BACKEND", "sqlite")
        with pytest.raises(hosted_service.HostedError) as exc:
            hosted_service.check_switches_may_turn_on(
                db, {"switches": {"hosted_signup_enabled": True}}
            )
        assert "persistent storage" in exc.value.message
        with pytest.raises(hosted_service.HostedError):
            hosted_service.check_switches_may_turn_on(
                db, {"switches": {"free_credits_enabled": True}}
            )
        # Turning off always allowed.
        hosted_service.check_switches_may_turn_on(
            db, {"switches": {"hosted_signup_enabled": False}}
        )


class TestSignup:
    def test_email_signup_records_and_caps(self, firestore_client, monkeypatch):
        db = _db(firestore_client)
        _open_signup(db, monkeypatch)
        user = auth_service.create_local_user(
            db, "free@example.com", "Str0ng-pass!", signup_ip="9.9.9.9"
        )
        assert user["is_verified"] is False
        rows = db.query(HOSTED_SIGNUPS)
        assert len(rows) == 1
        assert rows[0]["method"] == "email"
        assert "9.9.9.9" not in str(rows[0])  # IP hashed, never raw

    def test_google_signup_verified_no_duplicate(self, firestore_client, monkeypatch):
        db = _db(firestore_client)
        _open_signup(db, monkeypatch)
        claims = {
            "uid": "g1", "email": "g@example.com",
            "name": "G", "email_verified": True,
        }
        user = auth_service.get_or_create_user_from_firebase(
            db, claims, signup_ip="9.9.9.9"
        )
        assert user["is_verified"] is True
        again = auth_service.get_or_create_user_from_firebase(
            db, claims, signup_ip="9.9.9.9"
        )
        assert again["id"] == user["id"]
        assert len(db.query(HOSTED_SIGNUPS)) == 1

    def test_disposable_and_velocity_and_daily_cap(
        self, firestore_client, monkeypatch
    ):
        db = _db(firestore_client)
        _open_signup(db, monkeypatch)
        with pytest.raises(auth_service.RegistrationClosedError):
            auth_service.create_local_user(
                db, "x@mailinator.com", "Str0ng-pass!", signup_ip="1.1.1.1"
            )
        for i in range(hosted_service.SIGNUPS_PER_IP_PER_DAY):
            auth_service.create_local_user(
                db, f"u{i}@example.com", "Str0ng-pass!", signup_ip="2.2.2.2"
            )
        with pytest.raises(auth_service.RegistrationClosedError) as exc:
            auth_service.create_local_user(
                db, "u9@example.com", "Str0ng-pass!", signup_ip="2.2.2.2"
            )
        assert "Too many accounts" in str(exc.value)
        # Daily cap.
        hosted_caps.update_caps(db, {"global_caps": {"signups_per_day": 3}})
        with pytest.raises(auth_service.RegistrationClosedError) as exc:
            auth_service.create_local_user(
                db, "late@example.com", "Str0ng-pass!", signup_ip="3.3.3.3"
            )
        assert "limit" in str(exc.value)


class TestSeed:
    async def test_personal_workspace_full_starter(
        self, firestore_client, monkeypatch
    ):
        db = _db(firestore_client)
        _open_signup(db, monkeypatch)
        user = auth_service.create_local_user(
            db, "free@example.com", "Str0ng-pass!", signup_ip="9.9.9.9"
        )
        ws = await hosted_service.seed_hosted_personal(db, user)
        assert ws["name"] == "Personal"
        assert ws["hosted_seeded"] is True
        assert not ws.get("is_demo")
        ws_id = str(ws["id"])
        agents = [a for a in db.query(AGENTS, "workspace_id", ws_id)
                  if not a.get("deleted_at")]
        names = {a["name"] for a in agents}
        assert {"Support Hero", "Brief Writer", "Research Analyst",
                "Code Reviewer"} <= names
        assert all(a["status"] == "active" for a in agents)
        workflows = [w for w in db.query(WORKFLOWS, "workspace_id", ws_id)
                     if not w.get("deleted_at")]
        assert len(workflows) >= 6
        assert all(
            (w.get("trigger_config") or {}).get("sample_input")
            for w in workflows
        )
        tools = [t for t in db.query(TOOLS, "workspace_id", ws_id)
                 if not t.get("deleted_at")]
        slugs = {str(t["slug"]) for t in tools}
        assert any(s.startswith("send-email-") for s in slugs)
        assert any(s.startswith("http-example-") for s in slugs)
        assert "starter-weather" in slugs
        assert "starter-currency" in slugs
        assert "starter-qr" in slugs
        assert "starter-orders-summary" in slugs
        slack = [t for t in tools if str(t["slug"]).startswith("slack-notify-")]
        assert slack and slack[0]["parameters"].get("preview") is True
        # Idempotent: second seed creates nothing new.
        again = await hosted_service.seed_hosted_personal(db, user)
        assert again["id"] == ws["id"]
        agents2 = [a for a in db.query(AGENTS, "workspace_id", ws_id)
                   if not a.get("deleted_at")]
        assert len(agents2) == len(agents)

    async def test_public_demo_publishes_all_four(self, firestore_client):
        from app.services import demo_service

        db = _db(firestore_client)
        _set_mode(db, "demo")
        ws = await demo_service.seed_public_demo_workspace(db)
        agents = [a for a in db.query(AGENTS, "workspace_id", str(ws["id"]))
                  if not a.get("deleted_at")]
        preset = [a for a in agents if a["name"] in (
            "Support Hero", "Brief Writer", "Research Analyst", "Code Reviewer")]
        assert len(preset) == 4
        assert all(a["published"] for a in preset)
        # Starter utilities reach the guest demo in hosted mode.
        slugs = {str(t["slug"]) for t in db.query(TOOLS, "workspace_id", str(ws["id"]))}
        assert "starter-weather" in slugs


class TestToolGaps:
    async def test_slack_preview_sink(self, firestore_client):
        from app.services import builtin_tools

        tool = {
            "slug": "slack-notify-abc12345",
            "tool_type": "webhook",
            "source": "builtin",
            "parameters": {"preview": True},
        }
        result = await builtin_tools.execute_builtin(
            tool, {"message": "hi", "channel": "general"},
            db=_db(firestore_client), workspace_id="ws-1",
        )
        assert result["ok"] is True
        assert result["data"]["preview"] is True
        assert result["data"]["delivered"] is False

    def test_per_tool_volume_cap(self, firestore_client, monkeypatch):
        db = _db(firestore_client)
        _open_signup(db, monkeypatch, web_search_per_day=2)
        db.set(USERS, "u1", {"id": "u1", "email": "u@example.com",
                             "is_verified": True})
        tool = {"slug": "web-search", "tool_type": "builtin"}
        assert hosted_service.check_and_record_tool_call(db, tool, "u1") is None
        assert hosted_service.check_and_record_tool_call(db, tool, "u1") is None
        blocked = hosted_service.check_and_record_tool_call(db, tool, "u1")
        assert blocked and "Daily limit" in blocked["error"]
        # Other tool class still works: volume cap, not a lock.
        other = {"slug": "calculator", "tool_type": "builtin"}
        assert hosted_service.check_and_record_tool_call(db, other, "u1") is None
        # Guest calls are not bound here (guest caps apply elsewhere).
        assert hosted_service.check_and_record_tool_call(db, tool, None) is None

    def test_email_verified_own_first(self, firestore_client, monkeypatch):
        db = _db(firestore_client)
        _open_signup(db, monkeypatch)
        db.set(USERS, "u1", {"id": "u1", "email": "me@example.com",
                             "is_verified": False})
        err = hosted_service.email_send_allowed(db, "u1", "me@example.com")
        assert err and "Verify" in err["error"]
        db.set(USERS, "u1", {"id": "u1", "email": "me@example.com",
                             "is_verified": True})
        err = hosted_service.email_send_allowed(db, "u1", "other@example.com")
        assert err and "first email" in err["error"]
        assert hosted_service.email_send_allowed(db, "u1", "me@example.com") is None
        # Record a send to self, then others allowed.
        tool = {"slug": "send-email", "tool_type": "builtin"}
        assert hosted_service.check_and_record_tool_call(db, tool, "u1") is None
        hosted_service.mark_email_sent_to_own(db, "u1", "me@example.com")
        assert hosted_service.email_send_allowed(db, "u1", "other@example.com") is None

    def test_creation_cap(self, firestore_client, monkeypatch):
        db = _db(firestore_client)
        _open_signup(db, monkeypatch, agents=1)
        db.set(USERS, "owner1", {"id": "owner1", "email": "o@example.com"})
        db.set(WORKSPACES, "ws1", {"id": "ws1", "owner_id": "owner1"})
        db.add(AGENTS, stamp({"workspace_id": "ws1", "name": "A"}))
        with pytest.raises(hosted_service.HostedError):
            hosted_service.check_creation_cap(db, "ws1", "agents")
        # Operator workspace exempt.
        db.set(USERS, "boss", {"id": "boss", "is_superuser": True})
        db.set(WORKSPACES, "ws2", {"id": "ws2", "owner_id": "boss"})
        db.add(AGENTS, stamp({"workspace_id": "ws2", "name": "A"}))
        hosted_service.check_creation_cap(db, "ws2", "agents")


class TestAbuseAdmin:
    async def test_waitlist_join_and_admin_list(
        self, client, auth_headers, test_user, firestore_client, monkeypatch
    ):
        db = _db(firestore_client)
        _set_mode(db, "demo")
        hosted_caps.update_caps(db, {"switches": {"waitlist_enabled": True}})
        resp = await client.post(
            "/api/v1/hosted/waitlist", json={"email": "w@example.com"}
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["position"] == 1
        resp = await client.post(
            "/api/v1/hosted/waitlist", json={"email": "w@example.com"}
        )
        assert resp.json()["already"] is True
        resp = await client.post(
            "/api/v1/hosted/waitlist", json={"email": "x@mailinator.com"}
        )
        assert resp.status_code == 400
        # Non-superuser cannot read the waitlist.
        resp = await client.get(
            "/api/v1/admin/hosted-waitlist", headers=auth_headers
        )
        assert resp.status_code == 403

    def test_suspend_and_metrics(self, firestore_client, monkeypatch):
        db = _db(firestore_client)
        _open_signup(db, monkeypatch)
        user = auth_service.create_local_user(
            db, "bad@example.com", "Str0ng-pass!", signup_ip="9.9.9.9"
        )
        result = hosted_service.set_suspended(db, user["id"], True, "spam")
        assert result["suspended"] is True
        row = db.get(USERS, user["id"])
        assert row["is_active"] is False
        assert row["hosted_suspended"] is True
        # Tool calls blocked while suspended.
        tool = {"slug": "calculator", "tool_type": "builtin"}
        blocked = hosted_service.check_and_record_tool_call(db, tool, user["id"])
        assert blocked and "suspended" in blocked["error"]
        hosted_service.set_suspended(db, user["id"], False)
        assert db.get(USERS, user["id"])["is_active"] is True
        metrics = hosted_service.metrics(db)
        assert metrics["signups_total"] == 1
        assert metrics["users_total"] >= 1
        assert "readiness" in metrics

    async def test_usage_includes_tool_usage(
        self, client, auth_headers, test_user, firestore_client, monkeypatch
    ):
        db = _db(firestore_client)
        _open_signup(db, monkeypatch)
        resp = await client.get("/api/v1/hosted/usage", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        assert "tool_usage_today" in resp.json()
        resp = await client.get(
            "/api/v1/hosted/tool-samples", headers=auth_headers
        )
        assert resp.status_code == 200
        samples = resp.json()["samples"]
        for slug in ("web-search", "calculator", "send-email",
                     "starter-weather", "starter-orders-summary",
                     "slack-notify", "http-example"):
            assert slug in samples


class TestAdminEndpoints:
    async def _admin_headers(self, client, db):
        resp = await client.post(
            "/api/v1/auth/local/signup",
            json={"email": "boss@example.com", "password": "Str0ng-pass!"},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["user"]["is_superuser"] is True
        _set_mode(db, "demo")
        return {"Authorization": f"Bearer {data['access_token']}"}

    async def test_admin_metrics_waitlist_suspend_patch(
        self, client, firestore_client, monkeypatch
    ):
        db = _db(firestore_client)
        headers = await self._admin_headers(client, db)
        monkeypatch.setattr(settings, "AGENTOS_HOSTED_PERSISTENT_STORAGE", True)
        # Patch switches on (readiness attested), waitlist on.
        resp = await client.patch(
            "/api/v1/admin/hosted-caps",
            json={"switches": {"hosted_signup_enabled": True,
                               "waitlist_enabled": True}},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["readiness"]["hosted_mode"] is True
        # Credits patch refused: email sender and Turnstile missing.
        resp = await client.patch(
            "/api/v1/admin/hosted-caps",
            json={"switches": {"free_credits_enabled": True}},
            headers=headers,
        )
        assert resp.status_code == 409
        # Waitlist join plus admin list and metrics.
        resp = await client.post(
            "/api/v1/hosted/waitlist", json={"email": "w@example.com"}
        )
        assert resp.status_code == 200
        resp = await client.get("/api/v1/admin/hosted-waitlist", headers=headers)
        assert resp.status_code == 200
        assert resp.json()["count"] == 1
        resp = await client.get("/api/v1/admin/hosted-metrics", headers=headers)
        assert resp.status_code == 200
        assert resp.json()["waitlist"] == 1
        # Suspend and unsuspend a hosted user.
        user = auth_service.create_local_user(
            db, "bad2@example.com", "Str0ng-pass!", signup_ip="8.8.8.8"
        )
        resp = await client.post(
            f"/api/v1/admin/hosted-users/{user['id']}/suspend",
            json={"reason": "spam"}, headers=headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["suspended"] is True
        resp = await client.post(
            f"/api/v1/admin/hosted-users/{user['id']}/unsuspend",
            headers=headers,
        )
        assert resp.status_code == 200
        assert resp.json()["suspended"] is False
        resp = await client.post(
            "/api/v1/admin/hosted-users/nope/suspend",
            json={"reason": "x"}, headers=headers,
        )
        assert resp.status_code == 404
        # Setup status carries hosted flags for the register page.
        resp = await client.get("/api/v1/admin/setup/status")
        assert resp.status_code == 200
        body = resp.json()
        assert body["hosted_mode"] is True
        assert body["hosted_signup_open"] is True
        assert body["registration_open"] is True

    async def test_local_signup_endpoint_seeds_personal(
        self, client, firestore_client, monkeypatch
    ):
        db = _db(firestore_client)
        _open_signup(db, monkeypatch)
        resp = await client.post(
            "/api/v1/auth/local/signup",
            json={"email": "joiner@example.com", "password": "Str0ng-pass!"},
        )
        assert resp.status_code == 200, resp.text
        user_id = resp.json()["user"]["id"]
        workspaces = [
            w for w in db.query(WORKSPACES, "owner_id", user_id)
            if not w.get("deleted_at")
        ]
        personal = [w for w in workspaces if w.get("name") == "Personal"]
        assert personal and personal[0].get("hosted_seeded") is True

    async def test_turnstile_verify_paths(self, monkeypatch):
        monkeypatch.setattr(settings, "AGENTOS_TURNSTILE_SITE_KEY", "site")
        monkeypatch.setattr(settings, "AGENTOS_TURNSTILE_SECRET_KEY", "secret")
        with pytest.raises(hosted_service.HostedError):
            await hosted_service.verify_turnstile(None)
        # Mock the siteverify call: success and failure.
        import httpx

        class FakeResp:
            def __init__(self, ok):
                self._ok = ok

            def json(self):
                return {"success": self._ok}

        class FakeClient:
            ok = True

            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, data=None):
                return FakeResp(FakeClient.ok)

        monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
        await hosted_service.verify_turnstile("token", "1.2.3.4")
        FakeClient.ok = False
        with pytest.raises(hosted_service.HostedError):
            await hosted_service.verify_turnstile("token", "1.2.3.4")
