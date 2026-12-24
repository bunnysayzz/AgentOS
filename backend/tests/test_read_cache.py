"""Tests for the dashboard/counts read cache (app.services.read_cache).

Covers the TTL cache, single-flight dedup, stale-on-quota fallback,
retry + 503 on timeout, and per-caller cache isolation. The compute
functions are monkeypatched where the test needs a controlled failure;
the HTTP tests below exercise the real endpoints end to end.
"""

import asyncio

import pytest
from fastapi import HTTPException

from app.services import circuit_breaker, dashboard_service, read_cache
from app.services.workspace_service import create_workspace
from app.schemas.workspace import WorkspaceCreate


@pytest.fixture(autouse=True)
def _reset_read_cache_state():
    """Each test starts with an empty cache and a closed read breaker."""
    read_cache.clear_read_cache()
    circuit_breaker.reset_breaker(read_cache.READ_BREAKER_ID)
    yield
    read_cache.clear_read_cache()
    circuit_breaker.reset_breaker(read_cache.READ_BREAKER_ID)


def _quota_error() -> Exception:
    """A ResourceExhausted-shaped error without google-cloud installed."""
    cls = type("ResourceExhausted", (Exception,), {})
    return cls("Quota exceeded for quota metric 'Read requests'.")


def _expire_entries() -> None:
    """Age every cached entry past its TTL (stale, but still present).

    A fresh entry is served fresh without ever calling the fetch, so
    the stale-fallback tests need expired entries to reach the fetch.
    """
    for entry in read_cache._cache.values():
        entry["cached_at"] -= read_cache.READ_CACHE_TTL_SECONDS + 1


async def _make_user_workspace(db_session, user_id: str = "cache-test-user"):
    """One user with one workspace, seeded straight into the store."""
    user = {"id": user_id}
    ws = await create_workspace(
        db_session, WorkspaceCreate(name="Cache Ws", slug=None, description=""), user
    )
    return user, ws


# ─── TTL cache ───────────────────────────────────────────────────────


async def test_dashboard_stats_cached_within_ttl(db_session):
    """A repeat load inside the TTL costs zero fresh reads.

    The second call still reports the old agent count even after an
    agent row lands, and only a cache clear surfaces the new count.
    """
    user, ws = await _make_user_workspace(db_session)
    first = await dashboard_service.get_dashboard_stats(
        db_session, user=user, workspace_id=ws["id"]
    )
    assert first["stale"] is False
    assert first["cached_at"]
    assert first["workspace"]["agent_count"] == 0

    db_session.add("agents", {"workspace_id": ws["id"], "name": "A1"})
    second = await dashboard_service.get_dashboard_stats(
        db_session, user=user, workspace_id=ws["id"]
    )
    assert second["workspace"]["agent_count"] == 0
    # Inside the TTL the cache is the designed answer: not stale,
    # but honest about coming from cache with its original time.
    assert second["stale"] is False
    assert second["from_cache"] is True
    assert second["cached_at"] == first["cached_at"]

    read_cache.clear_read_cache()
    third = await dashboard_service.get_dashboard_stats(
        db_session, user=user, workspace_id=ws["id"]
    )
    assert third["workspace"]["agent_count"] == 1


async def test_resource_counts_cached_within_ttl(db_session):
    """Workspace resource counts are cached the same way."""
    _user, ws = await _make_user_workspace(db_session)
    first = await dashboard_service.get_workspace_resource_counts(db_session, ws["id"])
    assert first["stale"] is False
    assert first["agent_count"] == 0

    db_session.add("agents", {"workspace_id": ws["id"], "name": "A1"})
    second = await dashboard_service.get_workspace_resource_counts(db_session, ws["id"])
    assert second["agent_count"] == 0

    read_cache.clear_read_cache()
    third = await dashboard_service.get_workspace_resource_counts(db_session, ws["id"])
    assert third["agent_count"] == 1


