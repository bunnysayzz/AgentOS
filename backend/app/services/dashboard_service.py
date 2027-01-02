"""Dashboard stats service - one endpoint for all dashboard numbers.

The old dashboard fired ~12 separate list endpoints (workspaces, models,
recent calls, keys, providers + 7 workspace-scoped lists) just to display
counts. Each fetched entire collections and shipped them to the browser.

This service computes the same numbers server-side with aggregate ``count()``
queries and date-bounded scans, so a dashboard load touches Firestore a
handful of times instead of downloading every document in every collection.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Coroutine

from app.core.collections import EVENTS
from app.core.db import AnyDB
from app.services import (
    api_key_service,
    mcp_service,
    provider_service,
    workspace_service,
)


def _call_tokens(row: dict) -> int:
    return mcp_service.call_total_tokens(row)


async def _run_concurrent(*coros: Coroutine):
    """Run async service calls that block on sync Firestore I/O in parallel.

    Every call here is an async shell around sync Firestore reads, so
    awaiting them in sequence costs one round trip each, and the
    dashboard stats endpoint used to pay six of them in a row before
    answering. Worker threads let the round trips overlap. The reads
    are safe across threads: the Firestore client is thread-safe, the
    SQLite fallback serializes on its own lock, the provider cache uses
    a threading lock, and none of these paths touches an asyncio lock.
    """
    return await asyncio.gather(
        *(asyncio.to_thread(asyncio.run, coro) for coro in coros)
    )


def _provider_ready(config: dict) -> bool:
    """Active and carrying a usable key. A named provider with no key
    is not configured in any sense a user can act on."""
    if not config.get("is_active") or not config.get("encrypted_api_key"):
        return False
    try:
        return bool(provider_service.get_api_key_for_provider(config))
    except Exception:
        return False


def _available_model_count(models: list[dict], provider_configs: list[dict]) -> int:
    """Models a user can actually run, for the dashboard card (#560).

    The registry alone said 0 on the demo while guest chat worked:
    the demo provider (Cloudflare/agentrouter) has no canonical
    registry rows, so "1 provider / 0 models available" contradicted
    the working chat next to it. Count registry models belonging to
    ready providers, plus each ready provider's default model when
    the registry does not list it. A ready provider always serves at
    least the model its agents name, so the count never reads 0
    while a provider is ready. With no ready provider the catalog
    size is returned, which the card words as needing a key.
    Count only: no model names leave the server for guests.
    """
    ready = [c for c in provider_configs if _provider_ready(c)]
    if not ready:
        return len(models)
    ready_providers = {str(c.get("provider") or "") for c in ready}
    counted = {
        (str(m.get("provider") or ""), str(m.get("model_name") or ""))
        for m in models
        if str(m.get("provider") or "") in ready_providers
    }
    for config in ready:
        default = str(config.get("default_model") or "").strip()
        if default:
            counted.add((str(config.get("provider") or ""), default))
    return max(len(counted), len(ready))


async def get_dashboard_stats(
    db: AnyDB,
    user: dict | None,
    workspace_id: str | None = None,
    days: int = 30,
) -> dict:
    """Dashboard payload, served from the read cache when fresh.

    The payload is cached per caller / workspace / day window (see
    ``app.services.read_cache``): a repeat load inside the TTL costs
    zero Firestore reads, concurrent identical loads share one fetch,
    and a quota hit serves the last good payload with ``stale: True``
    instead of blanking the page. Guests with no credentials get the
    zeroed payload, which touches no collections, so it is not cached.
    The returned dict always carries ``stale`` (bool) and
    ``cached_at`` (ISO timestamp of the fetch that produced it).
    """
    if user is None:
        return _empty_stats()

    from app.services import read_cache

    user_id = str(user.get("id") or "anon")
    key = read_cache.dashboard_cache_key(user_id, workspace_id, days)
    return await read_cache.cached_read(
        key,
        lambda: _compute_dashboard_stats(db, user, workspace_id, days),
    )


async def _compute_dashboard_stats(
    db: AnyDB,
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
        # calls in the window, and the active provider count. Failed
        # provider attempts are not calls: their rows carry estimated
        # tokens for a call that never happened.
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        # Sync Firestore I/O off the event loop: this call used to block
        # the loop for the whole read, stalling every concurrent request
        # on the single worker behind it (and the read-cache timeout
        # cannot fire while the loop is blocked).
        demo_rows = await asyncio.to_thread(
            db.query_since, mcp_service.LLM_CALLS, "workspace_id", ws_id, cutoff
        )
        # Failed provider attempts are not calls: their rows carry estimated
        # tokens for a call that never happened. They are counted
        # separately (failed_call_count) instead of silently dropped, so
        # the dashboard can say how many attempts failed instead of
        # showing a clean 0 next to failed runs.
        demo_calls = [r for r in demo_rows if not r.get("is_error")]
        demo_failed_calls = len(demo_rows) - len(demo_calls)
        demo_call_count = len(demo_calls)
        demo_tokens = sum(_call_tokens(r) for r in demo_calls)
        demo_cost = float(sum(r.get("cost_usd") or 0 for r in demo_calls))
        # The three remaining reads are independent: overlap them instead
        # of paying a Firestore round trip each in sequence.
        provider_configs, models, ws_stats = await _run_concurrent(
            provider_service.list_provider_configs(db),
            mcp_service.get_available_models(db),
            _workspace_stats(db, ws_id, days),
        )
        # A provider row can be active with no key (the public demo seeds
        # one that way). Counting it said a provider was ready while chat
        # answered no key, so only active rows with a usable key count.
        demo_providers = sum(1 for c in provider_configs if _provider_ready(c))
        return {
            "workspaces": [{"id": ws_id, "name": demo.get("name"), "role": "guest"}],
            "workspace_count": 1,
            "model_count": _available_model_count(models, provider_configs),
            "call_count": demo_call_count,
            "failed_call_count": demo_failed_calls,
            "total_tokens": demo_tokens,
            "total_cost_usd": round(demo_cost, 8),
            "key_count": 0,
            "configured_providers": demo_providers,
            "first_ws": ws_id,
            "workspace": ws_stats,
            # Guests get the demo workspace identity here too, so
            # GraphQL dashboardStats.demoWorkspace and REST agree
            # instead of one side answering null for the same guest.
            "demo_workspace": {
                "id": ws_id,
                "name": demo.get("name"),
                "slug": demo.get("slug"),
                "is_demo": True,
            },
            "is_guest": True,
            "is_demo": True,
            "demo_available": True,
        }

    # ─── Global stats ────────────────────────────────────────────────────
    # Full list, not the default 50-row page: workspace_count must
    # match the switcher, and usage must cover every workspace.
    workspaces, workspace_count = await workspace_service.list_user_workspaces(
        db, user, page_size=1000
    )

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
        # Sync Firestore I/O off the event loop (see the guest path).
        calls.extend(
            await asyncio.to_thread(
                db.query_since,
                mcp_service.LLM_CALLS,
                "workspace_id",
                str(ws["id"]),
                cutoff,
            )
        )
    # Failed provider attempts are not calls (see the demo path above).
    # Counted separately, never silently dropped: the dashboard labels
    # them instead of showing a clean total next to failed runs.
    failed_call_count = sum(1 for r in calls if r.get("is_error"))
    calls = [r for r in calls if not r.get("is_error")]
    call_count = len(calls)
    total_tokens = sum(_call_tokens(r) for r in calls)
    total_cost = float(sum(r.get("cost_usd") or 0 for r in calls))

    # ─── Workspace-scoped stats (first/selected workspace) ───────────────
    # A requested id that is not the user's is a stale persisted
    # selection (a deleted workspace, or the demo workspace after
    # sign-in): counting it returns zeros for every card, and the
    # dashboard shows a confident 0 that only "corrects" itself once
    # the user re-selects a real workspace. Fall back to the first
    # real workspace instead. The demo id is never allowed through:
    # a signed-in user has no business on the demo workspace.
    if workspace_id and str(workspace_id) not in {str(w["id"]) for w in workspaces}:
        workspace_id = None
    # The default is the oldest own workspace, never the first row of a
    # list sorted by updated_at: that row changes whenever any workspace
    # is touched, so the dashboard showed a different workspace's numbers
    # from one load to the next. Same rule as the frontend's
    # pickDefaultWorkspace, so both ends heal to the same workspace.
    default_ws = workspace_service.pick_default_workspace(workspaces)
    ws_id = workspace_id or (str(default_ws["id"]) if default_ws else None)

    # The remaining reads are independent of each other: models, keys,
    # providers, and the workspace block. They used to run one after
    # another, each paying its own Firestore round trip; overlap them.
    stats_tasks = [
        mcp_service.get_available_models(db),
        api_key_service.list_user_api_keys(db, user["id"]),
        provider_service.list_provider_configs(db),
    ]
    if ws_id:
        stats_tasks.append(_workspace_stats(db, ws_id, days))
    models, keys, provider_configs, *ws_results = await _run_concurrent(*stats_tasks)
    ws_stats = ws_results[0] if ws_results else None

    model_count = _available_model_count(models, provider_configs)
    key_count = len(keys)
    configured_providers = sum(1 for c in provider_configs if _provider_ready(c))

    # The public demo workspace is not a membership, so workspace_count
    # (and the workspaces list above) only counts the user's own. The
    # demo is never reported to a signed-in user at all: no demo entry
    # in this payload, so the dashboard card never adds it to the
    # total and the onboarding logic never sees it.
    return {
        "workspaces": [
            {
                "id": w["id"],
                "name": w["name"],
                "role": w.get("role"),
                "is_personal": bool(w.get("is_personal")),
                # The frontend's pickDefaultWorkspace applies the same
                # oldest-own-workspace rule as the backend fallback, so
                # it needs the timestamp the rule sorts on.
                "created_at": w.get("created_at"),
            }
            for w in workspaces
        ],
        "workspace_count": workspace_count,
        "demo_workspace": None,
        "model_count": model_count,
        "call_count": call_count,
        "failed_call_count": failed_call_count,
        "total_tokens": total_tokens,
        "total_cost_usd": round(total_cost, 8),
        "key_count": key_count,
        "configured_providers": configured_providers,
        "first_ws": ws_id,
        "workspace": ws_stats,
    }


async def _count_live(db: AnyDB, coll: str, ws_id: str) -> int:
    """Live rows in one workspace: the same predicate the list pages use.

    The list services all filter soft-deleted rows (``deleted_at``), but
    the raw ``db.count`` aggregate does not, so a deleted prompt,
    artifact, agent, workflow or secret kept inflating the dashboard
    tally after the list page had already dropped it. Count the live
    rows here, so the aggregate and the list can never disagree.
    """
    # Server-side count minus the soft-deleted rows: the aggregate
    # reads no documents, and the deleted-row query is targeted
    # (workspace_id + deleted_at composite index), so a dashboard
    # load no longer downloads every agent/workflow/secret/artifact
    # row in the workspace just to count the live ones. When the
    # composite index is missing the db layer falls back to the
    # workspace query and this stays correct, just less cheap.
    total, deleted_rows = await asyncio.gather(
        asyncio.to_thread(db.count, coll, "workspace_id", str(ws_id)),
        asyncio.to_thread(
            db.query_filters,
            coll,
            [("workspace_id", "==", str(ws_id)), ("deleted_at", ">=", "0")],
        ),
    )
    deleted = sum(1 for r in deleted_rows if r.get("deleted_at"))
    return max(total - deleted, 0)


async def get_workspace_resource_counts(db: AnyDB, ws_id: str) -> dict:
    """Resource counts for one workspace, served from the read cache.

    Same TTL / single-flight / stale-on-quota behavior as
    :func:`get_dashboard_stats` (see ``app.services.read_cache``).
    The returned dict carries ``stale`` and ``cached_at`` alongside
    the counts. Callers add ``member_count`` to the returned dict;
    the cache hands out a copy, so that never pollutes the entry.
    """
    from app.services import read_cache

    key = read_cache.resource_counts_cache_key(str(ws_id))
    return await read_cache.cached_read(
        key,
        lambda: _compute_workspace_resource_counts(db, str(ws_id)),
    )


async def _compute_workspace_resource_counts(db: AnyDB, ws_id: str) -> dict:
    """Resource counts for one workspace, matching what the list pages show.

    Tool count uses :func:`tool_service.count_workspace_tools` (workspace
    tools + public tools), not a raw workspace_id count - the Tools page
    lists both, so a raw count disagrees with it on screen. Team count
    uses the same query the Teams page lists from, so the dashboard card
    and the Teams page can never disagree. Every other count is the
    live-row count (:func:`_count_live`), not the raw collection count:
    the list pages drop soft-deleted rows, and the dashboard used to
    keep counting them.
    """
    from app.services import (
        agent_service,
        agent_team_service,
        artifact_service,
        prompt_service,
        tool_service,
        workflow_service,
    )

    # The seven counts are independent reads: overlap them instead of
    # paying one Firestore round trip each in sequence.
    (_teams, team_total), tool_count, agent_count, workflow_count, prompt_count, secret_count, artifact_count = (
        await asyncio.gather(
            asyncio.to_thread(asyncio.run, agent_team_service.list_workspace_teams(db, str(ws_id))),
            asyncio.to_thread(asyncio.run, tool_service.count_workspace_tools(db, str(ws_id))),
            asyncio.to_thread(asyncio.run, _count_live(db, agent_service.AGENTS, str(ws_id))),
            asyncio.to_thread(asyncio.run, _count_live(db, workflow_service.WORKFLOWS, str(ws_id))),
            asyncio.to_thread(asyncio.run, prompt_service.count_workspace_prompts(db, str(ws_id))),
            asyncio.to_thread(asyncio.run, _count_live(db, "secrets", str(ws_id))),
            asyncio.to_thread(asyncio.run, _count_live(db, artifact_service.ARTIFACTS, str(ws_id))),
        )
    )

    return {
        "agent_count": agent_count,
        "workflow_count": workflow_count,
        "prompt_count": prompt_count,
        "tool_count": tool_count,
        "team_count": team_total,
        "secret_count": secret_count,
        "artifact_count": artifact_count,
    }


async def _workspace_stats(
    db: AnyDB, ws_id: str, days: int
) -> dict | None:
    """Counts for one workspace (aggregate count queries + date-bounded).

    Usage (calls, tokens, spend) comes from the LLM-call ledger and the
    run store, not only from telemetry events: chat and demo runs used
    to write llm_calls rows but no telemetry event, so the workspace
    stats showed entity counts and zero usage even after real runs.
    ``recent_runs`` is the last 5 runs with model, tokens, cost and
    timestamp, so a run is visible on the Dashboard the moment it lands.
    The per-run tokens and cost in ``recent_runs`` are read from the
    ledger too (one ``llm_calls`` sum per run), never from the run
    row's own totals, so the list agrees with the headline numbers.
    """
    from app.services import run_store

    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    # Six independent reads: the call ledger, the recent runs, the
    # resource counts, the telemetry totals, the error rows, and the run
    # count. They used to run one after another; overlap them.
    calls, (recent_runs, _), counts, telemetry_events, error_rows, run_count = await asyncio.gather(
        asyncio.to_thread(db.query_since, mcp_service.LLM_CALLS, "workspace_id", str(ws_id), since),
        # Recent runs are windowed to the same days as the call/token/
        # cost cards: the unwindowed list used to show spend the cards
        # excluded, so the page contradicted itself.
        asyncio.to_thread(asyncio.run, run_store.list_runs(db, workspace_id=str(ws_id), since_iso=since, page=1, page_size=5)),
        asyncio.to_thread(asyncio.run, get_workspace_resource_counts(db, ws_id)),
        asyncio.to_thread(db.count_since, EVENTS, "workspace_id", str(ws_id), since),
        asyncio.to_thread(db.query_since, EVENTS, "workspace_id", str(ws_id), since),
        asyncio.to_thread(db.count, run_store.RUNS, "workspace_id", str(ws_id)),
    )
    # Failed provider attempts are not calls (see get_dashboard_stats).
    # Counted separately, never silently dropped: the usage cards label
    # them and a failed recent run shows its failed attempts next to
    # its 0 tokens instead of looking like a run that never happened.
    failed_call_count = sum(1 for r in calls if r.get("is_error"))
    calls = [r for r in calls if not r.get("is_error")]

    # Per-run usage from the ledger, one sum per recent run: the run
    # row's cached totals are the same projection, but the Dashboard
    # reads the source, not the copy.
    async def _run_total_usage(run_row):
        # Parent row includes child spend, same meaning as
        # total_usage on the run trace.
        own = await asyncio.to_thread(
            run_store.ledger_usage, db, str(run_row["id"])
        )
        total_tokens = own["total_tokens"]
        cost = own["cost_usd"]
        failed = own["failed_call_count"]
        for child_id in run_row.get("child_run_ids") or []:
            child = await asyncio.to_thread(
                run_store.ledger_usage, db, str(child_id)
            )
            total_tokens += child["total_tokens"]
            cost += child["cost_usd"]
            failed += child["failed_call_count"]
        return {
            "total_tokens": total_tokens,
            "cost_usd": round(cost, 8),
            "failed_call_count": failed,
        }

    recent_usage = await asyncio.gather(*[
        _run_total_usage(r) for r in recent_runs
    ])

    return {
        **counts,
        "telemetry_events": telemetry_events,
        "telemetry_errors": sum(
            1 for r in error_rows
            if r.get("severity") in ("error", "critical")
        ),
        "call_count": len(calls),
        "failed_call_count": failed_call_count,
        "total_tokens": sum(_call_tokens(r) for r in calls),
        "total_cost_usd": round(float(sum(r.get("cost_usd") or 0 for r in calls)), 8),
        "run_count": run_count,
        "recent_runs": [
            {
                "run_id": str(r["id"]),
                "agent_id": str(r.get("agent_id") or ""),
                "agent_name": r.get("agent_name"),
                "status": r.get("status"),
                "model": (r.get("_model") or ""),
                "total_tokens": usage["total_tokens"],
                "cost_usd": usage["cost_usd"],
                "failed_calls": usage["failed_call_count"],
                "created_at": r.get("created_at"),
            }
            for r, usage in zip(recent_runs, recent_usage)
        ],
    }


def _empty_stats() -> dict:
    """Zeroed payload for guests / unauthenticated dashboard loads."""
    return {
        "workspaces": [],
        "workspace_count": 0,
        "model_count": 0,
        "call_count": 0,
        "failed_call_count": 0,
        "total_tokens": 0,
        "total_cost_usd": 0.0,
        "key_count": 0,
        "configured_providers": 0,
        "first_ws": None,
        "workspace": None,
    }
