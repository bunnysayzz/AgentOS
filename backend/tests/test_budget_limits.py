"""Tests for budget tracking (LLM-call ledger) and hard-limit enforcement."""

import json

from httpx import AsyncClient

from app.core.db import FirestoreDB, stamp
from app.core.enums import LLMProvider
from app.services import budget_service, demo_service, mcp_service


def _record_call(
    db: FirestoreDB, workspace_id: str, cost: float = 0.25, tokens: int = 100,
    *, is_error: bool = False, provider: str | None = None, model_name: str | None = None,
    agent_id: str | None = None, user_id: str | None = None,
) -> dict:
    """Insert an LLM call directly into the ledger (as the gateway would).

    A failed call records 0 tokens and $0, the way the gateway records
    a total failure (streaming and non-streaming paths both do).
    """
    call = stamp({
        "workspace_id": str(workspace_id),
        "agent_id": agent_id,
        "user_id": user_id,
        "execution_id": None,
        "provider": provider or LLMProvider.OPENAI.value,
        "model_name": model_name or "gpt-4o",
        "system_prompt": None,
        "messages": [],
        "temperature": 0.7,
        "max_tokens": None,
        "response_content": "ok" if not is_error else "",
        "finish_reason": "stop" if not is_error else "error",
        "prompt_tokens": 0 if is_error else tokens,
        "completion_tokens": 0 if is_error else tokens,
        "total_tokens": 0 if is_error else tokens * 2,
        "cost_usd": 0.0 if is_error else cost,
        "duration_ms": 100,
        "is_cached": False,
        "is_error": is_error,
        "error_message": None if not is_error else "Streaming failed: 404",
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


class TestBudgetTracksLedger:
    async def test_budget_reads_llm_call_ledger(
        self, client, auth_headers, test_workspace, firestore_client
    ):
        """The Budget page must reflect real recorded LLM calls (llm_calls)."""
        db = FirestoreDB(client=firestore_client)
        _record_call(db, test_workspace["id"], cost=1.25, tokens=500)

        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/budget", headers=auth_headers
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["monthly"]["total_calls"] == 1
        assert data["monthly"]["total_cost_usd"] == 1.25
        assert data["monthly"]["total_tokens"] == 1000
        assert data["daily"]["total_cost_usd"] == 1.25
        assert data["monthly"]["by_model"] == {"openai/gpt-4o": {"calls": 1, "tokens": 1000, "cost_usd": 1.25}}

    async def test_cost_breakdown_shows_names_not_uuids(
        self, client, auth_headers, test_user, test_workspace, firestore_client
    ):
        """Cost by Agent / Cost by User render names, never raw UUIDs."""
        db = FirestoreDB(client=firestore_client)
        agent = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/agents/",
                json={"name": "Researcher", "model_name": "gpt-4o"},
                headers=auth_headers,
            )
        ).json()
        _record_call(
            db, test_workspace["id"], cost=1.0,
            agent_id=agent["id"], user_id=test_user["id"],
        )
        _record_call(db, test_workspace["id"], cost=0.5)

        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/budget/costs/breakdown",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        by_agent = {row["agent_id"]: row for row in resp.json()["by_agent"]}
        assert by_agent[agent["id"]]["name"] == "Researcher"
        assert by_agent["unknown"]["name"] == "Unrecorded agent"
        by_user = {row["user_id"]: row for row in resp.json()["by_user"]}
        assert by_user[test_user["id"]]["name"] == "Test User"
        assert by_user["unknown"]["name"] == "Unrecorded user"

        # Per-agent cap entries carry the name too.
        await _set_budget(
            client, test_workspace["id"], auth_headers,
            per_agent_limits={agent["id"]: 5},
        )
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/budget", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        per_agent = resp.json()["per_agent"]
        assert len(per_agent) == 1
        assert per_agent[0]["name"] == "Researcher"
        assert per_agent[0]["spent"] == 1.0

    async def test_failed_call_is_not_spend(
        self, client, auth_headers, test_workspace, firestore_client
    ):
        """A failed chat (0 tokens, $0) must not show up in Cost by Model.

        The gateway records total failures in the ledger for
        observability; a model/provider mismatch (google + gpt-4o-mini)
        once surfaced here as a phantom 1-call, 0-token row.
        """
        db = FirestoreDB(client=firestore_client)
        _record_call(db, test_workspace["id"], cost=1.25, tokens=500)
        _record_call(
            db, test_workspace["id"], is_error=True,
            provider=LLMProvider.GOOGLE.value, model_name="gpt-4o-mini",
        )

        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/budget", headers=auth_headers
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["monthly"]["total_calls"] == 1
        assert data["monthly"]["total_cost_usd"] == 1.25
        assert data["monthly"]["total_tokens"] == 1000
        assert "google/gpt-4o-mini" not in data["monthly"]["by_model"]
        assert data["monthly"]["by_model"] == {"openai/gpt-4o": {"calls": 1, "tokens": 1000, "cost_usd": 1.25}}

    async def test_exceeded_limit_raises_alert(self, client, auth_headers, test_workspace, firestore_client):
        db = FirestoreDB(client=firestore_client)
        _record_call(db, test_workspace["id"], cost=1.25)
        await _set_budget(
            client, test_workspace["id"], auth_headers,
            monthly_limit_usd=1.0, alert_threshold_pct=80, hard_limit=False,
        )

        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/budget", headers=auth_headers
        )
        data = resp.json()
        assert any(a["type"] == "monthly_exceeded" for a in data["alerts"])
        # No hard limit → warned but not blocked
        assert data["blocked"] is False

    async def test_zero_limit_blocks_any_spend(self, client, auth_headers, test_workspace, firestore_client):
        """A $0 monthly limit with hard_limit must block the very first call."""
        db = FirestoreDB(client=firestore_client)
        _record_call(db, test_workspace["id"], cost=0.01)
        await _set_budget(
            client, test_workspace["id"], auth_headers,
            monthly_limit_usd=0.0, hard_limit=True,
        )

        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/budget", headers=auth_headers
        )
        assert resp.json()["blocked"] is True


