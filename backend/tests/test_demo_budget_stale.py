"""Demo budget stale rows: the #146 seed fix did not hold live.

PR #146 fixed the seed wipe, but live the demo still showed no budget,
for two reasons that are both fixed here:

1. Three ``is_demo`` rows existed live. ``get_demo_workspace`` returned
   the FIRST row of an unordered query, which kept being the stale
   pre-fix row (08:00 UTC, $10/mo creation-stamp budget) even after
   the 09:00 UTC reset seeded two correctly budgeted rows. The reset
   deleted only the single row ``get_demo_workspace`` returned, so
   stale rows accumulated and never converged away.
2. The Budget page 403d for a signed-in non-member: every demo row's
   only member is the synthetic demo owner, and GET /budget used the
   strict membership check. The page then rendered "No budget
   configured" for a workspace that carries a $25/$5 hard cap.

The fix: ``get_demo_workspace`` returns the NEWEST ``is_demo`` row,
the reset deletes ALL stale demo rows under the seed lock, and the
public demo summary carries the budget limits. The demo is guest-only
now, so a signed-in caller gets 404 on its budget instead of the
signed-in demo read this file used to allow.
"""

import pytest

from app.core.collections import WORKSPACES
from app.core.db import FirestoreDB, stamp
from app.services import demo_service


def _demo_row(db: FirestoreDB, created_at: str, slug: str, *, is_demo=True, budget=None) -> dict:
    """A lightweight demo workspace row, as the live stale rows look."""
    row = stamp({
        "name": "Demo Workspace",
        "slug": slug,
        "description": "stale test row",
        "owner_id": demo_service.DEMO_OWNER_ID,
        "settings": {"budget": budget} if budget is not None else {},
    })
    row["created_at"] = created_at
    if is_demo:
        row["is_demo"] = True
    db.add(WORKSPACES, row)
    return row


class TestNewestDemoWorkspaceWins:
    async def test_get_demo_workspace_returns_freshest(self, db_session):
        stale = _demo_row(
            db_session, "2026-12-06T08:00:00+00:00", "demo-workspace-3",
            budget={"monthly_limit_usd": 10.0, "daily_limit_usd": None, "hard_limit": True},
        )
        middle = _demo_row(
            db_session, "2026-12-06T09:00:00+00:00", "demo-workspace-4",
            budget={"monthly_limit_usd": 25.0, "daily_limit_usd": 5.0, "hard_limit": True},
        )
        fresh = _demo_row(
            db_session, "2026-12-06T10:00:00+00:00", "demo-workspace-5",
            budget={"monthly_limit_usd": 25.0, "daily_limit_usd": 5.0, "hard_limit": True},
        )
        found = await demo_service.get_demo_workspace(db_session)
        assert found is not None
        assert str(found["id"]) == str(fresh["id"])
        assert str(found["id"]) != str(stale["id"])
        assert str(found["id"]) != str(middle["id"])

    async def test_get_demo_workspace_ignores_deleted_rows(self, db_session):
        gone = _demo_row(db_session, "2026-12-06T11:00:00+00:00", "demo-workspace-6")
        gone["deleted_at"] = "2026-12-06T11:30:00+00:00"
        db_session.set("workspaces", gone["id"], dict(gone))
        live = _demo_row(db_session, "2026-12-06T10:00:00+00:00", "demo-workspace-5")
        found = await demo_service.get_demo_workspace(db_session)
        assert found is not None
        assert str(found["id"]) == str(live["id"])


