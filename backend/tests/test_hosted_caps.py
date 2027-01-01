"""Hosted free tier caps core (#542, phase 1).

Defaults, persisted operator edits, reservation against per-user and
global caps, settle/release, BYOK bypass, switches-off unchanged,
usage isolation, superuser-only admin, audit without secrets.
"""

import pytest

from app.core.collections import ADMIN_AUDIT, BUDGET_RESERVATIONS, LLM_CALLS
from app.core.db import FirestoreDB, stamp
from app.services import guardrails, hosted_caps

MESSAGES = [{"role": "user", "content": "hello"}]


def _db(firestore_client):
    return FirestoreDB(client=firestore_client)


def _hosted(db):
    """Put this install in demo/hosted mode (the only mode where the
    hosted tier exists). Stored mode, so fixtures that create users
    under normal registration run first, exactly like an operator
    flipping the demo app into hosted mode."""
    from app.core import deployment

    doc = deployment.raw_stored_doc(db)
    doc["mode"] = "demo"
    db.set(deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID, doc)


def _enable(db, **plan):
    _hosted(db)
    patch = {"switches": {"free_credits_enabled": True}}
    if plan:
        patch["plan_caps"] = plan
    return hosted_caps.update_caps(db, patch)


def _estimate(db):
    return guardrails.estimate_call_cost_usd("gpt-4o", MESSAGES, 1024, db=db)


def _reserve(db, user_id="user-1", run_id="run-1", hosted=True, workspace_id="ws-1"):
    return guardrails.reserve_budget(
        db, workspace_id, {}, 0.0, "gpt-4o", MESSAGES, 1024,
        user_id=user_id, run_id=run_id, hosted_platform=hosted,
    )


def _ledger(db, user_id, cost, key_source="platform", trace_id="run-old"):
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
        "key_source": key_source,
    }))


