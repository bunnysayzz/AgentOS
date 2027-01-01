"""Budget & cost alert service - workspace-level spending limits and alerts (Firestore)."""

import asyncio
from datetime import datetime, timedelta, timezone

from app.core.collections import AGENTS, LLM_CALLS, RUNS, USERS, WORKSPACES
from app.core.db import AnyDB, normalize_iso, now_iso

# Key on the workspace budget settings that records which alert state was
# last delivered, so webhook notifications fire once per threshold crossing
# instead of on every check.
LAST_NOTIFIED_KEY = "_last_notified_state"


# ─── Budget Config ────────────────────────────────────

# Default monthly cap for a newly created workspace. New workspaces start
# capped and hard-limited so a registered user can never spend without
# limit on the instance-wide provider key; the workspace owner can raise
# it (or set it back to unlimited) from the Budget page.
DEFAULT_MONTHLY_LIMIT_USD = 10.0

DEFAULT_BUDGET = {
    "monthly_limit_usd": DEFAULT_MONTHLY_LIMIT_USD,
    "daily_limit_usd": None,
    "alert_threshold_pct": 80,       # alert when this % of budget is reached
    "hard_limit": True,              # if True, block calls when over budget
    # No alert_emails key: email alerts were collected but never sent
    # (the app has no SMTP transport), so the field was dropped instead
    # of kept as a dead input. Webhook alerts are the supported path.
    "alert_webhook": None,           # optional webhook URL for alerts
    # Per-agent and per-user monthly caps (USD). An entry only binds
    # its own agent or user; everyone else keeps running.
    "per_agent_limits": {},
    "per_user_limits": {},
}

# What workspaces created before the cap existed keep: no limit, no hard
# block. A workspace only counts as capped when it has a stored budget
# (stamped at creation, or saved from the Budget page), so existing
# workspaces keep working exactly as before.
LEGACY_DEFAULT_BUDGET = {
    "monthly_limit_usd": None,       # None = unlimited
    "daily_limit_usd": None,
    "alert_threshold_pct": 80,
    "hard_limit": False,
    "alert_webhook": None,
    "per_agent_limits": {},
    "per_user_limits": {},
}


def get_budget_settings(db: AnyDB, workspace_id: str) -> dict:
    """Get budget settings for a workspace.

    Unknown workspace id: the capped default (fail closed). Existing
    workspace with no stored budget: the legacy unlimited default, so
    workspaces created before the cap keep working. Workspace with a
    stored budget: the stored values over the capped default.
    """
    ws = db.get(WORKSPACES, workspace_id)
    if not ws:
        return DEFAULT_BUDGET.copy()
    settings = ws.get("settings") or {}
    budget = settings.get("budget")
    if budget is None:
        return LEGACY_DEFAULT_BUDGET.copy()
    merged = DEFAULT_BUDGET.copy()
    merged.update(budget)
    return merged


def update_budget_settings(db: AnyDB, workspace_id: str, budget_in: dict) -> dict:
    """Update budget settings for a workspace.

    ``alert_emails`` is dropped on the floor when it shows up: email
    alerts are not implemented (no SMTP transport) and the Budget page
    no longer collects addresses, so a stale stored list must not survive
    a save and look like it does something.
    """
    ws = db.get(WORKSPACES, workspace_id)
    if not ws:
        from app.services.workspace_service import WorkspaceNotFoundError
        raise WorkspaceNotFoundError()
    settings = ws.get("settings") or {}
    current_budget = settings.get("budget") or {}
    updated_budget = {**DEFAULT_BUDGET, **current_budget, **budget_in}
    updated_budget.pop("alert_emails", None)
    settings["budget"] = updated_budget
    ws["settings"] = settings
    db.set(WORKSPACES, workspace_id, ws)
    return updated_budget


# ─── Display names ────────────────────────────────────