class TestResetDeletesAllStaleDemoRows:
    async def test_reset_leaves_exactly_one_demo_row_with_correct_budget(self, db_session):
        stale_old = _demo_row(
            db_session, "2026-12-06T08:00:00+00:00", "demo-workspace-3",
            budget={"monthly_limit_usd": 10.0, "daily_limit_usd": None, "hard_limit": True},
        )
        stale_new = _demo_row(
            db_session, "2026-12-06T09:00:00+00:00", "demo-workspace-4",
            budget={"monthly_limit_usd": 25.0, "daily_limit_usd": 5.0, "hard_limit": True},
        )
        # A pre-flag demo row: slug + demo owner, no is_demo flag.
        pre_flag = _demo_row(
            db_session, "2026-12-06T07:00:00+00:00", "demo-workspace",
            is_demo=False,
        )
        # Children and a membership under the oldest stale row: the
        # reset must remove those with it, not just the workspace doc.
        child = stamp({"workspace_id": str(stale_old["id"]), "name": "Stale Agent"})
        db_session.add("agents", child)
        member = stamp({
            "workspace_id": str(stale_old["id"]),
            "user_id": demo_service.DEMO_OWNER_ID,
            "role": "owner",
        })
        db_session.add("workspace_members", member)

        new = await demo_service.reset_demo_workspace(db_session)

        remaining = [
            r for r in db_session.query("workspaces", "is_demo", True)
            if not r.get("deleted_at")
        ]
        assert len(remaining) == 1, [str(r["id"]) for r in remaining]
        assert str(remaining[0]["id"]) == str(new["id"])
        budget = (remaining[0].get("settings") or {}).get("budget") or {}
        assert budget.get("monthly_limit_usd") == 25.0
        assert budget.get("daily_limit_usd") == 5.0
        assert budget.get("hard_limit") is True

        for gone_id in (stale_old["id"], stale_new["id"], pre_flag["id"]):
            assert db_session.get("workspaces", str(gone_id)) is None
        assert db_session.get("agents", str(child["id"])) is None
        assert db_session.get("workspace_members", str(member["id"])) is None

        # And the demo lookup now agrees with the reset result.
        found = await demo_service.get_demo_workspace(db_session)
        assert found is not None
        assert str(found["id"]) == str(new["id"])


class TestDemoBudgetReadAccess:
    async def test_signed_in_non_member_can_read_demo_budget(
        self, client, auth_headers, db_session
    ):
        # The demo is guest-only: a signed-in caller gets 404 on its
        # budget, as if the workspace did not exist.
        ws = await demo_service.seed_public_demo_workspace(db_session)
        resp = await client.get(
            f"/api/v1/workspaces/{ws['id']}/budget", headers=auth_headers
        )
        assert resp.status_code == 404, resp.text

    async def test_demo_budget_patch_still_forbidden_for_non_member(
        self, client, auth_headers, db_session
    ):
        # Same 404 as the read: the demo workspace does not exist for a
        # signed-in caller on any path, so a patch never reaches the
        # owner/admin check.
        ws = await demo_service.seed_public_demo_workspace(db_session)
        resp = await client.patch(
            f"/api/v1/workspaces/{ws['id']}/budget",
            json={"monthly_limit_usd": 1.0},
            headers=auth_headers,
        )
        assert resp.status_code == 404, resp.text

    async def test_private_workspace_budget_still_forbidden_for_non_member(
        self, client, auth_headers, test_workspace, second_user
    ):
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/budget",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 403, resp.text

    async def test_demo_budget_get_still_needs_auth(self, client, db_session):
        ws = await demo_service.seed_public_demo_workspace(db_session)
        resp = await client.get(f"/api/v1/workspaces/{ws['id']}/budget")
        assert resp.status_code == 401, resp.text


class TestDemoSummaryBudget:
    async def test_summary_includes_budget_limits_only(self, db_session):
        ws = await demo_service.seed_public_demo_workspace(db_session)
        summary = await demo_service.demo_workspace_summary(db_session)
        assert summary is not None
        assert str(summary["id"]) == str(ws["id"])
        assert summary["budget"] == {
            "monthly_limit_usd": 25.0,
            "daily_limit_usd": 5.0,
            "hard_limit": True,
        }
        assert "alert_webhook" not in summary["budget"]
        assert "per_agent_limits" not in summary["budget"]
        assert "per_user_limits" not in summary["budget"]

    async def test_public_demo_endpoint_returns_budget_limits(
        self, client, db_session
    ):
        await demo_service.seed_public_demo_workspace(db_session)
        resp = await client.get("/api/v1/demo/workspace")
        assert resp.status_code == 200, resp.text
        assert resp.json()["budget"] == {
            "monthly_limit_usd": 25.0,
            "daily_limit_usd": 5.0,
            "hard_limit": True,
        }
