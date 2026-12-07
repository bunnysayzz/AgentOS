"""T14: eval run summary gains total_cost_usd and total_tokens.

Spend is the sum of the llm_calls rows tagged with the eval run id,
computed when the run completes and stored on the run row, never
recomputed on read (the G7 write-once pattern). The eval page shows
the spend next to the pass rate.
"""

import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB, new_id, now_iso
from app.core.enums import LLMProvider
from app.schemas.mcp import ProviderConfigCreate
from app.services import eval_service, mcp_service, provider_service


def _seed_call(db, run_id, cost, tokens, workspace_id):
    """One llm_calls row tagged with an eval run id."""
    db.add(mcp_service.LLM_CALLS, {
        "id": new_id(),
        "workspace_id": workspace_id,
        "eval_run_id": run_id,
        "cost_usd": cost,
        "total_tokens": tokens,
        "prompt_tokens": tokens,
        "completion_tokens": 0,
        "created_at": now_iso(),
    })


def _ledger_spend(db, run_id):
    """The llm_calls sums for one eval run id, the source of truth."""
    rows = [c for c in db.query(mcp_service.LLM_CALLS) if c.get("eval_run_id") == run_id]
    return {
        "total_cost_usd": round(sum(float(c.get("cost_usd") or 0) for c in rows), 6),
        "total_tokens": sum(int(c.get("total_tokens") or 0) for c in rows),
    }


async def _create_suite_and_run(client, headers, ws_id, test_cases=None):
    suite_resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/evaluations/suites",
        json={"name": "Spend Suite", "test_cases": test_cases or []},
        headers=headers,
    )
    assert suite_resp.status_code == 200, suite_resp.text
    run_resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/evaluations/runs",
        json={"suite_id": suite_resp.json()["id"], "model_name": "llama-3.3-70b-versatile"},
        headers=headers,
    )
    assert run_resp.status_code == 200, run_resp.text
    return suite_resp.json(), run_resp.json()


async def _record_result(client, headers, ws_id, run_id, score=0.9):
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/evaluations/runs/{run_id}/results",
        json={
            "test_case_id": "tc-1",
            "input": "case",
            "actual_output": "agent reply",
            "score": score,
            "passed": score >= 0.7,
        },
        headers=headers,
    )
    assert resp.status_code == 200, resp.text


