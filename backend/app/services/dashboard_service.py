"""Dashboard stats service - one endpoint for all dashboard numbers.

The old dashboard fired ~12 separate list endpoints (workspaces, models,
recent calls, keys, providers + 7 workspace-scoped lists) just to display
counts. Each fetched entire collections and shipped them to the browser.

This service computes the same numbers server-side with aggregate ``count()``
queries and date-bounded scans, so a dashboard load touches Firestore a
handful of times instead of downloading every document in every collection.
"""

from datetime import datetime, timedelta, timezone

from app.core.db import FirestoreDB
from app.services import (
    api_key_service,
    mcp_service,
    provider_service,
    workspace_service,
)
from app.services.telemetry_service import EVENTS


async def get_dashboard_stats(
    db: FirestoreDB,
    user: dict | None,
    workspace_id: str | None = None,
    days: int = 30,
) -> dict:
    """Compute the full dashboard payload in one call.

    Guests (``user is None``) get zeroed stats - the page renders its
    guest/onboarding state without touching any collections. The synthetic
    guest role (``is_guest``) gets the public demo workspace's stats, so a
    guest dashboard shows real demo numbers instead of a landing hero.
    Usage counters (calls, tokens, spend) come from the demo workspace's
    own LLM-call ledger only, and the provider count is the real number
    of active instance providers: nothing about other users ever leaks
    to a guest, the public front door just stops saying 0 on a working app.
    """
    if user is None:
        return _empty_stats()

    if user.get("is_guest"):
        from app.services import demo_service

        demo = await demo_service.get_demo_workspace(db)
        if demo is None:
            return {**_empty_stats(), "is_guest": True, "demo_available": False}
        ws_id = str(demo["id"])
        # Real demo-surface aggregates only: the demo workspace's own
        # calls in the window, and the active provider count.
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        demo_calls = db.query_since(mcp_service.LLM_CALLS, "workspace_id", ws_id, cutoff)
        demo_call_count = len(demo_calls)
        demo_tokens = sum(r.get("total_tokens") or 0 for r in demo_calls)
        demo_cost = float(sum(r.get("cost_usd") or 0 for r in demo_calls))
        provider_configs = await provider_service.list_provider_configs(db)
        demo_providers = sum(1 for c in provider_configs if c.get("is_active"))
        return {
            "workspaces": [{"id": ws_id, "name": demo.get("name"), "role": "guest"}],
            "workspace_count": 1,
            "model_count": len(await mcp_service.get_available_models(db)),
            "call_count": demo_call_count,
            "total_tokens": demo_tokens,
            "total_cost_usd": round(demo_cost, 6),
            "key_count": 0,
            "configured_providers": demo_providers,
            "first_ws": ws_id,
            "workspace": await _workspace_stats(db, ws_id, days),
            "is_guest": True,
            "is_demo": True,
            "demo_available": True,
        }

    # ─── Global stats ────────────────────────────────────────────────────
    workspaces, _total = await workspace_service.list_user_workspaces(db, user)
    workspace_count = len(workspaces)

    model_count = len(await mcp_service.get_available_models(db))

    # LLM call usage over the window (date-bounded scan - never the full
    # collection). Scoped to the user's own workspaces: the old code read
    # the whole instance ledger here, so a signed-in user saw every other
    # tenant's spend in their headline cards while the workspace block
    # below showed only theirs. The headline now equals the sum of the
    # user's workspaces, which is what the Budget page and telemetry
    # report for the same window.
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    calls: list[dict] = []
    for ws in workspaces:
        calls.extend(db.query_since(mcp_service.LLM_CALLS, "workspace_id", str(ws["id"]), cutoff))
    call_count = len(calls)
    total_tokens = sum(r.get("total_tokens") or 0 for r in calls)
    total_cost = float(sum(r.get("cost_usd") or 0 for r in calls))

    key_count = len(await api_key_service.list_user_api_keys(db, user["id"]))

    provider_configs = await provider_service.list_provider_configs(db)
    configured_providers = sum(1 for c in provider_configs if c.get("is_active"))

    # ─── Workspace-scoped stats (first/selected workspace) ───────────────
    # A requested id that is neither the user's nor the public demo
    # workspace is a stale persisted selection (a deleted workspace, or
    # the demo workspace after its hourly reset rotated its id): counting
    # it returns zeros for every card, and the dashboard shows a
    # confident 0 that only "corrects" itself once the user re-selects
    # a real workspace. Fall back to the first real workspace instead.
    # The demo id is allowed through: a signed-in user viewing the demo
    # workspace passes it here, and it is never in the membership list.
    if workspace_id and str(workspace_id) not in {str(w["id"]) for w in workspaces}:
        from app.services import demo_service

        demo = await demo_service.get_demo_workspace(db)
        if demo is None or str(demo["id"]) != str(workspace_id):
            workspace_id = None
    # The default is the oldest own workspace, never the first row of a
    # list sorted by updated_at: that row changes whenever any workspace
    # is touched, so the dashboard showed a different workspace's numbers
    # from one load to the next. Same rule as the frontend's
    # pickDefaultWorkspace, so both ends heal to the same workspace.
    default_ws = workspace_service.pick_default_workspace(workspaces)
    ws_id = workspace_id or (str(default_ws["id"]) if default_ws else None)
    ws_stats = await _workspace_stats(db, ws_id, days) if ws_id else None

    # The public demo workspace is not a membership, so workspace_count
    # (and the workspaces list above) only counts the user's own. The
    # switcher lists the demo workspace too, so the dashboard card said
    # "1 Workspaces" while the switcher showed 2. Report the demo
    # workspace separately: the card adds it to the total, while the
    # onboarding logic keeps using the membership count (a user who only
    # has the demo workspace has still not created one of their own).
    from app.services import demo_service

    demo_ws = await demo_service.get_demo_workspace(db)
    demo_workspace = (
        {"id": str(demo_ws["id"]), "name": demo_ws.get("name")}
        if demo_ws is not None
        else None
    )

    return {
        "workspaces": [
            {
                "id": w["id"],
                "name": w["name"],
                "role": w.get("role"),
                # The frontend's pickDefaultWorkspace applies the same
                # oldest-own-workspace rule as the backend fallback, so
                # it needs the timestamp the rule sorts on.
                "created_at": w.get("created_at"),
            }
            for w in workspaces
        ],
        "workspace_count": workspace_count,
        "demo_workspace": demo_workspace,
        "model_count": model_count,
        "call_count": call_count,
        "total_tokens": total_tokens,
        "total_cost_usd": round(total_cost, 6),
        "key_count": key_count,
        "configured_providers": configured_providers,
        "first_ws": ws_id,
        "workspace": ws_stats,
    }


