"""Audit queue batch: backup/restore, SSRF hardening, four-eyes
approval, and security audit events.

Each test names the hole it closes: a backup that verifies and
restores without resurrecting sessions, a key mismatch refused, DNS
rebinding pinned out, SSE endpoints kept on-origin, self-approval
refused when a second approver exists (and allowed, flagged, when
solo), and login/key/member events landing in the audit log.
"""

import pytest

from app.core.collections import (
    AUDIT,
    LOG_EVENTS,
    MEMBERS,
    SESSIONS,
    SYSTEM_STATE,
    USERS,
    WORKSPACES,
)
from app.core.db import stamp
from app.services import (
    approval_service,
    audit_service,
    backup_service,
    custom_mcp_service,
    outbound_webhooks,
    telemetry_service,
)
from app.services.ssrf_guard import (
    SSRFBlockedError,
    check_url_allowed,
    pinned_target,
)


def _audit_actions(db):
    return [row.get("action") for row in db.query(AUDIT)]


# ─── SSRF ────────────────────────────────────────────────────────


class TestSsrfGuard:
    @pytest.mark.parametrize("url", [
        "http://[::ffff:127.0.0.1]/admin",
        "http://[::ffff:10.0.0.5]/admin",
        "http://[64:ff9b::a9fe:a9fe]/latest/meta-data",
        "http://2130706433/admin",
        "http://0x7f.1/admin",
        "http://0177.0.0.1/admin",
        "https://user:pass@hooks.example.com/x",
        "http://metadata.google.internal/computeMetadata/v1",
        "http://service.local/x",
        "http://intranet/x",
        "http://app.localhost/x",
        "http://192.0.2.10/x",
        "http://240.0.0.1/x",
    ])
    def test_obfuscated_and_internal_targets_blocked(self, url):
        with pytest.raises(SSRFBlockedError):
            check_url_allowed(url, allow_private=False)

    def test_pinned_target_connects_to_checked_ip(self):
        target = pinned_target("https://hooks.example.com:8443/events?x=1", allow_private=False)
        assert target.url == "https://93.184.216.34:8443/events?x=1"
        assert target.headers == {"Host": "hooks.example.com:8443"}
        assert target.extensions == {"sni_hostname": "hooks.example.com"}

    def test_dns_rebinding_answer_blocked_at_send_time(self, monkeypatch):
        answers = iter([["93.184.216.34"], ["127.0.0.1"]])
        monkeypatch.setattr(
            "app.services.ssrf_guard._resolve_host",
            lambda host: next(answers),
        )
        # Registration check passes on the public answer...
        assert check_url_allowed("https://rebind.example.com/x", allow_private=False)
        # ...and the send-time pin refuses the rebound private answer.
        with pytest.raises(SSRFBlockedError):
            pinned_target("https://rebind.example.com/x", allow_private=False)

    def test_webhook_subscription_to_private_resolving_host_refused(
        self, db_session, monkeypatch
    ):
        monkeypatch.setattr(
            "app.services.ssrf_guard._resolve_host", lambda host: ["10.0.0.5"]
        )
        with pytest.raises(ValueError):
            outbound_webhooks.create_subscription(
                db_session, "ws1", "https://hooks.example.com/events",
                ["run.completed"],
            )

    def test_sse_endpoint_must_stay_on_origin(self):
        with pytest.raises(custom_mcp_service.CustomMCPError):
            custom_mcp_service._resolve_sse_endpoint(
                "https://mcp.example.com/sse",
                "https://169.254.169.254/latest/meta-data",
            )
        with pytest.raises(custom_mcp_service.CustomMCPError):
            custom_mcp_service._resolve_sse_endpoint(
                "https://mcp.example.com/sse", "https://evil.example.com/messages"
            )
        assert custom_mcp_service._resolve_sse_endpoint(
            "https://mcp.example.com/sse", "/messages?session=1"
        ) == "https://mcp.example.com/messages?session=1"


# ─── Backup / restore ────────────────────────────────────────────


