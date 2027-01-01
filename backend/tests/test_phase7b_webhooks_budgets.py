"""Interconnection tests for Phase 7b: outbound webhook subscriptions,
signed delivery with a delivery log and retry, budget alerts that are
not marked delivered on failure, and per-agent / per-user budgets on
the same llm_calls ledger Phase 7a established.
"""

import json

import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB, stamp
from app.core.enums import LLMProvider
from app.services import guardrails, mcp_service, outbound_webhooks
from app.services.guardrails import BudgetExceededError

HOOK_URL = "https://hooks.example.com/events"


def _record_call(db: FirestoreDB, workspace_id: str, cost: float = 0.25, agent_id=None, user_id=None) -> dict:
    """Insert an LLM call directly into the ledger (as the gateway would)."""
    call = stamp({
        "workspace_id": str(workspace_id),
        "agent_id": agent_id,
        "user_id": user_id,
        "execution_id": None,
        "provider": LLMProvider.OPENAI.value,
        "model_name": "gpt-4o",
        "system_prompt": None,
        "messages": [],
        "temperature": 0.7,
        "max_tokens": None,
        "response_content": "ok",
        "finish_reason": "stop",
        "prompt_tokens": 100,
        "completion_tokens": 100,
        "total_tokens": 200,
        "cost_usd": cost,
        "duration_ms": 100,
        "is_cached": False,
        "is_error": False,
        "error_message": None,
        "is_streaming": False,
    })
    db.add(mcp_service.LLM_CALLS, call)
    return call