async def get_workspace_resource_counts(db: FirestoreDB, ws_id: str) -> dict:
    """Resource counts for one workspace, matching what the list pages show.

    Tool count uses :func:`tool_service.count_workspace_tools` (workspace
    tools + public tools), not a raw workspace_id count - the Tools page
    lists both, so a raw count disagrees with it on screen. Team count
    uses the same query the Teams page lists from, so the dashboard card
    and the Teams page can never disagree.
    """
    from app.services import (
        agent_service,
        agent_team_service,
        artifact_service,
        prompt_service,
        tool_service,
        workflow_service,
    )

    _teams, team_total = await agent_team_service.list_workspace_teams(
        db, str(ws_id)
    )

    return {
        "agent_count": db.count(agent_service.AGENTS, "workspace_id", str(ws_id)),
        "workflow_count": db.count(workflow_service.WORKFLOWS, "workspace_id", str(ws_id)),
        "prompt_count": db.count(prompt_service.PROMPTS, "workspace_id", str(ws_id)),
        "tool_count": await tool_service.count_workspace_tools(db, str(ws_id)),
        "team_count": team_total,
        "secret_count": db.count("secrets", "workspace_id", str(ws_id)),
        "artifact_count": db.count(artifact_service.ARTIFACTS, "workspace_id", str(ws_id)),
    }


async def _workspace_stats(
    db: FirestoreDB, ws_id: str, days: int
) -> dict | None:
    """Counts for one workspace (aggregate count queries + date-bounded).

    Usage (calls, tokens, spend) comes from the LLM-call ledger and the
    run store, not only from telemetry events: chat and demo runs used
    to write llm_calls rows but no telemetry event, so the workspace
    stats showed entity counts and zero usage even after real runs.
    ``recent_runs`` is the last 5 runs with model, tokens, cost and
    timestamp, so a run is visible on the Dashboard the moment it lands.
    """
    from app.services import run_store

    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    calls = db.query_since(mcp_service.LLM_CALLS, "workspace_id", str(ws_id), since)
    recent_runs, _ = await run_store.list_runs(
        db, workspace_id=str(ws_id), page=1, page_size=5
    )

    return {
        **await get_workspace_resource_counts(db, ws_id),
        "telemetry_events": db.count_since(EVENTS, "workspace_id", str(ws_id), since),
        "telemetry_errors": sum(
            1 for r in db.query_since(EVENTS, "workspace_id", str(ws_id), since)
            if r.get("severity") in ("error", "critical")
        ),
        "call_count": len(calls),
        "total_tokens": sum(r.get("total_tokens") or 0 for r in calls),
        "total_cost_usd": round(float(sum(r.get("cost_usd") or 0 for r in calls)), 6),
        "run_count": db.count(run_store.RUNS, "workspace_id", str(ws_id)),
        "recent_runs": [
            {
                "run_id": str(r["id"]),
                "agent_id": str(r.get("agent_id") or ""),
                "agent_name": r.get("agent_name"),
                "status": r.get("status"),
                "model": (r.get("_model") or ""),
                "total_tokens": r.get("total_tokens") or 0,
                "cost_usd": r.get("cost_usd") or 0.0,
                "created_at": r.get("created_at"),
            }
            for r in recent_runs
        ],
    }


def _empty_stats() -> dict:
    """Zeroed payload for guests / unauthenticated dashboard loads."""
    return {
        "workspaces": [],
        "workspace_count": 0,
        "model_count": 0,
        "call_count": 0,
        "total_tokens": 0,
        "total_cost_usd": 0.0,
        "key_count": 0,
        "configured_providers": 0,
        "first_ws": None,
        "workspace": None,
    }