def _transport_fake(content="answer", prompt=10, completion=5):
    """Fake provider HTTP call, so the real gateway writes real ledger rows."""

    async def fake_call(api_key, messages, model, temperature, max_tokens, base_url="https://api.openai.com/v1", **kwargs):
        return {
            "choices": [{"message": {"role": "assistant", "content": f"{content} from {model}"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        }

    return fake_call


class TestT14CompleteStoresSpend:
    async def test_complete_stores_ledger_sums_in_summary(self, client, auth_headers, test_workspace, db_session):
        ws = test_workspace["id"]
        _, run = await _create_suite_and_run(client, auth_headers, ws)
        run_id = run["id"]
        await _record_result(client, auth_headers, ws, run_id)

        _seed_call(db_session, run_id, 0.0015, 120, ws)
        _seed_call(db_session, run_id, 0.0025, 80, ws)
        _seed_call(db_session, "some-other-run", 9.99, 9999, ws)

        completed = await client.post(
            f"/api/v1/workspaces/{ws}/evaluations/runs/{run_id}/complete",
            headers=auth_headers,
        )
        assert completed.status_code == 200, completed.text
        summary = completed.json()["summary"]
        assert summary["total_cost_usd"] == 0.004
        assert summary["total_tokens"] == 200
        # The old summary fields are untouched.
        assert summary["total"] == 1
        assert summary["pass_rate"] == 100.0

        # The GET response exposes the same two fields.
        fetched = await client.get(
            f"/api/v1/workspaces/{ws}/evaluations/runs/{run_id}",
            headers=auth_headers,
        )
        assert fetched.status_code == 200
        assert fetched.json()["summary"]["total_cost_usd"] == 0.004
        assert fetched.json()["summary"]["total_tokens"] == 200

    async def test_complete_with_no_calls_stores_zeros(self, client, auth_headers, test_workspace):
        ws = test_workspace["id"]
        _, run = await _create_suite_and_run(client, auth_headers, ws)
        run_id = run["id"]
        await _record_result(client, auth_headers, ws, run_id)

        completed = await client.post(
            f"/api/v1/workspaces/{ws}/evaluations/runs/{run_id}/complete",
            headers=auth_headers,
        )
        assert completed.status_code == 200, completed.text
        summary = completed.json()["summary"]
        assert summary["total_cost_usd"] == 0.0
        assert summary["total_tokens"] == 0

    async def test_stored_spend_does_not_change_when_calls_arrive_later(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws = test_workspace["id"]
        _, run = await _create_suite_and_run(client, auth_headers, ws)
        run_id = run["id"]
        await _record_result(client, auth_headers, ws, run_id)
        _seed_call(db_session, run_id, 0.001, 100, ws)

        completed = await client.post(
            f"/api/v1/workspaces/{ws}/evaluations/runs/{run_id}/complete",
            headers=auth_headers,
        )
        assert completed.json()["summary"]["total_cost_usd"] == 0.001
        assert completed.json()["summary"]["total_tokens"] == 100

        # Later ledger rows for the same run must not move the stored totals.
        _seed_call(db_session, run_id, 0.5, 5000, ws)
        fetched = await client.get(
            f"/api/v1/workspaces/{ws}/evaluations/runs/{run_id}",
            headers=auth_headers,
        )
        assert fetched.status_code == 200
        assert fetched.json()["summary"]["total_cost_usd"] == 0.001
        assert fetched.json()["summary"]["total_tokens"] == 100


class TestT14ExecuteStoresSpend:
    async def test_execute_stores_ledger_sums_in_summary(
        self, client, auth_headers, test_workspace, db_session, monkeypatch
    ):
        await provider_service.upsert_provider_config(
            db_session,
            ProviderConfigCreate(provider=LLMProvider.GROQ, api_key="<redacted>", base_url="https://api.groq.com/openai/v1"),
        )
        monkeypatch.setattr(
            mcp_service, "_call_openai_compatible",
            _transport_fake(content="The refund window is 30 days."),
        )
        ws = test_workspace["id"]
        _, run = await _create_suite_and_run(
            client, auth_headers, ws,
            test_cases=[{"id": "case-1", "input": "Refund policy question", "expected_output": "30 days", "criteria": "Mentions the refund window"}],
        )
        run_id = run["id"]
        _seed_call(db_session, run_id, 0.01, 50, ws)

        resp = await client.post(
            f"/api/v1/workspaces/{ws}/evaluations/runs/{run_id}/execute",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["status"] == "completed"
        expected = _ledger_spend(db_session, run_id)
        assert data["summary"]["total_cost_usd"] == expected["total_cost_usd"]
        assert data["summary"]["total_tokens"] == expected["total_tokens"]
        # The live case and judge calls are in the totals, not just the seed.
        assert data["summary"]["total_tokens"] > 50

        # Write-once on the execute path too: later rows do not move it.
        _seed_call(db_session, run_id, 0.5, 5000, ws)
        fetched = await client.get(
            f"/api/v1/workspaces/{ws}/evaluations/runs/{run_id}",
            headers=auth_headers,
        )
        assert fetched.json()["summary"]["total_cost_usd"] == expected["total_cost_usd"]
        assert fetched.json()["summary"]["total_tokens"] == expected["total_tokens"]


class TestT14ServiceLevel:
    async def test_service_complete_matches_ledger(self, db_session):
        ws = "ws-t14"
        suite = eval_service.create_eval_suite(db_session, ws, "T14 Suite")
        run = eval_service.create_eval_run(db_session, ws, suite["id"])
        _seed_call(db_session, run["id"], 0.003, 42, ws)
        done = eval_service.complete_eval_run(db_session, run["id"])
        assert done["summary"]["total_cost_usd"] == 0.003
        assert done["summary"]["total_tokens"] == 42