async def _set_budget(client: AsyncClient, ws_id: str, auth_headers: dict, **kwargs) -> dict:
    resp = await client.patch(
        f"/api/v1/workspaces/{ws_id}/budget",
        json=kwargs,
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _fake_http_client(calls: list, fail: bool = False, status: int = 200):
    """Stand-in for httpx.AsyncClient that records deliveries."""

    class FakeResponse:
        def __init__(self, status_code: int):
            self.status_code = status_code
            self.text = "ok"

    class FakeClient:
        def __init__(self, timeout=10, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, content=None, headers=None, extensions=None):
            calls.append({"url": url, "json": json, "content": content, "headers": headers or {}})
            if fail:
                raise ConnectionError("hook is down")
            return FakeResponse(status)

    return FakeClient


def _sub_url(ws_id: str) -> str:
    return f"/api/v1/workspaces/{ws_id}/webhook-subscriptions"


async def _create_sub(client: AsyncClient, ws_id: str, auth_headers: dict, events=("run.completed",)) -> dict:
    resp = await client.post(
        _sub_url(ws_id),
        json={"url": HOOK_URL, "events": list(events)},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def test_post_signed_disables_env_proxy(monkeypatch):
    """Pinned webhook egress must not go through an env proxy: the proxy
    would re-resolve the hostname and undo the SSRF pin (#495)."""
    from app.services import ssrf_guard

    seen = {}

    def fake_pinned(url):
        seen["url"] = url
        return ssrf_guard.PinnedTarget(
            url="https://203.0.113.10/events",
            headers={"Host": "hooks.example.com"},
            extensions={"sni_hostname": "hooks.example.com"},
        )

    class FakeResponse:
        status_code = 200
        text = "ok"

    class FakeClient:
        def __init__(self, **kwargs):
            seen["client_kwargs"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, content=None, headers=None, extensions=None):
            seen["request"] = (url, headers, extensions)
            return FakeResponse()

    monkeypatch.setattr(outbound_webhooks, "pinned_target", fake_pinned)
    monkeypatch.setattr(outbound_webhooks.httpx, "AsyncClient", FakeClient)

    status_code, _, error = await outbound_webhooks._post_signed(
        HOOK_URL, "run.completed", {"event": "run.completed"}, secret=None
    )

    assert error is None
    assert status_code == 200
    assert seen["client_kwargs"]["trust_env"] is False
    assert seen["request"][0] == "https://203.0.113.10/events"


class TestSubscriptionDelivery:
    async def test_secret_returned_once_then_never_again(
        self, client, auth_headers, test_workspace
    ):
        """The signing secret shows at creation and in no later read."""
        created = await _create_sub(client, test_workspace["id"], auth_headers)
        assert created["secret"]
        assert len(created["secret"]) >= 32

        listed = await client.get(_sub_url(test_workspace["id"]), headers=auth_headers)
        assert listed.status_code == 200
        assert len(listed.json()) == 1
        assert "secret" not in listed.json()[0]
        assert listed.json()[0]["secret_hint"].endswith(created["secret"][-4:])

        one = await client.get(
            f"{_sub_url(test_workspace['id'])}/{created['id']}", headers=auth_headers
        )
        assert one.status_code == 200
        assert "secret" not in one.json()

    async def test_delivery_is_signed_and_verifiable(
        self, client, auth_headers, test_workspace, firestore_client, monkeypatch
    ):
        """A run event delivery carries an HMAC signature the receiver can verify."""
        ws_id = test_workspace["id"]
        created = await _create_sub(client, ws_id, auth_headers)
        calls = []
        monkeypatch.setattr("httpx.AsyncClient", _fake_http_client(calls))

        db = FirestoreDB(client=firestore_client)
        payload = {"event": "run.completed", "run_id": "r1", "status": "completed"}
        deliveries = await outbound_webhooks.dispatch_event(db, ws_id, "run.completed", payload)
        assert len(deliveries) == 1
        assert deliveries[0]["status"] == "delivered"
        assert len(calls) == 1
        assert calls[0]["headers"]["X-AgentOS-Event"] == "run.completed"
        header = calls[0]["headers"]["X-AgentOS-Signature"]
        timestamp = int(header.split(",")[0].split("=", 1)[1])
        assert outbound_webhooks.verify_signature(
            created["secret"], timestamp, calls[0]["content"], header
        )
        # A tampered body must not verify.
        assert not outbound_webhooks.verify_signature(
            created["secret"], timestamp, b'{"event": "run.completed", "run_id": "r2"}', header
        )

        logged = await client.get(
            f"{_sub_url(ws_id)}/deliveries/list", headers=auth_headers
        )
        assert logged.status_code == 200
        assert logged.json()[0]["status"] == "delivered"
        assert logged.json()[0]["event"] == "run.completed"

    async def test_unsubscribed_event_is_not_delivered(
        self, client, auth_headers, test_workspace, firestore_client, monkeypatch
    ):
        """A subscription only gets the events it asked for."""
        ws_id = test_workspace["id"]
        await _create_sub(client, ws_id, auth_headers, events=("run.completed",))
        calls = []
        monkeypatch.setattr("httpx.AsyncClient", _fake_http_client(calls))

        db = FirestoreDB(client=firestore_client)
        deliveries = await outbound_webhooks.dispatch_event(
            db, ws_id, "run.failed", {"event": "run.failed"}
        )
        assert deliveries == []
        assert calls == []

    async def test_bad_subscription_rejected(
        self, client, auth_headers, test_workspace
    ):
        """Unknown events and private URLs are refused at creation."""
        resp = await client.post(
            _sub_url(test_workspace["id"]),
            json={"url": HOOK_URL, "events": ["nope"]},
            headers=auth_headers,
        )
        assert resp.status_code == 400
        resp = await client.post(
            _sub_url(test_workspace["id"]),
            json={"url": "http://localhost:9/hook", "events": ["run.completed"]},
            headers=auth_headers,
        )
        assert resp.status_code == 400

    async def test_failed_delivery_retries_with_backoff(
        self, client, auth_headers, test_workspace, firestore_client, monkeypatch
    ):
        """A failed delivery stays failed with a retry time, then succeeds on retry."""
        ws_id = test_workspace["id"]
        created = await _create_sub(client, ws_id, auth_headers)
        calls = []
        monkeypatch.setattr("httpx.AsyncClient", _fake_http_client(calls, fail=True))

        db = FirestoreDB(client=firestore_client)
        deliveries = await outbound_webhooks.dispatch_event(
            db, ws_id, "run.completed", {"event": "run.completed", "run_id": "r1"}
        )
        assert deliveries[0]["status"] == "failed"
        assert deliveries[0]["attempts"] == 1
        assert deliveries[0]["next_retry_at"]
        assert deliveries[0]["delivered_at"] is None
        delivery_id = deliveries[0]["id"]

        # The hook is back up: a manual retry delivers the same payload.
        monkeypatch.setattr("httpx.AsyncClient", _fake_http_client(calls))
        resp = await client.post(
            f"{_sub_url(ws_id)}/deliveries/{delivery_id}/retry", headers=auth_headers
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "delivered"
        assert resp.json()["attempts"] == 2
        assert resp.json()["delivered_at"]
        assert len(calls) == 2  # the failed attempt plus the retry
        assert json.loads(calls[-1]["content"])["run_id"] == "r1"
        assert created["id"] == resp.json()["subscription_id"]


class TestBudgetAlertDelivery:
    async def test_failed_alert_not_marked_delivered(
        self, client, auth_headers, test_workspace, firestore_client, monkeypatch
    ):
        """A failed budget alert is retried on the next check, not dropped."""
        ws_id = test_workspace["id"]
        db = FirestoreDB(client=firestore_client)
        _record_call(db, ws_id, cost=2.0)
        calls = []
        monkeypatch.setattr("httpx.AsyncClient", _fake_http_client(calls, fail=True))

        await _set_budget(
            client, ws_id, auth_headers,
            monthly_limit_usd=1.0, alert_webhook="https://hooks.example.com/alert",
            hard_limit=False,
        )
        first = await client.get(f"/api/v1/workspaces/{ws_id}/budget", headers=auth_headers)
        assert first.status_code == 200
        assert any(a["type"] == "monthly_exceeded" for a in first.json()["alerts"])

        # The alert failed, so the next check tries again instead of
        # treating the breach as already notified.
        await client.get(f"/api/v1/workspaces/{ws_id}/budget", headers=auth_headers)
        assert len(calls) == 2

        logged = await client.get(
            f"{_sub_url(ws_id)}/deliveries/list", headers=auth_headers
        )
        assert all(d["status"] == "failed" for d in logged.json())
        assert all(d["event"] == "budget_alert" for d in logged.json())

        # Hook recovers: the next check delivers, and the one after stays quiet.
        monkeypatch.setattr("httpx.AsyncClient", _fake_http_client(calls))
        await client.get(f"/api/v1/workspaces/{ws_id}/budget", headers=auth_headers)
        assert len(calls) == 3
        await client.get(f"/api/v1/workspaces/{ws_id}/budget", headers=auth_headers)
        assert len(calls) == 3

    async def test_budget_alert_goes_to_subscription_signed(
        self, client, auth_headers, test_workspace, firestore_client, monkeypatch
    ):
        """A budget_alert subscription gets the alert, signed, without a legacy URL."""
        ws_id = test_workspace["id"]
        db = FirestoreDB(client=firestore_client)
        _record_call(db, ws_id, cost=2.0)
        created = await _create_sub(client, ws_id, auth_headers, events=("budget_alert",))
        calls = []
        monkeypatch.setattr("httpx.AsyncClient", _fake_http_client(calls))

        await _set_budget(
            client, ws_id, auth_headers, monthly_limit_usd=1.0, hard_limit=False,
        )
        resp = await client.get(f"/api/v1/workspaces/{ws_id}/budget", headers=auth_headers)
        assert resp.status_code == 200
        assert len(calls) == 1
        assert calls[0]["headers"]["X-AgentOS-Event"] == "budget_alert"
        header = calls[0]["headers"]["X-AgentOS-Signature"]
        timestamp = int(header.split(",")[0].split("=", 1)[1])
        assert outbound_webhooks.verify_signature(
            created["secret"], timestamp, calls[0]["content"], header
        )
        body = json.loads(calls[0]["content"])
        assert body["event"] == "budget_alert"
        assert body["alerts"][0]["type"] == "monthly_exceeded"


class TestPerAgentPerUserBudgets:
    async def test_per_agent_cap_blocks_only_that_agent(
        self, client, auth_headers, test_workspace, firestore_client
    ):
        """An agent over its cap is blocked; another agent keeps running."""
        ws_id = test_workspace["id"]
        db = FirestoreDB(client=firestore_client)
        _record_call(db, ws_id, cost=2.0, agent_id="agent-a")
        await _set_budget(
            client, ws_id, auth_headers,
            monthly_limit_usd=None, hard_limit=True,
            per_agent_limits={"agent-a": 1.0},
        )
        with pytest.raises(BudgetExceededError, match="agent budget"):
            guardrails.check_reservation(
                db, ws_id, {}, 0.0, "gpt-4o", [], None, agent_id="agent-a"
            )
        # The capped agent's neighbour is untouched by the same check.
        guardrails.check_reservation(
            db, ws_id, {}, 0.0, "gpt-4o", [], None, agent_id="agent-b"
        )
        guardrails.check_reservation(db, ws_id, {}, 0.0, "gpt-4o", [], None)

    async def test_per_user_cap_blocks_only_that_user(
        self, client, auth_headers, test_workspace, firestore_client
    ):
        """A user over their cap is blocked; another user keeps running."""
        ws_id = test_workspace["id"]
        db = FirestoreDB(client=firestore_client)
        _record_call(db, ws_id, cost=2.0, user_id="user-a")
        await _set_budget(
            client, ws_id, auth_headers,
            monthly_limit_usd=None, hard_limit=True,
            per_user_limits={"user-a": 1.0},
        )
        with pytest.raises(BudgetExceededError, match="user budget"):
            guardrails.check_reservation(
                db, ws_id, {}, 0.0, "gpt-4o", [], None, user_id="user-a"
            )
        guardrails.check_reservation(
            db, ws_id, {}, 0.0, "gpt-4o", [], None, user_id="user-b"
        )

    async def test_breakdown_by_agent_and_user(
        self, client, auth_headers, test_workspace, firestore_client
    ):
        """The breakdown reads the same llm_calls ledger, split by agent and user."""
        ws_id = test_workspace["id"]
        db = FirestoreDB(client=firestore_client)
        _record_call(db, ws_id, cost=1.0, agent_id="agent-a", user_id="user-a")
        _record_call(db, ws_id, cost=2.0, agent_id="agent-a", user_id="user-b")
        _record_call(db, ws_id, cost=0.5, agent_id="agent-b", user_id="user-a")
        _record_call(db, ws_id, cost=0.25)  # no agent, no user

        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/budget/costs/breakdown", headers=auth_headers
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_cost_usd"] == 3.75
        assert data["total_calls"] == 4
        by_agent = {row["agent_id"]: row for row in data["by_agent"]}
        assert by_agent["agent-a"]["cost_usd"] == 3.0
        assert by_agent["agent-a"]["calls"] == 2
        assert by_agent["agent-b"]["cost_usd"] == 0.5
        assert by_agent["unknown"]["cost_usd"] == 0.25
        by_user = {row["user_id"]: row for row in data["by_user"]}
        assert by_user["user-a"]["cost_usd"] == 1.5
        assert by_user["user-b"]["cost_usd"] == 2.0
        assert by_user["unknown"]["cost_usd"] == 0.25

    async def test_check_budget_reports_scoped_caps(
        self, client, auth_headers, test_workspace, firestore_client
    ):
        """GET budget shows each capped agent/user with its spend, without blocking the workspace."""
        ws_id = test_workspace["id"]
        db = FirestoreDB(client=firestore_client)
        _record_call(db, ws_id, cost=2.0, agent_id="agent-a", user_id="user-a")
        await _set_budget(
            client, ws_id, auth_headers,
            monthly_limit_usd=None, hard_limit=True,
            per_agent_limits={"agent-a": 1.0},
            per_user_limits={"user-a": 5.0},
        )
        resp = await client.get(f"/api/v1/workspaces/{ws_id}/budget", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["blocked"] is False  # scoped caps never block the workspace
        assert data["per_agent"] == [
            {"agent_id": "agent-a", "name": "Unrecorded agent", "limit": 1.0, "spent": 2.0, "blocked": True}
        ]
        assert data["per_user"] == [
            {"user_id": "user-a", "name": "Unrecorded user", "limit": 5.0, "spent": 2.0, "blocked": False}
        ]
        assert any(a["type"] == "agent_budget_exceeded" for a in data["alerts"])