class TestHardLimitEnforcement:
    async def test_chat_blocked_when_over_hard_limit(
        self, client, auth_headers, test_workspace, firestore_client
    ):
        ws_id = test_workspace["id"]
        db = FirestoreDB(client=firestore_client)
        _record_call(db, ws_id, cost=2.0)
        await _set_budget(client, ws_id, auth_headers, monthly_limit_usd=1.0, hard_limit=True)

        chat = await client.post(
            "/api/v1/mcp/chat/completions",
            params={"workspace_id": ws_id},
            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
            headers=auth_headers,
        )
        assert chat.status_code == 402
        assert "budget" in chat.json()["detail"].lower()

    async def test_chat_allowed_when_over_budget_but_no_hard_limit(
        self, client, auth_headers, test_workspace, firestore_client
    ):
        ws_id = test_workspace["id"]
        db = FirestoreDB(client=firestore_client)
        _record_call(db, ws_id, cost=5.0)
        await _set_budget(client, ws_id, auth_headers, monthly_limit_usd=1.0, hard_limit=False)

        chat = await client.post(
            "/api/v1/mcp/chat/completions",
            params={"workspace_id": ws_id},
            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
            headers=auth_headers,
        )
        # No hard limit → the request proceeds (no providers configured, so the
        # gateway answers with its usual simulated all-providers-unavailable 200).
        assert chat.status_code == 200

    async def test_non_member_cannot_reach_budget_gated_chat(
        self, client, auth_headers, second_user, test_workspace, firestore_client
    ):
        """Chat scoped to a workspace stays access-controlled regardless of budget."""
        ws_id = test_workspace["id"]
        db = FirestoreDB(client=firestore_client)
        _record_call(db, ws_id, cost=2.0)
        await _set_budget(client, ws_id, auth_headers, monthly_limit_usd=1.0, hard_limit=True)

        # second_user is not a member → access denied before budget logic runs
        chat = await client.post(
            "/api/v1/mcp/chat/completions",
            params={"workspace_id": ws_id},
            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
            headers=second_user["auth_headers"],
        )
        assert chat.status_code == 403

    async def test_test_run_refused_when_it_would_exceed_hard_limit(
        self, client, auth_headers, test_workspace, db_session
    ):
        """C7 (plan 7.4): a test run whose pre-flight estimate exceeds
        the remaining hard-limited budget is refused before it starts,
        and no execution row is created."""
        from app.core.enums import AgentStatus, WorkflowStatus
        from app.schemas.agent import AgentCreate
        from app.schemas.workflow import WorkflowCreate
        from app.services import agent_service, workflow_service

        ws_id = test_workspace["id"]
        await _set_budget(
            client, ws_id, auth_headers,
            monthly_limit_usd=0.0, daily_limit_usd=0.0, hard_limit=True,
        )
        agent = await agent_service.create_agent(
            db_session,
            ws_id,
            AgentCreate(
                name="Budget Agent",
                system_prompt="You are a test agent.",
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
            ),
        )
        agent["status"] = AgentStatus.ACTIVE.value
        db_session.set(agent_service.AGENTS, agent["id"], agent)
        wf = await workflow_service.create_workflow(
            db_session,
            ws_id,
            WorkflowCreate(
                name="Budget Flow",
                dag_definition={
                    "nodes": [{"id": "a1", "type": "agent", "name": "Budget Agent"}],
                    "edges": [],
                },
            ),
        )
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)

        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/workflows/{wf['id']}/execute",
            json={"is_test": True},
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "budget" in resp.json()["detail"].lower()
        rows = db_session.query(
            workflow_service.WORKFLOW_EXECUTIONS, "workflow_id", str(wf["id"])
        )
        assert rows == []

    async def test_test_run_allowed_when_estimate_fits_budget(
        self, client, auth_headers, test_workspace, db_session
    ):
        """Same setup with room in the budget: the test run starts."""
        from app.core.enums import AgentStatus, WorkflowStatus
        from app.schemas.agent import AgentCreate
        from app.schemas.workflow import WorkflowCreate
        from app.services import agent_service, workflow_service

        ws_id = test_workspace["id"]
        await _set_budget(
            client, ws_id, auth_headers,
            monthly_limit_usd=25.0, daily_limit_usd=5.0, hard_limit=True,
        )
        agent = await agent_service.create_agent(
            db_session,
            ws_id,
            AgentCreate(
                name="Budget Agent",
                system_prompt="You are a test agent.",
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
            ),
        )
        agent["status"] = AgentStatus.ACTIVE.value
        db_session.set(agent_service.AGENTS, agent["id"], agent)
        wf = await workflow_service.create_workflow(
            db_session,
            ws_id,
            WorkflowCreate(
                name="Budget Flow",
                dag_definition={
                    "nodes": [{"id": "a1", "type": "agent", "name": "Budget Agent"}],
                    "edges": [],
                },
            ),
        )
        wf["status"] = WorkflowStatus.ACTIVE.value
        db_session.set(workflow_service.WORKFLOWS, wf["id"], wf)

        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/workflows/{wf['id']}/execute",
            json={"is_test": True},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["is_test"] is True