def _agent_display_name(db: AnyDB, agent_id: str | None) -> str:
    """Human name for a breakdown/cap row, never a bare UUID.

    The ledger only stores ids, so the Budget page used to render raw
    UUIDs. Deleted agents keep their rows but read as deleted; rows
    recorded before agent ids were stamped land under "unknown".
    """
    if not agent_id or agent_id == "unknown":
        return "Unrecorded agent"
    row = db.get(AGENTS, str(agent_id))
    if row is None:
        return "Unrecorded agent"
    if row.get("deleted_at"):
        return "Deleted agent"
    return row.get("name") or "Unnamed agent"


def _user_display_name(db: AnyDB, user_id: str | None) -> str:
    """Human name for a breakdown/cap row, never a bare UUID."""
    if not user_id or user_id == "unknown":
        return "Unrecorded user"
    row = db.get(USERS, str(user_id))
    if row is None:
        return "Unrecorded user"
    if row.get("deleted_at"):
        return "Deleted user"
    return (
        row.get("full_name")
        or row.get("username")
        or row.get("email")
        or "Unrecorded user"
    )


# ─── Cost Tracking ────────────────────────────────────

def get_period_costs(db: AnyDB, workspace_id: str, period: str = "monthly") -> dict:
    """Get cost breakdown for a workspace."""
    start_of_period, period_label = _period_start(period)
    rows = _rows_in_period(db, workspace_id, period)
    return _summarize_rows(rows, period, period_label, start_of_period)


def _summarize_rows(rows: list[dict], period: str, period_label: str, start_of_period: datetime) -> dict:
    """Totals + by-model split for already-scanned ledger rows.

    The rows arrive pre-filtered (in period, not failed, dated), so a
    caller that already holds them - check_budget - summarises from
    the same scan instead of reading the ledger again.
    """
    # Both sides go through normalize_iso: live rows carry a Z suffix
    # while stamp() used to write +00:00, and a raw string compare of
    # the two formats misorders rows inside the same second.
    start_iso = normalize_iso(start_of_period.isoformat())
    total_cost = 0.0
    total_calls = 0
    total_tokens = 0
    by_model = {}

    for call in rows:
        # Failed calls never reached a provider: 0 tokens, $0. The row
        # stays in the ledger for observability, but it is not spend,
        # so the summary must not list it as a call (a failed chat
        # once showed up here as google/gpt-4o-mini, 1 call, 0 tokens,
        # $0.000000).
        if call.get("is_error"):
            continue
        cost = call.get("cost_usd") or 0
        total_cost += cost
        total_calls += 1
        total_tokens += (call.get("prompt_tokens") or 0) + (call.get("completion_tokens") or 0)

        model = call.get("model_name", "unknown")
        provider = call.get("provider", "unknown")
        key = f"{provider}/{model}"
        if key not in by_model:
            by_model[key] = {"calls": 0, "tokens": 0, "cost_usd": 0.0}
        by_model[key]["calls"] += 1
        by_model[key]["tokens"] += (call.get("prompt_tokens") or 0) + (call.get("completion_tokens") or 0)
        by_model[key]["cost_usd"] += cost

    return {
        "period": period,
        "period_label": period_label,
        "start_date": start_iso,
        "total_cost_usd": round(total_cost, 8),
        "total_calls": total_calls,
        "total_tokens": total_tokens,
        "by_model": {k: {**v, "cost_usd": round(v["cost_usd"], 8)} for k, v in by_model.items()},
    }


def _period_start(period: str) -> tuple[datetime, str]:
    """Start of a cost period and its label."""
    now = datetime.now(timezone.utc)
    if period == "monthly":
        return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0), now.strftime("%Y-%m")
    if period == "daily":
        return now.replace(hour=0, minute=0, second=0, microsecond=0), now.strftime("%Y-%m-%d")
    return now - timedelta(days=30), "30d"


