"""Operator cap exemption on the hosted demo.

AGENTOS_OPERATOR_EMAILS accounts and superusers are exempt from
hosted free caps (credit, runs, tool volume, creation counts) so
the operator can test on the one demo instance. Normal signed-in
users stay capped, guests stay capped, and safety gates are not
touched by this module.
"""

import pytest

from app.core import deployment
from app.core.collections import (
    AGENTS,
    AUDIT,
    BUDGET_RESERVATIONS,
    LLM_CALLS,
    USERS,
    WORKSPACES,
)
from app.core.config import settings
from app.core.db import FirestoreDB, stamp
from app.services import guardrails, hosted_caps, hosted_service

MESSAGES = [{"role": "user", "content": "hello"}]
OPERATOR = "bunnysayzzz@gmail.com"


def _db(firestore_client):
    return FirestoreDB(client=firestore_client)


def _hosted(db, monkeypatch, **plan):
    doc = deployment.raw_stored_doc(db)
    doc["mode"] = "demo"
    db.set(deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID, doc)
    monkeypatch.setattr(settings, "AGENTOS_OPERATOR_EMAILS", OPERATOR)
    patch = {
        "switches": {
            "hosted_signup_enabled": True,
            "free_credits_enabled": True,
        }
    }
    if plan:
        patch["plan_caps"] = plan
    hosted_caps.update_caps(db, patch)


def _user(db, user_id, email, **extra):
    db.set(USERS, user_id, {
        "id": user_id, "email": email, "is_verified": True, **extra,
    })


def _ledger(db, user_id, cost, trace_id="run-old"):
    db.add(LLM_CALLS, stamp({
        "workspace_id": "ws-1",
        "user_id": user_id,
        "trace_id": trace_id,
        "provider": "openai",
        "model_name": "gpt-4o",
        "cost_usd": cost,
        "prompt_tokens": 10,
        "completion_tokens": 10,
        "is_error": False,
        "key_source": "platform",
    }))


def _reserve(db, user_id, run_id="run-new"):
    return guardrails.reserve_budget(
        db, "ws-1", {}, 0.0, "gpt-4o", MESSAGES, 1024,
        user_id=user_id, run_id=run_id, hosted_platform=True,
    )


def _audit_rows(db):
    return [
        r for r in db.query(AUDIT)
        if r.get("action") == "hosted_operator_cap_exemption"
    ]