async def test_cached_payload_is_a_copy(db_session):
    """Callers mutating the payload (member_count) never poison the cache."""
    _user, ws = await _make_user_workspace(db_session)
    first = await dashboard_service.get_workspace_resource_counts(db_session, ws["id"])
    first["member_count"] = 99
    first["agent_count"] = 99
    second = await dashboard_service.get_workspace_resource_counts(db_session, ws["id"])
    assert second["agent_count"] == 0
    assert "member_count" not in second


async def test_cache_isolated_per_user_workspace_and_days(db_session, monkeypatch):
    """Different callers, workspaces and day windows never share entries."""
    user_a, ws_a = await _make_user_workspace(db_session, "user-a")
    user_b, ws_b = await _make_user_workspace(db_session, "user-b")
    calls = 0

    async def counting_compute(db, user, workspace_id=None, days=30):
        nonlocal calls
        calls += 1
        return {
            "workspaces": [],
            "workspace_count": 0,
            "first_ws": ws_a["id"] if user["id"] == "user-a" else ws_b["id"],
            "days": days,
        }

    monkeypatch.setattr(
        dashboard_service, "_compute_dashboard_stats", counting_compute
    )
    stats_a = await dashboard_service.get_dashboard_stats(db_session, user=user_a)
    stats_b = await dashboard_service.get_dashboard_stats(db_session, user=user_b)
    stats_a_7d = await dashboard_service.get_dashboard_stats(
        db_session, user=user_a, days=7
    )
    assert calls == 3
    assert stats_a["first_ws"] == ws_a["id"]
    assert stats_b["first_ws"] == ws_b["id"]
    assert stats_a_7d["days"] == 7
    # Repeat loads hit the cache: no further computes.
    await dashboard_service.get_dashboard_stats(db_session, user=user_a)
    await dashboard_service.get_dashboard_stats(db_session, user=user_b)
    await dashboard_service.get_dashboard_stats(db_session, user=user_a, days=7)
    assert calls == 3


async def test_guest_zeroed_stats_not_cached(db_session):
    """Unauthenticated loads touch no collections, so they skip the cache."""
    payload = await dashboard_service.get_dashboard_stats(db_session, user=None)
    assert payload["workspace_count"] == 0
    assert "stale" not in payload


# ─── Single-flight dedup ─────────────────────────────────────────────


async def test_concurrent_identical_calls_share_one_fetch(db_session, monkeypatch):
    """Five concurrent dashboard loads run the compute exactly once."""
    user, _ws = await _make_user_workspace(db_session)
    calls = 0

    async def slow_compute(db, user, workspace_id=None, days=30):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.2)
        return {"workspaces": [], "workspace_count": 0, "cached": True}

    monkeypatch.setattr(
        dashboard_service, "_compute_dashboard_stats", slow_compute
    )
    results = await asyncio.gather(*[
        dashboard_service.get_dashboard_stats(db_session, user=user)
        for _ in range(5)
    ])
    assert calls == 1
    assert all(r["workspace_count"] == 0 for r in results)
    assert all(r["stale"] is False for r in results)


# ─── Graceful degradation ────────────────────────────────────────────


async def test_quota_hit_serves_stale_with_flag(db_session, monkeypatch):
    """A quota error with a cached entry serves it, flagged stale."""
    user, _ws = await _make_user_workspace(db_session)
    fresh = await dashboard_service.get_dashboard_stats(db_session, user=user)
    assert fresh["workspace_count"] == 2
    _expire_entries()

    async def quota_compute(db, user, workspace_id=None, days=30):
        raise _quota_error()

    monkeypatch.setattr(dashboard_service, "_compute_dashboard_stats", quota_compute)
    stale = await dashboard_service.get_dashboard_stats(db_session, user=user)
    assert stale["stale"] is True
    assert stale["cached_at"] == fresh["cached_at"]
    assert stale["workspace_count"] == 2


async def test_quota_hit_without_cache_reraises(db_session, monkeypatch):
    """A quota error with nothing cached re-raises for the 429 handling."""
    user, _ws = await _make_user_workspace(db_session)

    async def quota_compute(db, user, workspace_id=None, days=30):
        raise _quota_error()

    monkeypatch.setattr(dashboard_service, "_compute_dashboard_stats", quota_compute)
    with pytest.raises(Exception, match="Quota exceeded"):
        await dashboard_service.get_dashboard_stats(db_session, user=user)