def _rows_in_period(db: AnyDB, workspace_id: str, period: str = "monthly") -> list[dict]:
    """Ledger rows for a workspace inside the period. One ledger: llm_calls.

    Failed calls are not spend (0 tokens, $0, never reached a provider),
    so they are left out here; the rows themselves stay in the ledger.
    Rows with no created_at are left out too, same as
    :func:`get_period_costs` does: a dateless row used to count in
    every period forever, so the breakdown and the period totals
    disagreed about the same ledger.
    """
    start_of_period, _ = _period_start(period)
    start_iso = normalize_iso(start_of_period.isoformat())
    # Date-bounded targeted query (workspace_id + created_at composite
    # index): the old shape read the workspace's whole ledger history
    # on every budget check and filtered the period in Python, so
    # quota burn grew with account age. The normalize filter stays as
    # the correctness check for legacy timestamp spellings.
    return [
        call
        for call in db.query_since(LLM_CALLS, "workspace_id", workspace_id, start_iso)
        if normalize_iso(call.get("created_at")) >= start_iso
        and call.get("created_at")
        and not call.get("is_error")
    ]


def get_cost_breakdown(db: AnyDB, workspace_id: str, period: str = "monthly") -> dict:
    """Cost attribution from the one llm_calls ledger.

    By agent and by user, plus by tool, by outcome and by trigger.
    Tool attribution: the gateway stamps the tool names a model call
    invoked on its ledger row; that call's cost is split evenly
    across the distinct tools it called, so the tool rows sum to the
    spend on tool-calling turns and never double count. Calls with
    no tool land under "no tool". Outcome and trigger join the
    ledger row's trace_id to its run row; rows with no run land
    under "unknown" instead of being dropped. Cost per completed
    run divides total spend by distinct completed runs in period.
    """
    start_of_period, period_label = _period_start(period)
    by_agent: dict[str, dict] = {}
    by_user: dict[str, dict] = {}
    by_tool: dict[str, dict] = {}
    by_outcome: dict[str, dict] = {}
    by_trigger: dict[str, dict] = {}
    total_cost = 0.0
    total_calls = 0
    completed_runs: set[str] = set()
    run_cache: dict[str, dict | None] = {}

    def _run_for(call: dict) -> dict | None:
        trace_id = call.get("trace_id")
        if not trace_id:
            return None
        key = str(trace_id)
        if key not in run_cache:
            run_cache[key] = db.get(RUNS, key)
        return run_cache[key]

    def _add(bucket: dict, key: str, calls: float, tokens: float, cost: float) -> None:
        entry = bucket.setdefault(key, {"calls": 0.0, "tokens": 0.0, "cost_usd": 0.0})
        entry["calls"] += calls
        entry["tokens"] += tokens
        entry["cost_usd"] += cost

    for call in _rows_in_period(db, workspace_id, period):
        cost = call.get("cost_usd") or 0
        tokens = (call.get("prompt_tokens") or 0) + (call.get("completion_tokens") or 0)
        total_cost += cost
        total_calls += 1
        _add(by_agent, call.get("agent_id") or "unknown", 1, tokens, cost)
        _add(by_user, call.get("user_id") or "unknown", 1, tokens, cost)
        tool_names = sorted({str(t) for t in (call.get("tool_names") or []) if t})
        if tool_names:
            share = 1.0 / len(tool_names)
            for name in tool_names:
                _add(by_tool, name, share, tokens * share, cost * share)
        else:
            _add(by_tool, "no tool", 1, tokens, cost)
        run = _run_for(call)
        outcome = (run or {}).get("status") or "unknown"
        trigger = (run or {}).get("trigger_source") or "unknown"
        _add(by_outcome, outcome, 1, tokens, cost)
        _add(by_trigger, trigger, 1, tokens, cost)
        if run is not None and outcome == "completed":
            completed_runs.add(str(run.get("id")))

    def _sorted(bucket: dict, id_key: str, name_for) -> list[dict]:
        rows = [
            {
                id_key: key,
                "name": name_for(db, key),
                "calls": round(v["calls"], 2),
                "tokens": round(v["tokens"]),
                "cost_usd": round(v["cost_usd"], 8),
            }
            for key, v in bucket.items()
        ]
        rows.sort(key=lambda r: r["cost_usd"], reverse=True)
        return rows

    def _labelled(bucket: dict, id_key: str) -> list[dict]:
        rows = _sorted(bucket, id_key, lambda _db, key: key)
        for row in rows:
            row["label"] = row[id_key]
        return rows

    # Cost per accepted outcome: total spend in period, failed runs
    # included, divided by runs a human marked accepted. Completed
    # alone is not accepted, a confidently wrong agent must not look
    # cheap. Zero accepted reads as null, never a fake zero cost.
    start_iso = normalize_iso(start_of_period.isoformat())
    accepted_runs = 0
    rejected_runs = 0
    unmarked_completed = 0
    accepted_by_agent: dict[str, int] = {}
    # Date-bounded (#424): the old shape read every run the workspace
    # ever had and filtered the period in Python, so the breakdown
    # got slower with account age. query_since pushes workspace_id +
    # created_at >= period start down; the completed_at check below
    # stays as the correctness filter.
    for run in db.query_since(RUNS, "workspace_id", str(workspace_id), start_iso):
        if run.get("status") != "completed":
            continue
        when = normalize_iso(str(run.get("completed_at") or run.get("created_at") or ""))
        if when and when < start_iso:
            continue
        if run.get("outcome") == "accepted":
            accepted_runs += 1
            key = str(run.get("agent_id") or "unknown")
            accepted_by_agent[key] = accepted_by_agent.get(key, 0) + 1
        elif run.get("outcome") == "rejected":
            rejected_runs += 1
        else:
            unmarked_completed += 1
    by_agent_rows = _sorted(by_agent, "agent_id", _agent_display_name)
    for row in by_agent_rows:
        accepted = accepted_by_agent.get(str(row["agent_id"]), 0)
        row["accepted_runs"] = accepted
        row["cost_per_accepted_outcome_usd"] = (
            round(row["cost_usd"] / accepted, 8) if accepted else None
        )

    return {
        "accepted_runs": accepted_runs,
        "rejected_runs": rejected_runs,
        "unmarked_completed_runs": unmarked_completed,
        "cost_per_accepted_outcome_usd": (
            round(total_cost / accepted_runs, 8) if accepted_runs else None
        ),
        "period": period,
        "period_label": period_label,
        "start_date": normalize_iso(start_of_period.isoformat()),
        "workspace_id": str(workspace_id),
        "total_cost_usd": round(total_cost, 8),
        "total_calls": total_calls,
        "completed_runs": len(completed_runs),
        "cost_per_completed_run_usd": (
            round(total_cost / len(completed_runs), 8) if completed_runs else None
        ),
        "by_agent": by_agent_rows,
        "by_user": _sorted(by_user, "user_id", _user_display_name),
        "by_tool": _labelled(by_tool, "tool"),
        "by_outcome": _labelled(by_outcome, "outcome"),
        "by_trigger": _labelled(by_trigger, "trigger"),
    }