async def _admin(client):
    resp = await client.post(
        "/api/v1/auth/local/signup",
        json={"email": "admin@example.com", "password": "Str0ng-pass!",
              "full_name": "Admin"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["user"]["is_superuser"] is True
    return {"Authorization": f"Bearer {data['access_token']}"}, data


class TestDefaultsAndPersistence:
    def test_defaults_all_switches_off(self, firestore_client):
        caps = hosted_caps.get_caps(_db(firestore_client))
        assert caps["switches"] == {
            "hosted_signup_enabled": False,
            "free_credits_enabled": False,
            "kill_switch": False,
            "waitlist_enabled": False,
        }
        assert caps["global_caps"] == {"monthly_spend_usd": 10.0, "signups_per_day": 50}
        plan = caps["plan_caps"]
        assert plan["monthly_spend_usd"] == 1.0
        assert plan["daily_spend_usd"] == 0.10
        assert plan["runs_per_day"] == 30
        assert plan["runs_per_month"] == 300
        assert plan["concurrent_runs"] == 1
        assert plan["agents"] == 10
        assert plan["teams"] == 3
        assert plan["orchestrators"] == 3
        assert plan["workflows"] == 10
        assert plan["prompts"] == 50
        assert plan["tools"] == 20
        assert plan["knowledge_collections"] == 5
        assert plan["knowledge_mb"] == 50
        assert plan["storage_mb"] == 100
        assert plan["members"] == 3
        assert plan["pending_invites"] == 5
        assert plan["api_keys"] == 3
        assert plan["mcp_servers"] == 3
        assert plan["connectors"] == 5
        assert plan["schedules"] == 3
        assert plan["schedule_min_interval_hours"] == 1
        assert plan["retention_days"] == 30
        assert caps["user_overrides"] == {}

    def test_operator_edit_persists_and_override_layers(self, firestore_client):
        db = _db(firestore_client)
        hosted_caps.update_caps(db, {
            "global_caps": {"monthly_spend_usd": 25},
            "plan_caps": {"monthly_spend_usd": 2},
            "user_overrides": {"user-9": {"monthly_spend_usd": 5}},
        })
        caps = hosted_caps.get_caps(db)
        assert caps["global_caps"]["monthly_spend_usd"] == 25.0
        assert hosted_caps.effective_user_caps(caps, "user-1")["monthly_spend_usd"] == 2.0
        assert hosted_caps.effective_user_caps(caps, "user-9")["monthly_spend_usd"] == 5.0
        # Clearing an override falls back to the plan.
        hosted_caps.update_caps(db, {"user_overrides": {"user-9": None}})
        caps = hosted_caps.get_caps(db)
        assert hosted_caps.effective_user_caps(caps, "user-9")["monthly_spend_usd"] == 2.0

    def test_bad_patch_refused(self, firestore_client):
        db = _db(firestore_client)
        for patch in (
            {"plan_caps": {"monthly_spend_usd": -1}},
            {"plan_caps": {"nope": 1}},
            {"switches": {"free_credits_enabled": "yes"}},
            {"switches": {"nope": True}},
            {"plan_caps": {"agents": 1.5}},
            {"surprise": {}},
        ):
            with pytest.raises(ValueError):
                hosted_caps.update_caps(db, patch)


class TestReservation:
    def test_switches_off_unchanged_no_row(self, firestore_client):
        db = _db(firestore_client)
        # Legacy workspace with no stored budget: uncapped, as today.
        from app.core.collections import WORKSPACES

        db.set(WORKSPACES, "ws-1", {"id": "ws-1", "settings": {}})
        # Credits off: a platform call reserves nothing hosted, and an
        # uncapped workspace still pays zero reservation writes.
        assert _reserve(db) is None
        assert db.query(BUDGET_RESERVATIONS) == []

    def test_platform_reserve_settle_actual(self, firestore_client):
        db = _db(firestore_client)
        _enable(db)
        row_id = _reserve(db)
        assert row_id
        row = db.get(BUDGET_RESERVATIONS, row_id)
        assert row["hosted"] is True
        assert row["status"] == "held"
        assert row["amount_usd"] == pytest.approx(_estimate(db))
        guardrails.settle_reservation(db, row_id, 0.0042)
        row = db.get(BUDGET_RESERVATIONS, row_id)
        assert row["status"] == "settled"
        assert row["settled_amount_usd"] == 0.0042
        assert hosted_caps.held_hosted_reservations(db) == []

    def test_release_on_failure_frees_cap(self, firestore_client):
        db = _db(firestore_client)
        est = _estimate(db)
        _enable(db, daily_spend_usd=est * 1.5, monthly_spend_usd=est * 1.5)
        first = _reserve(db, run_id="run-1")
        # Second run would pass the cap while the first is held.
        with pytest.raises(guardrails.BudgetExceededError):
            _reserve(db, run_id="run-2")
        guardrails.release_reservation(db, first)
        assert db.get(BUDGET_RESERVATIONS, first)["status"] == "released"
        assert _reserve(db, run_id="run-2")

    def test_per_user_cap_hit_honest_error(self, firestore_client):
        db = _db(firestore_client)
        _enable(db)
        _ledger(db, "user-1", 0.10)  # daily cap spent
        with pytest.raises(guardrails.BudgetExceededError) as exc:
            _reserve(db)
        message = str(exc.value)
        assert "free credits" in message
        assert "reset" in message
        assert "own provider key" in message
        # Another user is not bound by user-1's spend.
        assert _reserve(db, user_id="user-2", run_id="run-2")

    def test_global_cap_hit_blocks_everyone(self, firestore_client):
        db = _db(firestore_client)
        _hosted(db)
        hosted_caps.update_caps(db, {
            "switches": {"free_credits_enabled": True},
            "global_caps": {"monthly_spend_usd": 0.05},
            "plan_caps": {"monthly_spend_usd": 100, "daily_spend_usd": 100},
        })
        _ledger(db, "someone-else", 0.05)
        with pytest.raises(guardrails.BudgetExceededError) as exc:
            _reserve(db)
        assert "pool" in str(exc.value)
        # Guests are bound by the global cap too.
        with pytest.raises(guardrails.BudgetExceededError):
            _reserve(db, user_id=None, run_id="guest-run")

    def test_byok_bypass_and_byok_ledger_not_counted(self, firestore_client):
        db = _db(firestore_client)
        from app.core.collections import WORKSPACES

        db.set(WORKSPACES, "ws-1", {"id": "ws-1", "settings": {}})
        _enable(db)
        _ledger(db, "user-1", 5.0, key_source="byok")
        _ledger(db, "user-1", 5.0, key_source=None, trace_id="run-legacy")
        # BYOK call: no hosted reservation even with caps tiny.
        hosted_caps.update_caps(db, {"plan_caps": {"daily_spend_usd": 0.0}})
        assert _reserve(db, hosted=False) is None
        # Platform call: BYOK and legacy spend do not count, but the
        # zero daily cap itself blocks.
        with pytest.raises(guardrails.BudgetExceededError):
            _reserve(db, hosted=True)
        hosted_caps.update_caps(db, {"plan_caps": {"daily_spend_usd": 0.10}})
        assert _reserve(db, hosted=True)

    def test_kill_switch_blocks_platform_not_byok(self, firestore_client):
        db = _db(firestore_client)
        from app.core.collections import WORKSPACES

        db.set(WORKSPACES, "ws-1", {"id": "ws-1", "settings": {}})
        _hosted(db)
        hosted_caps.update_caps(db, {
            "switches": {"free_credits_enabled": True, "kill_switch": True},
        })
        with pytest.raises(guardrails.BudgetExceededError) as exc:
            _reserve(db, hosted=True)
        assert "paused" in str(exc.value)
        assert _reserve(db, hosted=False) is None

    def test_run_and_concurrent_caps(self, firestore_client):
        db = _db(firestore_client)
        _enable(db, runs_per_day=1, daily_spend_usd=100, monthly_spend_usd=100)
        _ledger(db, "user-1", 0.001, trace_id="run-old")
        with pytest.raises(guardrails.BudgetExceededError) as exc:
            _reserve(db, run_id="run-new")
        assert "run limit" in str(exc.value)

        from tests.fake_firestore import FakeFirestoreClient

        db2 = FirestoreDB(client=FakeFirestoreClient())
        _hosted(db2)
        hosted_caps.update_caps(db2, {
            "switches": {"free_credits_enabled": True},
            "plan_caps": {"daily_spend_usd": 100, "monthly_spend_usd": 100},
        })
        first = _reserve(db2, run_id="run-1")
        assert first
        # Same run, next model call: allowed. Different run: concurrent cap.
        assert _reserve(db2, run_id="run-1")
        with pytest.raises(guardrails.BudgetExceededError) as exc:
            _reserve(db2, run_id="run-2")
        assert "at a time" in str(exc.value)


class TestApi:
    async def test_usage_own_only_and_isolation(
        self, client, auth_headers, test_user, second_user, firestore_client
    ):
        db = _db(firestore_client)
        _enable(db)
        _ledger(db, test_user["id"], 0.03)
        _ledger(db, second_user["id"], 0.09, trace_id="run-other")

        resp = await client.get("/api/v1/hosted/usage", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["free_credits_enabled"] is True
        assert data["daily"]["spent_usd"] == pytest.approx(0.03)
        assert data["daily"]["cap_usd"] == 0.10
        assert data["monthly"]["runs"] == 1
        assert data["caps"]["agents"] == 10

        resp = await client.get(
            "/api/v1/hosted/usage", headers=second_user["auth_headers"]
        )
        assert resp.json()["daily"]["spent_usd"] == pytest.approx(0.09)

        # No auth, no usage. Guests never see it.
        resp = await client.get("/api/v1/hosted/usage")
        assert resp.status_code in (401, 403)

    async def test_admin_superuser_only_workspace_admin_403(
        self, client, auth_headers, test_workspace, firestore_client
    ):
        # test_user owns test_workspace (workspace admin/owner) but is
        # not a superuser: both read and write are 403.
        _hosted(_db(firestore_client))
        resp = await client.get("/api/v1/admin/hosted-caps", headers=auth_headers)
        assert resp.status_code == 403
        resp = await client.patch(
            "/api/v1/admin/hosted-caps",
            json={"switches": {"free_credits_enabled": True}},
            headers=auth_headers,
        )
        assert resp.status_code == 403
        assert hosted_caps.get_caps(_db(firestore_client))["switches"][
            "free_credits_enabled"
        ] is False

    async def test_admin_edit_audit_no_secrets(self, client, firestore_client):
        headers, _ = await _admin(client)
        _hosted(_db(firestore_client))
        resp = await client.get("/api/v1/admin/hosted-caps", headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["switches"]["free_credits_enabled"] is False
        assert resp.json()["global_usage"]["cap_usd"] == 10.0

        resp = await client.patch(
            "/api/v1/admin/hosted-caps",
            json={
                "switches": {"waitlist_enabled": True},
                "global_caps": {"monthly_spend_usd": 12},
                "user_overrides": {"user-9": {"monthly_spend_usd": 3}},
            },
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["switches"]["waitlist_enabled"] is True
        assert data["global_caps"]["monthly_spend_usd"] == 12.0
        assert data["user_overrides"]["user-9"]["monthly_spend_usd"] == 3.0

        db = _db(firestore_client)
        audit = [
            r for r in db.query(ADMIN_AUDIT)
            if r.get("action") == "hosted_caps_updated"
        ]
        assert len(audit) == 1
        assert "waitlist_enabled" in str(audit[0]["detail"])
        assert "sk-" not in str(audit[0]).lower()
        assert "secret" not in str(audit[0]).lower()
        assert "password" not in str(audit[0]).lower()

        resp = await client.patch(
            "/api/v1/admin/hosted-caps",
            json={"plan_caps": {"monthly_spend_usd": -5}},
            headers=headers,
        )
        assert resp.status_code == 400


class TestGatewayIntegration:
    """The gateway stamps key_source and reserves hosted caps."""

    async def _seed_instance(self, db):
        from app.core.enums import LLMProvider
        from app.schemas.mcp import ProviderConfigCreate
        from app.services import provider_service

        await provider_service.upsert_provider_config(
            db,
            ProviderConfigCreate(
                provider=LLMProvider.OPENAI, api_key="sk-platform-test",
                base_url="https://api.openai.com/v1", default_model="gpt-4o",
            ),
        )

    def _fake_call(self, monkeypatch):
        from app.services import mcp_service

        async def fake_call(api_key, messages, model, temperature, max_tokens,
                            base_url="https://api.openai.com/v1", **kwargs):
            return {
                "choices": [{"message": {"role": "assistant", "content": "hi"},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            }

        monkeypatch.setattr(mcp_service, "_call_openai_compatible", fake_call)

    def _req(self):
        from app.schemas.mcp import ChatCompletionRequest, ChatMessage

        return ChatCompletionRequest(
            model="gpt-4o",
            messages=[ChatMessage(role="user", content="hello")],
        )

    async def test_platform_call_reserves_and_settles(
        self, firestore_client, monkeypatch
    ):
        from app.core.collections import WORKSPACES
        from app.services import mcp_service

        db = _db(firestore_client)
        db.set(WORKSPACES, "ws-1", {"id": "ws-1", "settings": {}})
        await self._seed_instance(db)
        self._fake_call(monkeypatch)
        _enable(db)

        resp = await mcp_service.route_chat_completion(
            db, self._req(), workspace_id="ws-1", user_id="user-1"
        )
        assert resp.choices[0]["message"]["content"] == "hi"
        rows = db.query(LLM_CALLS)
        assert len(rows) == 1
        assert rows[0]["key_source"] == "platform"
        reservations = [
            r for r in db.query(BUDGET_RESERVATIONS) if r.get("hosted")
        ]
        assert len(reservations) == 1
        assert reservations[0]["status"] == "settled"
        assert reservations[0]["settled_amount_usd"] == pytest.approx(
            rows[0]["cost_usd"]
        )

    async def test_platform_call_blocked_at_cap_before_provider(
        self, firestore_client, monkeypatch
    ):
        from app.core.collections import WORKSPACES
        from app.services import mcp_service

        db = _db(firestore_client)
        db.set(WORKSPACES, "ws-1", {"id": "ws-1", "settings": {}})
        await self._seed_instance(db)
        called = []
        from app.services import mcp_service as svc

        async def fake_call(**kwargs):
            called.append(kwargs)
            raise AssertionError("provider must not be called")

        monkeypatch.setattr(svc, "_call_openai_compatible", fake_call)
        _enable(db, daily_spend_usd=0.0)

        with pytest.raises(mcp_service.MCPError) as exc:
            await mcp_service.route_chat_completion(
                db, self._req(), workspace_id="ws-1", user_id="user-1"
            )
        assert exc.value.status_code == 402
        assert "free credits" in exc.value.message
        assert called == []

    async def test_byok_workspace_key_bypasses_caps(
        self, firestore_client, monkeypatch
    ):
        from app.core.collections import WORKSPACES
        from app.core.enums import LLMProvider
        from app.schemas.mcp import ProviderConfigCreate
        from app.services import mcp_service, provider_service

        db = _db(firestore_client)
        db.set(WORKSPACES, "ws-1", {"id": "ws-1", "settings": {}})
        # Only the workspace's own key exists: no platform key in chain.
        await provider_service.upsert_workspace_provider_config(
            db, "ws-1",
            ProviderConfigCreate(
                provider=LLMProvider.OPENAI, api_key="sk-user-own",
                base_url="https://api.openai.com/v1", default_model="gpt-4o",
            ),
        )
        self._fake_call(monkeypatch)
        _enable(db, daily_spend_usd=0.0, monthly_spend_usd=0.0)

        resp = await mcp_service.route_chat_completion(
            db, self._req(), workspace_id="ws-1", user_id="user-1"
        )
        assert resp.choices[0]["message"]["content"] == "hi"
        rows = db.query(LLM_CALLS)
        assert rows[0]["key_source"] == "byok"
        assert [r for r in db.query(BUDGET_RESERVATIONS) if r.get("hosted")] == []