class TestWebhookAlerts:
    async def test_webhook_fires_once_per_threshold(
        self, client, auth_headers, test_workspace, firestore_client, monkeypatch
    ):
        """Alert webhooks deliver once per threshold crossing, not on every check."""
        ws_id = test_workspace["id"]
        db = FirestoreDB(client=firestore_client)
        _record_call(db, ws_id, cost=2.0)

        calls = []

        class FakeClient:
            def __init__(self, timeout=5, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, json=None, content=None, headers=None, extensions=None):
                # Alert delivery posts a signed JSON body; parse it back
                # so the assertions below read the payload either way.
                import json as _json  # the json= parameter shadows the module
                body = json if json is not None else _json.loads(content or b"null")
                calls.append((url, body))

        monkeypatch.setattr("httpx.AsyncClient", FakeClient)

        await _set_budget(
            client, ws_id, auth_headers,
            monthly_limit_usd=1.0, alert_webhook="https://hooks.example.com/alert",
            hard_limit=False,
        )

        first = await client.get(f"/api/v1/workspaces/{ws_id}/budget", headers=auth_headers)
        assert first.status_code == 200
        assert len(calls) == 1
        assert calls[0][0] == "https://93.184.216.34/alert"
        assert calls[0][1]["event"] == "budget_alert"
        assert calls[0][1]["blocked"] is False

        # Same state on the next check → no duplicate delivery
        await client.get(f"/api/v1/workspaces/{ws_id}/budget", headers=auth_headers)
        assert len(calls) == 1

    async def test_webhook_clears_when_budget_heals(
        self, client, auth_headers, test_workspace, firestore_client, monkeypatch
    ):
        """Once spend drops back under the limit, the next crossing alerts again."""
        ws_id = test_workspace["id"]
        db = FirestoreDB(client=firestore_client)
        _record_call(db, ws_id, cost=2.0)

        calls = []

        class FakeClient:
            def __init__(self, timeout=5, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, json=None, content=None, headers=None, extensions=None):
                # Alert delivery posts a signed JSON body; parse it back
                # so the assertions below read the payload either way.
                import json as _json  # the json= parameter shadows the module
                body = json if json is not None else _json.loads(content or b"null")
                calls.append((url, body))

        monkeypatch.setattr("httpx.AsyncClient", FakeClient)

        await _set_budget(
            client, ws_id, auth_headers,
            monthly_limit_usd=1.0, alert_webhook="https://hooks.example.com/alert",
        )
        await client.get(f"/api/v1/workspaces/{ws_id}/budget", headers=auth_headers)
        assert len(calls) == 1

        # Spend drops below the limit → state clears.
        await _set_budget(client, ws_id, auth_headers, monthly_limit_usd=100.0)
        await client.get(f"/api/v1/workspaces/{ws_id}/budget", headers=auth_headers)
        assert len(calls) == 1  # nothing to alert while healthy

        # Breach again → alerts once more.
        await _set_budget(client, ws_id, auth_headers, monthly_limit_usd=1.0)
        await client.get(f"/api/v1/workspaces/{ws_id}/budget", headers=auth_headers)
        assert len(calls) == 2