def get_agent_spend(db: AnyDB, workspace_id: str, agent_id: str, period: str = "monthly", rows: list[dict] | None = None) -> float:
    """What one agent spent in the period, from the llm_calls ledger.

    Pass the period rows when the caller already scanned the ledger
    (check_budget does): a fresh scan per cap is what made one budget
    check re-read the whole ledger 2 + 2N times.
    """
    if rows is None:
        rows = _rows_in_period(db, workspace_id, period)
    return round(sum(
        (call.get("cost_usd") or 0)
        for call in rows
        if str(call.get("agent_id") or "") == str(agent_id)
    ), 8)


def get_user_spend(db: AnyDB, workspace_id: str, user_id: str, period: str = "monthly", rows: list[dict] | None = None) -> float:
    """What one user spent in the period, from the llm_calls ledger.

    Same reuse deal as :func:`get_agent_spend`: pass the rows the
    caller already has instead of scanning again.
    """
    if rows is None:
        rows = _rows_in_period(db, workspace_id, period)
    return round(sum(
        (call.get("cost_usd") or 0)
        for call in rows
        if str(call.get("user_id") or "") == str(user_id)
    ), 8)


def check_budget(db: AnyDB, workspace_id: str) -> dict:
    """Check if workspace is over/at budget. Returns status + details.

    One ledger scan total (#424): the monthly rows are scanned once
    and reused for the monthly totals, the daily totals (today is
    inside this month, so daily is a filter of the same rows), and
    every per-agent and per-user cap. The old shape re-scanned the
    ledger for the daily period on top of the monthly scan.
    """
    budget = get_budget_settings(db, workspace_id)
    monthly_start, monthly_label = _period_start("monthly")
    monthly_rows = _rows_in_period(db, workspace_id, "monthly")
    monthly = _summarize_rows(monthly_rows, "monthly", monthly_label, monthly_start)
    daily_start, daily_label = _period_start("daily")
    daily_iso = normalize_iso(daily_start.isoformat())
    daily_rows = [
        call for call in monthly_rows
        if normalize_iso(call.get("created_at")) >= daily_iso
    ]
    daily = _summarize_rows(daily_rows, "daily", daily_label, daily_start)
    
    alerts = []
    blocked = False
    
    # Monthly check
    if budget.get("monthly_limit_usd") is not None:
        limit = budget["monthly_limit_usd"]
        cost = monthly["total_cost_usd"]
        pct = (cost / limit * 100) if limit > 0 else (100 if cost > 0 else 0)
        if pct >= 100:
            alerts.append({"type": "monthly_exceeded", "limit": limit, "current": monthly["total_cost_usd"], "pct": round(pct, 1)})
            if budget.get("hard_limit"):
                blocked = True
        elif pct >= budget.get("alert_threshold_pct", 80):
            alerts.append({"type": "monthly_warning", "limit": limit, "current": monthly["total_cost_usd"], "pct": round(pct, 1)})
    
    # Daily check
    if budget.get("daily_limit_usd") is not None:
        limit = budget["daily_limit_usd"]
        cost = daily["total_cost_usd"]
        pct = (cost / limit * 100) if limit > 0 else (100 if cost > 0 else 0)
        if pct >= 100:
            alerts.append({"type": "daily_exceeded", "limit": limit, "current": daily["total_cost_usd"], "pct": round(pct, 1)})
            if budget.get("hard_limit"):
                blocked = True
        elif pct >= budget.get("alert_threshold_pct", 80):
            alerts.append({"type": "daily_warning", "limit": limit, "current": daily["total_cost_usd"], "pct": round(pct, 1)})

    # Per-agent and per-user caps: each binds only its own agent/user.
    # They never block the whole workspace; enforcement lives in the
    # guardrail reservation, this is the read side for the Budget page.
    # Spend comes from the monthly rows scanned once above, not a fresh
    # ledger read per cap.
    per_agent = []
    for agent_id, limit in (budget.get("per_agent_limits") or {}).items():
        spent = get_agent_spend(db, workspace_id, agent_id, "monthly", rows=monthly_rows)
        entry = {"agent_id": agent_id, "name": _agent_display_name(db, agent_id), "limit": limit, "spent": spent, "blocked": spent >= float(limit)}
        per_agent.append(entry)
        if entry["blocked"]:
            alerts.append({"type": "agent_budget_exceeded", "agent_id": agent_id, "limit": limit, "current": spent})
    per_user = []
    for user_id, limit in (budget.get("per_user_limits") or {}).items():
        spent = get_user_spend(db, workspace_id, user_id, "monthly", rows=monthly_rows)
        entry = {"user_id": user_id, "name": _user_display_name(db, user_id), "limit": limit, "spent": spent, "blocked": spent >= float(limit)}
        per_user.append(entry)
        if entry["blocked"]:
            alerts.append({"type": "user_budget_exceeded", "user_id": user_id, "limit": limit, "current": spent})

    # #445: Today total and the per-agent split on the Budget page
    # must come from the same scan and window. daily_by_agent is
    # built from the same daily_rows as the daily total, and
    # generated_at lets the page show both came from one read.
    daily_by_agent_map: dict[str, dict] = {}
    for call in daily_rows:
        key = str(call.get("agent_id") or "unknown")
        entry = daily_by_agent_map.setdefault(
            key, {"agent_id": key, "calls": 0, "tokens": 0, "cost_usd": 0.0}
        )
        entry["calls"] += 1
        entry["tokens"] += (call.get("prompt_tokens") or 0) + (call.get("completion_tokens") or 0)
        entry["cost_usd"] += call.get("cost_usd") or 0
    daily_by_agent = [
        {**entry, "name": _agent_display_name(db, entry["agent_id"]),
         "cost_usd": round(entry["cost_usd"], 8)}
        for entry in daily_by_agent_map.values()
    ]
    daily_by_agent.sort(key=lambda r: r["cost_usd"], reverse=True)

    from app.services import guardrails

    held = guardrails.held_reservations(db, workspace_id)
    return {
        "generated_at": now_iso(),
        "daily_by_agent": daily_by_agent,
        "budget": budget,
        "monthly": monthly,
        "daily": daily,
        "alerts": alerts,
        "blocked": blocked,
        "per_agent": per_agent,
        "per_user": per_user,
        # Money running calls have reserved but not spent yet. The
        # Budget page shows it next to spend so a cap that looks
        # unspent but blocks is explained, not mysterious.
        "active_reservations": {
            "count": len(held),
            "amount_usd": round(sum(float(r.get("amount_usd") or 0.0) for r in held), 8),
        },
    }