async def test_quota_hit_serves_stale_counts(db_session, monkeypatch):
    """Stale fallback applies to workspace resource counts too."""
    _user, ws = await _make_user_workspace(db_session)
    fresh = await dashboard_service.get_workspace_resource_counts(db_session, ws["id"])
    assert fresh["stale"] is False
    _expire_entries()

    async def quota_compute(db, ws_id):
        raise _quota_error()

    monkeypatch.setattr(
        dashboard_service, "_compute_workspace_resource_counts", quota_compute
    )
    stale = await dashboard_service.get_workspace_resource_counts(db_session, ws["id"])
    assert stale["stale"] is True
    assert stale["cached_at"] == fresh["cached_at"]


async def test_transient_failure_retries_then_succeeds(db_session, monkeypatch):
    """Two timeouts then a good fetch still return fresh data."""
    user, _ws = await _make_user_workspace(db_session)
    attempts = 0

    async def flaky_compute(db, user, workspace_id=None, days=30):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise TimeoutError("firestore read timed out")
        return {"workspaces": [], "workspace_count": 0}

    monkeypatch.setattr(dashboard_service, "_compute_dashboard_stats", flaky_compute)
    payload = await dashboard_service.get_dashboard_stats(db_session, user=user)
    assert payload["stale"] is False
    assert attempts == 3


async def test_timeout_without_cache_is_503_not_500(db_session, monkeypatch):
    """A store that keeps timing out answers 503, never a generic 500."""
    user, _ws = await _make_user_workspace(db_session)

    async def slow_compute(db, user, workspace_id=None, days=30):
        raise TimeoutError("firestore read timed out")

    monkeypatch.setattr(dashboard_service, "_compute_dashboard_stats", slow_compute)
    with pytest.raises(HTTPException) as exc_info:
        await dashboard_service.get_dashboard_stats(db_session, user=user)
    assert exc_info.value.status_code == 503


async def test_transient_failure_serves_stale(db_session, monkeypatch):
    """Any read failure after retries degrades to stale, not a blank page."""
    user, _ws = await _make_user_workspace(db_session)
    await dashboard_service.get_dashboard_stats(db_session, user=user)
    _expire_entries()

    async def failing_compute(db, user, workspace_id=None, days=30):
        raise ConnectionError("firestore unreachable")

    monkeypatch.setattr(dashboard_service, "_compute_dashboard_stats", failing_compute)
    stale = await dashboard_service.get_dashboard_stats(db_session, user=user)
    assert stale["stale"] is True
    assert stale["workspace_count"] == 2


# ─── HTTP endpoints ──────────────────────────────────────────────────


async def test_dashboard_endpoint_marks_fresh_and_stale(
    client, auth_headers, test_workspace
):
    """REST dashboard stats carry stale=False fresh, and stay cached."""
    first = await client.get("/api/v1/dashboard/stats", headers=auth_headers)
    assert first.status_code == 200
    assert first.json()["stale"] is False
    assert first.json()["cached_at"]

    await client.post(
        f"/api/v1/workspaces/{test_workspace['id']}/agents/",
        json={"name": "Cached Agent", "model_name": "gpt-4o"},
        headers=auth_headers,
    )
    second = await client.get("/api/v1/dashboard/stats", headers=auth_headers)
    assert second.status_code == 200
    # Creating the agent invalidates the counts cache, so the next
    # load is accurate instead of a TTL-old copy.
    assert second.json()["stale"] is False
    assert second.json()["from_cache"] is False


async def test_workspace_stats_endpoint_marks_stale_flag(
    client, auth_headers, test_workspace
):
    """Workspace stats carry the stale flag through the response model."""
    resp = await client.get(
        f"/api/v1/workspaces/{test_workspace['id']}/stats", headers=auth_headers
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["stale"] is False
    assert data["cached_at"]
    assert data["agent_count"] == 0
