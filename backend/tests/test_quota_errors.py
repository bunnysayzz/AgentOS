"""Quota exhaustion (issue 35): a Firestore 429 must never become a generic 500.

Live incident Dec 9 01:33 IST: ``dashboardStats`` hit
``google.api_core.exceptions.ResourceExhausted: 429 Quota exceeded``
from a Firestore ``run_query`` and surfaced as a generic 500 "Internal
server error", which the dashboard then dumped raw on the page. The
project runs on the free Spark plan (daily quota resets 13:30 IST,
Blaze declined), so a quota hit is an expected, temporary failure and
has to say so: REST answers 429 with the reset time, GraphQL carries
the same message with ``extensions.code`` ``QUOTA_EXHAUSTED``.
"""

import pytest
from google.api_core.exceptions import ResourceExhausted

from app.core.quota import (
    QUOTA_EXHAUSTED_CODE,
    is_quota_error,
    quota_exhausted_message,
)


def _quota_exc() -> ResourceExhausted:
    return ResourceExhausted("Quota exceeded for quota metric 'Read requests'")


# ─── Detection ────────────────────────────────────────────────────────


def test_is_quota_error_real_class():
    assert is_quota_error(_quota_exc()) is True


def test_is_quota_error_rejects_other_errors():
    assert is_quota_error(ValueError("boom")) is False
    assert is_quota_error(RuntimeError("429 something")) is False


def test_is_quota_error_duck_typed_fake():
    class FakeQuota(Exception):
        code = 429

        def __str__(self):  # noqa: D105 - test fake
            return "Quota exceeded for quota metric"

    assert is_quota_error(FakeQuota()) is True

    class FakeRateLimit(Exception):
        code = 429

        def __str__(self):  # noqa: D105 - test fake
            return "too many requests from this IP"

    assert is_quota_error(FakeRateLimit()) is False


# ─── REST: dashboard stats + a list endpoint ──────────────────────────


async def test_dashboard_stats_quota_returns_429_with_reset_time(
    client, auth_headers, test_workspace, monkeypatch
):
    """GET /api/v1/dashboard/stats on quota exhaustion: 429, not 500."""
    from app.services import dashboard_service

    async def _raise(*args, **kwargs):
        raise _quota_exc()

    monkeypatch.setattr(dashboard_service, "get_dashboard_stats", _raise)
    resp = await client.get("/api/v1/dashboard/stats", headers=auth_headers)
    assert resp.status_code == 429, resp.text
    assert "13:30 IST" in resp.json()["detail"]


async def test_list_endpoint_quota_returns_429(
    client, auth_headers, test_workspace, monkeypatch
):
    """A list endpoint hitting quota answers 429 too (same global handler)."""
    from app.services import agent_service

    async def _raise(*args, **kwargs):
        raise _quota_exc()

    monkeypatch.setattr(agent_service, "list_workspace_agents", _raise)
    resp = await client.get(
        f"/api/v1/workspaces/{test_workspace['id']}/agents/", headers=auth_headers
    )
    assert resp.status_code == 429, resp.text
    assert "13:30 IST" in resp.json()["detail"]


# ─── GraphQL: typed error, no generic 500 ─────────────────────────────


DASHBOARD_STATS_QUERY = """
query DashboardStats($workspaceId: ID, $days: Int) {
  dashboardStats(workspaceId: $workspaceId, days: $days) {
    workspaceCount
    callCount
  }
}
"""


async def test_graphql_dashboard_stats_quota_is_typed_error(
    client, auth_headers, test_workspace, monkeypatch
):
    """dashboardStats on quota exhaustion: errors[0] carries the reset time
    and extensions.code QUOTA_EXHAUSTED, never a bare Internal server error."""
    from app.services import dashboard_service

    async def _raise(*args, **kwargs):
        raise _quota_exc()

    monkeypatch.setattr(dashboard_service, "get_dashboard_stats", _raise)
    resp = await client.post(
        "/graphql",
        json={
            "query": DASHBOARD_STATS_QUERY,
            "variables": {"workspaceId": test_workspace["id"], "days": 30},
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" in body, body
    first = body["errors"][0]
    assert first["message"] == quota_exhausted_message()
    assert first.get("extensions", {}).get("code") == QUOTA_EXHAUSTED_CODE
    assert "Internal server error" not in str(body)


async def test_graphql_non_quota_errors_not_rewritten_as_quota(
    client, auth_headers, test_workspace, monkeypatch
):
    """The extension only rewrites quota failures: anything else keeps its
    own message (this Strawberry setup does not mask resolver errors)
    and never gains the quota code, so no new internals leak and no
    real failure is mislabelled as quota."""
    from app.services import dashboard_service

    async def _raise(*args, **kwargs):
        raise RuntimeError("something internal")

    monkeypatch.setattr(dashboard_service, "get_dashboard_stats", _raise)
    resp = await client.post(
        "/graphql",
        json={
            "query": DASHBOARD_STATS_QUERY,
            "variables": {"workspaceId": test_workspace["id"], "days": 30},
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" in body, body
    assert body["errors"][0]["message"] == "something internal"
    assert (
        body["errors"][0].get("extensions", {}).get("code") != QUOTA_EXHAUSTED_CODE
    )


async def test_graphql_quota_in_auth_context_returns_429(
    client, auth_headers, test_workspace, monkeypatch
):
    """Quota hit while building the GraphQL context (auth/user lookup runs
    before any resolver): the request itself answers HTTP 429 with the
    reset time, not a 500. This is the live path: the owner's screenshot
    showed "GraphQL Error (Code: 500)", which is what graphql-request
    throws when the /graphql POST itself 500s."""
    from app.core.db import FirestoreDB

    def _raise(*args, **kwargs):
        raise _quota_exc()

    monkeypatch.setattr(FirestoreDB, "get", _raise)
    monkeypatch.setattr(FirestoreDB, "query", _raise)
    resp = await client.post(
        "/graphql",
        json={
            "query": DASHBOARD_STATS_QUERY,
            "variables": {"workspaceId": test_workspace["id"], "days": 30},
        },
        headers=auth_headers,
    )
    assert resp.status_code == 429, resp.text
    assert "13:30 IST" in resp.json()["detail"]


def test_quota_message_names_today_before_reset():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    now = datetime(2027, 1, 1, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert quota_exhausted_message(now) == (
        "Daily quota exhausted. Your data is safe and will be back "
        "today, 01 Jan 2027 at 13:30 IST."
    )


def test_quota_message_names_tomorrow_after_reset_passed():
    # Jan 1 run failed at 19:00 IST; "back at 13:30 IST" read as a
    # time already past that day (#553).
    from datetime import datetime
    from zoneinfo import ZoneInfo

    now = datetime(2027, 1, 1, 19, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert quota_exhausted_message(now) == (
        "Daily quota exhausted. Your data is safe and will be back "
        "tomorrow, 02 Jan 2027 at 13:30 IST."
    )