async def check_budget_and_notify(db: AnyDB, workspace_id: str) -> dict:
    """Check budget and deliver webhook alerts on newly crossed thresholds.

    Fires at most once per alert state (e.g. monthly_exceeded) until the
    state clears, so a dashboard page view or repeated checks don't spam
    the webhook. There is no email delivery: the app has no SMTP transport
    and the Budget page no longer collects alert emails; webhook delivery
    is the only alert path.

    A failed delivery is recorded as failed and the alert state is NOT
    marked notified, so the next check tries again instead of silently
    dropping the alert. Deliveries go to budget_alert subscriptions
    (signed) and to the legacy ``alert_webhook`` URL when one is set.
    """
    # Sync Firestore scans off the event loop (#424): check_budget
    # blocks on ledger reads, and running it inline stalled every
    # other request sharing the loop until the client aborted.
    result = await asyncio.to_thread(check_budget, db, workspace_id)

    ws = db.get(WORKSPACES, workspace_id)
    if ws is None:
        return result

    from app.services import outbound_webhooks

    webhook = (result.get("budget") or {}).get("alert_webhook")
    subscriptions = [
        sub for sub in db.query(outbound_webhooks.SUBSCRIPTIONS, "workspace_id", workspace_id)
        if sub.get("active", True) and "budget_alert" in (sub.get("events") or [])
    ]
    if not webhook and not subscriptions:
        return result

    state = ",".join(sorted(a["type"] for a in result.get("alerts", []))) or "ok"
    settings = ws.get("settings") or {}
    budget = settings.get("budget") or {}
    last_notified = budget.get(LAST_NOTIFIED_KEY)
    if state == last_notified:
        return result
    if state == "ok":
        # Healthy again - clear the notified marker so the next breach re-alerts.
        if last_notified and last_notified != "ok":
            budget[LAST_NOTIFIED_KEY] = "ok"
            settings["budget"] = budget
            ws["settings"] = settings
            db.set(WORKSPACES, workspace_id, ws)
        return result

    payload = {
        "event": "budget_alert",
        "workspace_id": workspace_id,
        "alerts": result.get("alerts", []),
        "blocked": result.get("blocked", False),
        "monthly": result.get("monthly", {}),
        "daily": result.get("daily", {}),
        "sent_at": datetime.now(timezone.utc).isoformat(),
    }
    all_delivered = True
    for delivery in await outbound_webhooks.dispatch_event(db, workspace_id, "budget_alert", payload):
        if delivery.get("status") != "delivered":
            all_delivered = False
    if webhook:
        legacy = await outbound_webhooks.deliver_to_url(
            db, workspace_id, webhook, "budget_alert", payload
        )
        if legacy.get("status") != "delivered":
            all_delivered = False

    # Only mark the state notified when every alert actually landed.
    # A failed delivery stays failed in the log (and is retried with
    # backoff), and the next check re-attempts the alert.
    if all_delivered:
        budget[LAST_NOTIFIED_KEY] = state
        settings["budget"] = budget
        ws["settings"] = settings
        db.set(WORKSPACES, workspace_id, ws)
    return result