class TestBackupRestore:
    def _seed(self, db):
        db.add(USERS, stamp({"id": "u1", "email": "a@example.com"}))
        db.add(WORKSPACES, stamp({"id": "ws1", "name": "WS", "owner_id": "u1"}))
        db.add(SESSIONS, stamp({"id": "s1", "user_id": "u1"}))

    def test_round_trip_merge_and_sessions_never_restored(self, db_session):
        self._seed(db_session)
        backup = backup_service.create_backup(db_session, created_by="u1")
        assert backup["manifest"]["encryption_key_fingerprint"] == (
            backup_service.key_fingerprint()
        )
        assert SESSIONS not in backup["collections"]
        report = backup_service.verify_backup(backup)
        assert report["ok"] is True
        assert report["key_matches_this_install"] is True

        db_session.delete(USERS, "u1")
        result = backup_service.restore_backup(db_session, backup, mode="merge")
        assert result["total_rows"] >= 2
        assert db_session.get(USERS, "u1")["email"] == "a@example.com"
        # The live session row was never in the file to begin with.
        assert db_session.get(SESSIONS, "s1") is not None

    def test_tampered_backup_fails_verification(self, db_session):
        self._seed(db_session)
        backup = backup_service.create_backup(db_session)
        backup["collections"][USERS][0]["email"] = "evil@example.com"
        report = backup_service.verify_backup(backup)
        assert report["ok"] is False
        assert any("checksum" in p for p in report["problems"])
        with pytest.raises(backup_service.BackupError):
            backup_service.restore_backup(db_session, backup)

    def test_key_mismatch_refused_unless_forced(self, db_session, monkeypatch):
        self._seed(db_session)
        backup = backup_service.create_backup(db_session)
        monkeypatch.setattr(
            backup_service.settings, "ENCRYPTION_KEY", "a-different-key-entirely"
        )
        report = backup_service.verify_backup(backup)
        assert report["ok"] is True
        assert report["key_matches_this_install"] is False
        with pytest.raises(backup_service.BackupError, match="ENCRYPTION_KEY"):
            backup_service.restore_backup(db_session, backup)
        result = backup_service.restore_backup(
            db_session, backup, force_key_mismatch=True
        )
        assert result["key_matches_this_install"] is False

    def test_replace_mode_deletes_current_rows(self, db_session):
        self._seed(db_session)
        backup = backup_service.create_backup(db_session)
        db_session.add(USERS, stamp({"id": "u2", "email": "b@example.com"}))
        backup_service.restore_backup(db_session, backup, mode="replace")
        assert db_session.get(USERS, "u2") is None
        assert db_session.get(USERS, "u1") is not None
        # Excluded collections survive a replace untouched.
        assert db_session.get(SESSIONS, "s1") is not None

    async def test_backup_api_superuser_only_and_audited(
        self, client, auth_headers, test_user, db_session
    ):
        # Ordinary signed-in user: refused.
        resp = await client.get("/api/v1/admin/backup/status", headers=auth_headers)
        assert resp.status_code == 403

        user = db_session.get(USERS, test_user["id"])
        user["is_superuser"] = True
        db_session.set(USERS, user["id"], user)

        resp = await client.get("/api/v1/admin/backup/status", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["encryption_key_fingerprint"]

        resp = await client.post("/api/v1/admin/backup", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        backup = resp.json()
        assert backup["manifest"]["format"] == "agentos-backup"

        resp = await client.post(
            "/api/v1/admin/backup/verify",
            json={"backup": backup}, headers=auth_headers,
        )
        assert resp.json()["ok"] is True

        resp = await client.post(
            "/api/v1/admin/backup/restore",
            json={"backup": backup, "mode": "merge", "confirm": "yes"},
            headers=auth_headers,
        )
        assert resp.status_code == 400
        resp = await client.post(
            "/api/v1/admin/backup/restore",
            json={"backup": backup, "mode": "merge", "confirm": "RESTORE"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        actions = _audit_actions(db_session)
        assert "backup.created" in actions
        assert "backup.restored" in actions


# ─── Four-eyes approval ──────────────────────────────────────────


class TestApprovalRule:
    def _member(self, db, ws, user, role):
        db.add(MEMBERS, stamp({
            "workspace_id": ws, "user_id": user, "role": role,
        }))

    def test_solo_member_may_approve_own_action_flagged(self, db_session):
        self._member(db_session, "ws1", "u1", "owner")
        allowed, solo, _reason = approval_service.check_decider(
            db_session, "ws1", "u1", "u1"
        )
        assert allowed is True
        assert solo is True

    def test_second_member_means_no_self_approve(self, db_session):
        self._member(db_session, "ws1", "u1", "owner")
        self._member(db_session, "ws1", "u2", "member")
        allowed, solo, reason = approval_service.check_decider(
            db_session, "ws1", "u1", "u1"
        )
        assert allowed is False
        assert solo is False
        assert "someone else" in reason
        # The other member deciding is the normal path.
        allowed, solo, _ = approval_service.check_decider(
            db_session, "ws1", "u1", "u2"
        )
        assert allowed is True
        assert solo is False

    def test_viewer_is_not_an_eligible_approver(self, db_session):
        self._member(db_session, "ws1", "u1", "owner")
        self._member(db_session, "ws1", "u2", "viewer")
        allowed, solo, _ = approval_service.check_decider(
            db_session, "ws1", "u1", "u1"
        )
        assert allowed is True
        assert solo is True

    async def test_connector_write_member_cannot_self_approve(
        self, client, auth_headers, test_workspace, second_user, db_session
    ):
        ws_id = test_workspace["id"]
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/connectors/slack/connect",
            json={"credentials": {"bot_token": "xoxb-test"}},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        connection_id = resp.json()["id"]

        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/members",
            json={"user_id": second_user["id"], "role": "member"},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text

        # Member plus approved=true in the same request: still refused.
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/connectors/connections/"
            f"{connection_id}/actions/post_message",
            json={
                "params": {"channel": "#general", "text": "hi"},
                "approved": True,
            },
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 403, resp.text
        assert "not approval" in resp.json()["detail"]
        assert "approval.self_approve_blocked" in _audit_actions(db_session)
        assert "member.member_added" in _audit_actions(db_session)


# ─── Audit events ────────────────────────────────────────────────


class TestAuditEvents:
    def test_record_redacts_secret_details(self, db_session):
        audit_service.record_security_event(
            db_session, "api_key.created", user_id="u1",
            resource_type="api_key", resource_id="k1",
            details={"name": "ci", "full_key": "sk-live-secret", "token": "abc"},
        )
        row = db_session.query(AUDIT)[0]
        assert row["details"]["name"] == "ci"
        assert row["details"]["full_key"] == "[redacted]"
        assert row["details"]["token"] == "[redacted]"

    async def test_login_and_api_key_events_audited(
        self, client, auth_headers, test_user, db_session
    ):
        resp = await client.post(
            "/api/v1/auth/firebase",
            json={"id_token": test_user["access_token"]},
        )
        assert resp.status_code == 200, resp.text
        assert "auth.login" in _audit_actions(db_session)

        resp = await client.post(
            "/api/v1/api-keys",
            json={"name": "ci", "scopes": ["read"]},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        key_id = resp.json()["id"]
        assert resp.json()["full_key"] not in str(db_session.query(AUDIT))

        resp = await client.delete(f"/api/v1/api-keys/{key_id}", headers=auth_headers)
        assert resp.status_code == 204
        actions = _audit_actions(db_session)
        assert "api_key.created" in actions
        assert "api_key.revoked" in actions

    async def test_failed_local_login_audited(self, client, db_session):
        # Local auth may be off in this posture; only assert when the
        # route actually answers the credential check.
        resp = await client.post(
            "/api/v1/auth/local/signin",
            json={"email": "nobody@example.com", "password": "wrong-password"},
        )
        if resp.status_code == 401:
            assert "auth.login_failed" in _audit_actions(db_session)


class TestCreateAuditLogChainAndLogCopy:
    """#456: telemetry create_audit_log rows (tool calls, approval
    decisions) join the hash chain and land in the log pipeline with
    component "audit", same as record_security_event rows. Before
    this they were unchained and invisible to the Logs audit filter.
    """

    async def test_chained_row_and_audit_log_event(self, db_session):
        first = await telemetry_service.create_audit_log(
            db_session, "ws1", "u1", "tool_call", "tool",
            resource_id="tool-1", details={"tool": "search"},
        )
        second = await telemetry_service.create_audit_log(
            db_session, "ws1", "u1", "approval_decision", "agent_run",
            resource_id="run-1", details={"decision": "approved"},
        )

        # Existing row behavior and return are unchanged.
        assert first["action"] == "tool_call"
        assert first["details"] == {"tool": "search"}
        rows = db_session.query(AUDIT)
        assert [r["id"] for r in rows] == [first["id"], second["id"]]

        # Both rows are hash chained, second commits to first.
        assert first["prev_hash"] == "genesis"
        assert first["hash"] == audit_service.audit_row_hash(first)
        assert second["prev_hash"] == first["hash"]
        assert second["hash"] == audit_service.audit_row_hash(second)
        head = db_session.get(SYSTEM_STATE, "audit_chain_head")
        assert head["hash"] == second["hash"]
        export = audit_service.export_audit_chain(db_session)
        assert export["verification"]["ok"] is True
        assert export["verification"]["chained_rows"] == 2

        # A log-pipeline copy exists per row, component "audit", so
        # the Logs page component=audit filter sees them.
        events = [e for e in db_session.query(LOG_EVENTS)
                  if e.get("component") == "audit"]
        assert [e["event_type"] for e in events] == [
            "audit.tool_call", "audit.approval_decision",
        ]
        assert all(e["plane"] == "audit" for e in events)
        assert events[0]["workspace_id"] == "ws1"
        assert events[0]["attributes"]["action"] == "tool_call"
        assert events[0]["attributes"]["resource_type"] == "tool"