class TestOperatorExempt:
    def test_operator_email_parsing(self, monkeypatch):
        monkeypatch.setattr(
            settings, "AGENTOS_OPERATOR_EMAILS",
            " Bunnysayzzz@Gmail.com , other@example.com ",
        )
        assert hosted_caps.is_operator_email(OPERATOR)
        assert hosted_caps.is_operator_email("other@example.com")
        assert not hosted_caps.is_operator_email("stfuazzo@gmail.com")
        assert not hosted_caps.is_operator_email(None)

    def test_operator_credit_run_and_global_caps_exempt(
        self, firestore_client, monkeypatch
    ):
        db = _db(firestore_client)
        _hosted(
            db, monkeypatch,
            daily_spend_usd=0.0, monthly_spend_usd=0.0,
            runs_per_day=0, runs_per_month=0, concurrent_runs=0,
        )
        hosted_caps.update_caps(db, {
            "global_caps": {"monthly_spend_usd": 0.0},
            "switches": {"kill_switch": True},
        })
        _user(db, "op", OPERATOR)
        _ledger(db, "op", 5.0)
        row_id = _reserve(db, "op")
        assert row_id
        row = db.get(BUDGET_RESERVATIONS, row_id)
        # Operator reservation must not hold the free pool.
        assert row["hosted"] is False
        # Operator spend does not drain the global pool for others.
        assert hosted_caps.platform_spend(db, "monthly") == 0.0
        assert hosted_caps.usage_for_user(db, "op")["operator_exempt"] is True
        audits = _audit_rows(db)
        assert audits
        assert audits[-1]["details"]["surface"] == "credit_reservation"
        assert audits[-1]["details"]["basis"] == "operator_email"

    def test_superuser_credit_exempt(self, firestore_client, monkeypatch):
        db = _db(firestore_client)
        _hosted(db, monkeypatch, daily_spend_usd=0.0, monthly_spend_usd=0.0)
        _user(db, "boss", "boss@example.com", is_superuser=True)
        assert _reserve(db, "boss")
        assert _audit_rows(db)[-1]["details"]["basis"] == "superuser"

    def test_operator_tool_creation_email_exempt(
        self, firestore_client, monkeypatch
    ):
        db = _db(firestore_client)
        _hosted(db, monkeypatch, web_search_per_day=0, agents=0)
        _user(db, "op", OPERATOR, is_verified=False)
        tool = {"slug": "web-search", "tool_type": "builtin"}
        for _ in range(3):
            assert hosted_service.check_and_record_tool_call(
                db, tool, "op"
            ) is None
        assert hosted_service.email_send_allowed(
            db, "op", "someone@example.com"
        ) is None
        db.set(WORKSPACES, "ws-op", {"id": "ws-op", "owner_id": "op"})
        db.add(AGENTS, stamp({"workspace_id": "ws-op", "name": "A"}))
        hosted_service.check_creation_cap(db, "ws-op", "agents")
        surfaces = {r["details"]["surface"] for r in _audit_rows(db)}
        assert {"tool_volume", "email_send", "creation_cap"} <= surfaces

    def test_operator_signup_exempt(self, firestore_client, monkeypatch):
        db = _db(firestore_client)
        doc = deployment.raw_stored_doc(db)
        doc["mode"] = "demo"
        db.set(
            deployment.DEPLOYMENT_SETTINGS,
            deployment.DEPLOYMENT_DOC_ID, doc,
        )
        monkeypatch.setattr(settings, "AGENTOS_OPERATOR_EMAILS", OPERATOR)
        # Signup switch off and daily cap full: operator still in.
        hosted_service.check_signup_allowed(db, OPERATOR, "1.2.3.4")
        with pytest.raises(hosted_service.HostedError):
            hosted_service.check_signup_allowed(
                db, "stfuazzo@gmail.com", "1.2.3.4"
            )


class TestOthersStillCapped:
    def test_normal_user_credit_capped(self, firestore_client, monkeypatch):
        db = _db(firestore_client)
        _hosted(db, monkeypatch, daily_spend_usd=0.0, monthly_spend_usd=0.0)
        _user(db, "u1", "stfuazzo@gmail.com")
        with pytest.raises(guardrails.BudgetExceededError):
            _reserve(db, "u1")
        assert hosted_caps.usage_for_user(db, "u1")["operator_exempt"] is False

    def test_guest_global_cap_still_binds(self, firestore_client, monkeypatch):
        db = _db(firestore_client)
        _hosted(db, monkeypatch)
        hosted_caps.update_caps(
            db, {"global_caps": {"monthly_spend_usd": 0.0}}
        )
        with pytest.raises(guardrails.BudgetExceededError):
            guardrails.reserve_budget(
                db, "ws-1", {}, 0.0, "gpt-4o", MESSAGES, 1024,
                user_id=None, run_id="guest-run", hosted_platform=True,
            )

    def test_normal_user_tool_and_creation_capped(
        self, firestore_client, monkeypatch
    ):
        db = _db(firestore_client)
        _hosted(db, monkeypatch, web_search_per_day=1, agents=1)
        _user(db, "u1", "u@example.com")
        tool = {"slug": "web-search", "tool_type": "builtin"}
        assert hosted_service.check_and_record_tool_call(db, tool, "u1") is None
        blocked = hosted_service.check_and_record_tool_call(db, tool, "u1")
        assert blocked and "Daily limit" in blocked["error"]
        db.set(WORKSPACES, "ws1", {"id": "ws1", "owner_id": "u1"})
        db.add(AGENTS, stamp({"workspace_id": "ws1", "name": "A"}))
        with pytest.raises(hosted_service.HostedError):
            hosted_service.check_creation_cap(db, "ws1", "agents")
