"""#424: budget reads scan the ledger once and stay date-bounded.

check_budget used to scan llm_calls for the month and again for the
day, and get_cost_breakdown read every run the workspace ever had.
Daily totals now derive from the monthly rows, and the breakdown
runs query is date-bounded through query_since.
"""

from datetime import datetime, timedelta, timezone

from app.core.collections import LLM_CALLS, RUNS, WORKSPACES
from app.core.db import SQLiteDB, stamp
from app.services import budget_service


def _call(db, when, cost):
    db.add(LLM_CALLS, stamp({
        "workspace_id": "ws-1", "agent_id": "a1", "user_id": "u1",
        "provider": "openai", "model_name": "gpt-4o",
        "prompt_tokens": 10, "completion_tokens": 5,
        "cost_usd": cost, "is_error": False, "created_at": when,
    }))


def test_check_budget_scans_ledger_once_and_derives_daily(tmp_path):
    db = SQLiteDB(path=str(tmp_path / "budget.db"))
    db.set(WORKSPACES, "ws-1", {"id": "ws-1", "settings": {}})
    now = datetime.now(timezone.utc)
    _call(db, now.isoformat(), 1.0)
    # Earlier this month (or yesterday on the 1st, still counted in
    # neither daily nor, on the 1st, monthly): only assert the scan
    # count and that daily never exceeds monthly.
    _call(db, (now - timedelta(days=1)).isoformat(), 2.0)

    scans = []
    real_query_since = db.query_since

    def counting_query_since(coll, field, value, since_iso, limit=None):
        if coll == LLM_CALLS:
            scans.append(since_iso)
        return real_query_since(coll, field, value, since_iso, limit)

    db.query_since = counting_query_since
    result = budget_service.check_budget(db, "ws-1")

    assert len(scans) == 1
    assert result["daily"]["total_calls"] == 1
    assert result["daily"]["total_cost_usd"] == 1.0
    assert result["monthly"]["total_calls"] >= result["daily"]["total_calls"]
    assert result["monthly"]["total_cost_usd"] >= result["daily"]["total_cost_usd"]


def test_breakdown_runs_query_is_date_bounded(tmp_path):
    db = SQLiteDB(path=str(tmp_path / "breakdown.db"))
    db.set(WORKSPACES, "ws-1", {"id": "ws-1", "settings": {}})
    now = datetime.now(timezone.utc)
    db.add(RUNS, stamp({
        "workspace_id": "ws-1", "agent_id": "a1", "status": "completed",
        "outcome": "accepted", "completed_at": now.isoformat(),
        "created_at": now.isoformat(),
    }))
    # A run from long before the period must not be read at all.
    old = (now - timedelta(days=400)).isoformat()
    db.add(RUNS, stamp({
        "workspace_id": "ws-1", "agent_id": "a1", "status": "completed",
        "outcome": "accepted", "completed_at": old, "created_at": old,
    }))

    since_bounds = []
    real_query_since = db.query_since

    def counting_query_since(coll, field, value, since_iso, limit=None):
        if coll == RUNS:
            since_bounds.append(since_iso)
        return real_query_since(coll, field, value, since_iso, limit)

    db.query_since = counting_query_since
    breakdown = budget_service.get_cost_breakdown(db, "ws-1", "monthly")

    assert len(since_bounds) == 1
    assert breakdown["accepted_runs"] == 1