class TestDemoBudgetHardLimit:
    """The seeded demo workspace is hard-capped, not just alerted.

    The public demo runs on the instance provider key, so a soft demo
    budget would let guests spend past the cap. A fresh seed must store
    hard_limit True, and a chat past the cap must be refused.
    """

    async def test_seeded_demo_budget_is_hard_limited(
        self, client, auth_headers, firestore_client
    ):
        seed = await client.post("/api/v1/demo/seed", headers=auth_headers)
        assert seed.status_code == 201, seed.text
        ws_id = seed.json()["id"]

        resp = await client.get(
            f"/api/v1/workspaces/{ws_id}/budget", headers=auth_headers
        )
        assert resp.status_code == 200
        budget = resp.json()["budget"]
        assert budget["monthly_limit_usd"] == 25.0
        assert budget["daily_limit_usd"] == 5.0
        assert budget["hard_limit"] is True

        # Spend past both caps, then a chat must be refused, not served.
        db = FirestoreDB(client=firestore_client)
        _record_call(db, ws_id, cost=30.0)

        chat = await client.post(
            "/api/v1/mcp/chat/completions",
            params={"workspace_id": ws_id},
            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
            headers=auth_headers,
        )
        assert chat.status_code == 402
        assert "budget" in chat.json()["detail"].lower()

    async def test_public_demo_seed_keeps_its_budget(self, db_session):
        """The public demo path (guest demo + hourly reset) keeps the hard cap.

        The signed-in /demo/seed path returns the seeded row without
        writing it back, so its budget survived and the test above passed.
        The public path flags the row is_demo and writes the whole row
        back: with the stale in-memory dict that wiped the budget the seed
        had just stored, so the Budget page showed "No budget configured"
        after every reset.
        """
        ws = await demo_service.seed_public_demo_workspace(db_session)
        stored = db_session.get("workspaces", str(ws["id"]))
        budget = (stored.get("settings") or {}).get("budget") or {}
        assert budget.get("monthly_limit_usd") == 25.0
        assert budget.get("daily_limit_usd") == 5.0
        assert budget.get("hard_limit") is True

        # And after a reset (the live hourly path), the replacement keeps it.
        await demo_service.reset_demo_workspace(db_session)
        new = await demo_service.get_demo_workspace(db_session)
        assert new is not None
        stored = db_session.get("workspaces", str(new["id"]))
        budget = (stored.get("settings") or {}).get("budget") or {}
        assert budget.get("monthly_limit_usd") == 25.0
        assert budget.get("daily_limit_usd") == 5.0
        assert budget.get("hard_limit") is True


class TestDefaultBudgetCap:
    """New workspaces start capped; pre-cap workspaces keep working."""

    async def test_new_workspace_gets_capped_default(
        self, client, auth_headers, test_workspace
    ):
        """A workspace created with no explicit budget is $10/month, hard limit."""
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/budget", headers=auth_headers
        )
        assert resp.status_code == 200
        budget = resp.json()["budget"]
        assert budget["monthly_limit_usd"] == 10.0
        assert budget["hard_limit"] is True

    async def test_new_workspace_blocks_spend_over_default_cap(
        self, client, auth_headers, test_workspace, firestore_client
    ):
        """A registered non-admin user cannot spend past the default cap.

        No budget was ever set on this workspace: the $10 default alone
        must block the call once the ledger passes it.
        """
        ws_id = test_workspace["id"]
        db = FirestoreDB(client=firestore_client)
        _record_call(db, ws_id, cost=10.50)

        chat = await client.post(
            "/api/v1/mcp/chat/completions",
            params={"workspace_id": ws_id},
            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
            headers=auth_headers,
        )
        assert chat.status_code == 402
        assert "budget" in chat.json()["detail"].lower()

    async def test_pre_cap_workspace_keeps_unlimited_default(self, db_session):
        """A workspace stored with no budget (created before the cap)
        keeps the old unlimited default instead of suddenly blocking."""
        ws = stamp({
            "name": "Legacy Workspace",
            "slug": "legacy-workspace",
            "owner_id": "legacy-owner",
            "settings": None,
            "member_count": 1,
        })
        db_session.add(budget_service.WORKSPACES, ws)
        budget = budget_service.get_budget_settings(db_session, ws["id"])
        assert budget["monthly_limit_usd"] is None
        assert budget["hard_limit"] is False

    async def test_unknown_workspace_fails_closed(self, db_session):
        """A workspace id with no doc gets the capped default, not unlimited."""
        budget = budget_service.get_budget_settings(db_session, "no-such-workspace")
        assert budget["monthly_limit_usd"] == 10.0
        assert budget["hard_limit"] is True
