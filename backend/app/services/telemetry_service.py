"""Telemetry & Observability service - events, audit logs, stats (Firestore)."""

import asyncio
from datetime import datetime, timedelta, timezone

from app.core.collections import (
    ADMIN_AUDIT,
    AUDIT,
    EVENTS,
    RUN_QUEUE,
    SCHEDULER_CLAIMS,
    SYSTEM_STATE,
)
from app.core.db import AnyDB, stamp
from app.schemas.telemetry import TelemetryEventCreate

def _call_tokens(row: dict) -> int:
    from app.services import mcp_service

    return mcp_service.call_total_tokens(row)


# ─── Retention pruning ────────────────────────────────────────

def prune_retention(db, telemetry_days: int | None = None, audit_days: int | None = None, now: datetime | None = None) -> dict:
    """Delete rows older than the retention settings.

    Telemetry events older than ``telemetry_retention_days`` go, and both
    audit collections (``audit_logs`` and the admin ``admin_audit`` log)
    older than ``audit_retention_days`` go. Rows are stamped with ISO
    ``created_at``, so the cutoff comparison is lexicographic. Returns
    how many rows were deleted per collection. Never raises: a failed
    prune is logged by the caller, never fatal to the tick that ran it.
    """
    from app.core import deployment

    now = now or datetime.now(timezone.utc)
    values = deployment.effective_values(db)
    if telemetry_days is None:
        telemetry_days = int(values.get("telemetry_retention_days", 90))
    if audit_days is None:
        audit_days = int(values.get("audit_retention_days", 90))
    telemetry_cutoff = (now - timedelta(days=max(telemetry_days, 0))).isoformat()
    audit_cutoff = (now - timedelta(days=max(audit_days, 0))).isoformat()

    def _prune(coll: str, cutoff: str) -> int:
        # Targeted range query: only rows past the cutoff are read.
        # The old shape downloaded the whole collection to find the
        # few expired rows, daily, on quota. Rows with no created_at
        # sort before any cutoff and are pruned too, as before: the
        # range query cannot see a missing field, so those are caught
        # by the explicit empty-string comparison below.
        deleted = 0
        for row in db.query_range(coll, "created_at", "<", cutoff):
            db.delete(coll, row["id"])
            deleted += 1
        for row in db.query(coll, "created_at", ""):
            db.delete(coll, row["id"])
            deleted += 1
        return deleted

    claims_cutoff = (now - timedelta(days=2)).isoformat()
    return {
        "telemetry_events": _prune(EVENTS, telemetry_cutoff),
        "audit_logs": _prune(AUDIT, audit_cutoff),
        "admin_audit": _prune(ADMIN_AUDIT, audit_cutoff),
        # Scheduler firing claims (see app.core.scheduler): one small
        # row per firing, only needed to dedupe the minute it covers.
        "scheduler_claims": _prune(SCHEDULER_CLAIMS, claims_cutoff),
        # Finished durable-queue jobs: same 2-day evidence window.
        # Queued/running jobs are never pruned by age alone here;
        # recovery owns those (dead-letter after max attempts).
        "run_queue": _prune_finished_jobs(db, claims_cutoff),
    }



def _prune_finished_jobs(db, cutoff: str) -> int:
    """Delete done/dead run-queue jobs older than the cutoff."""
    deleted = 0
    for status in ("done", "dead"):
        for row in db.query(RUN_QUEUE, "status", status):
            if (row.get("created_at") or "") < cutoff:
                db.delete(RUN_QUEUE, row["id"])
                deleted += 1
    return deleted

# ─── Errors ──────────────────────────────────────────


class TelemetryError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


class TelemetryEventNotFoundError(TelemetryError):
    def __init__(self):
        super().__init__("Telemetry event not found", status_code=404)


# ─── Telemetry Events ────────────────────────────────


async def create_event(
    db: AnyDB,
    workspace_id: str | None,
    event_in: TelemetryEventCreate,
    execution_id: str | None = None,
    user_id: str | None = None,
) -> dict:
    """Record a telemetry event."""
    event = stamp({
        "workspace_id": str(workspace_id) if workspace_id else None,
        "execution_id": str(execution_id) if execution_id else None,
        "event_name": event_in.event_name,
        "event_type": event_in.event_type,
        "severity": event_in.severity.value,
        "attributes": event_in.attributes,
        "body": event_in.body,
        "duration_ms": event_in.duration_ms,
        "error_message": event_in.error_message,
        "cost_usd": event_in.cost_usd,
        "trace_id": event_in.trace_id,
        "span_id": event_in.span_id,
    })
    db.add(EVENTS, event)
    return event


async def get_event_by_id(db: AnyDB, event_id: str) -> dict | None:
    return db.get(EVENTS, str(event_id))


async def list_events(
    db: AnyDB,
    workspace_id: str | None = None,
    event_type: str | None = None,
    severity=None,
    execution_id: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[dict], int]:
    """List telemetry events with optional filters."""
    # Fast path: only the workspace filter → order+limit pushed to Firestore
    # (composite index in firestore.indexes.json). With extra filters the
    # full workspace slice is still needed, so keep the in-memory path.
    if event_type is None and severity is None and execution_id is None:
        if workspace_id is None:
            rows = db.query_top(EVENTS, None, None, limit + offset + 1)
            total = db.count(EVENTS)
        else:
            rows = db.query_top(EVENTS, "workspace_id", str(workspace_id), limit + offset + 1)
            total = db.count(EVENTS, "workspace_id", str(workspace_id))
        return rows[offset : offset + limit], total

    rows = db.query(EVENTS) if workspace_id is None else db.query(EVENTS, "workspace_id", str(workspace_id))

    if event_type is not None:
        rows = [r for r in rows if r.get("event_type") == event_type]
    if severity is not None:
        sv = severity.value if hasattr(severity, "value") else severity
        rows = [r for r in rows if r.get("severity") == sv]
    if execution_id is not None:
        # A run's events are found two ways: the execution_id column
        # (standalone runs carry the run id there) and
        # attributes.run_id (execution-linked runs carry the workflow
        # execution id in the column and their own run id in the
        # attributes, so filtering the column alone found nothing for
        # them and RunInspector's "View in Telemetry" came back empty).
        rows = [
            r for r in rows
            if str(r.get("execution_id") or "") == str(execution_id)
            or str((r.get("attributes") or {}).get("run_id") or "") == str(execution_id)
        ]

    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows[offset : offset + limit], len(rows)


# ─── Audit Logs ──────────────────────────────────────


async def create_audit_log(
    db: AnyDB,
    workspace_id: str | None,
    user_id: str | None,
    action,
    resource_type: str,
    resource_id: str | None = None,
    details: dict | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> dict:
    """Record an audit log entry.

    Same row shape and return as before, plus the two things
    audit_service.record_security_event already does for security
    events (#456): the row joins the hash chain (prev_hash/hash,
    head in system_state) and a copy goes to the log pipeline with
    component "audit", so the Logs page audit filter sees tool
    calls and approval decisions too, not only security events.
    Both extras are best-effort: a chain or log failure never
    blocks or changes the audit row itself.
    """
    log = stamp({
        "workspace_id": str(workspace_id) if workspace_id else None,
        "user_id": str(user_id) if user_id else None,
        "action": action.value if hasattr(action, "value") else str(action),
        "resource_type": resource_type,
        "resource_id": resource_id,
        "details": details,
        "ip_address": ip_address,
        "user_agent": user_agent,
    })
    # Hash chain: each row commits to the previous row's hash, so
    # editing or deleting history breaks verify. Lazy import keeps
    # the services package init out of this module's import path.
    try:
        from app.services import audit_service

        head = db.get(SYSTEM_STATE, "audit_chain_head") or {}
        log["prev_hash"] = head.get("hash") or "genesis"
        log["hash"] = audit_service.audit_row_hash(log)
    except Exception:  # noqa: BLE001
        log["prev_hash"] = None
        log["hash"] = None
    db.add(AUDIT, log)
    if log.get("hash"):
        try:
            db.set(SYSTEM_STATE, "audit_chain_head", {
                "id": "audit_chain_head",
                "hash": log["hash"],
                "row_id": str(log.get("id")),
                "created_at": log.get("created_at"),
            })
        except Exception:  # noqa: BLE001
            pass
    # Copy into the log pipeline. The audit row above is the truth
    # and is never sampled or dropped; the copy is best-effort and
    # log_service redacts secret-looking attribute values.
    try:
        from app.services import log_service

        log_service.emit(
            db,
            f"audit.{log['action']}",
            severity="info",
            component="audit",
            message=f"Audit: {log['action']}",
            workspace_id=log.get("workspace_id"),
            user_id=log.get("user_id"),
            plane="audit",
            attributes={
                "action": log["action"],
                "resource_type": resource_type,
                "resource_id": log.get("resource_id"),
                "details": details,
            },
        )
    except Exception:  # noqa: BLE001
        pass
    return log


async def list_audit_logs(
    db: AnyDB,
    workspace_id: str | None = None,
    user_id: str | None = None,
    action=None,
    resource_type: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[dict], int]:
    """List audit logs with optional filters."""
    if user_id is None and action is None and resource_type is None:
        if workspace_id is None:
            rows = db.query_top(AUDIT, None, None, limit + offset + 1)
            total = db.count(AUDIT)
        else:
            rows = db.query_top(AUDIT, "workspace_id", str(workspace_id), limit + offset + 1)
            total = db.count(AUDIT, "workspace_id", str(workspace_id))
        return rows[offset : offset + limit], total

    rows = db.query(AUDIT) if workspace_id is None else db.query(AUDIT, "workspace_id", str(workspace_id))

    if user_id is not None:
        rows = [r for r in rows if str(r.get("user_id") or "") == str(user_id)]
    if action is not None:
        av = action.value if hasattr(action, "value") else action
        rows = [r for r in rows if r.get("action") == av]
    if resource_type is not None:
        rows = [r for r in rows if r.get("resource_type") == resource_type]

    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows[offset : offset + limit], len(rows)


# ─── Dashboard Stats ─────────────────────────────────


def _deduped_event_cost(rows: list[dict]) -> float:
    """Sum event cost with each run's spend counted once.

    A workflow completion event already includes every child run's
    spend, and an orchestrator or team parent event already includes
    its members' spend, so summing every event counts both twice. A
    parked run that later resumes records a second event for its final
    outcome, so even one run's own events double count. The sum keeps
    the latest event per run, skips a run event whose spend is already
    inside a parent or workflow event, and counts each workflow event
    once. Events with no run id (custom events, hand-written rows)
    count as-is. Told apart by event name, as the parked-resume fix
    noted: workflow events carry the workflow total, run events carry
    one run's total.
    """
    run_events: dict[str, dict] = {}
    workflow_events: dict[str, dict] = {}
    other_cost = 0.0
    for r in rows:
        name = r.get("event_name") or ""
        if name.startswith("workflow_execution_"):
            key = str(r.get("execution_id") or "")
            prev = workflow_events.get(key)
            if prev is None or (r.get("created_at") or "") >= (prev.get("created_at") or ""):
                workflow_events[key] = r
            continue
        run_id = (r.get("attributes") or {}).get("run_id")
        if not run_id:
            other_cost += r.get("cost_usd") or 0
            continue
        key = str(run_id)
        prev = run_events.get(key)
        if prev is None or (r.get("created_at") or "") >= (prev.get("created_at") or ""):
            run_events[key] = r
    # A parent event that includes child spend covers its members, and
    # a workflow event covers every run linked to that execution.
    inclusive_parents = {
        rid for rid, e in run_events.items()
        if (e.get("attributes") or {}).get("includes_child_spend")
    }
    covered_executions = set(workflow_events)
    total = other_cost
    for e in workflow_events.values():
        total += e.get("cost_usd") or 0
    for e in run_events.values():
        attrs = e.get("attributes") or {}
        parent_id = attrs.get("parent_run_id")
        if parent_id and str(parent_id) in inclusive_parents:
            continue
        if str(e.get("execution_id") or "") in covered_executions:
            continue
        total += e.get("cost_usd") or 0
    return round(total, 8)


async def get_workspace_stats(db: AnyDB, workspace_id: str, days: int = 7) -> dict:
    """Get workspace dashboard statistics.

    Usage totals (LLM calls, tokens, runs) come from the llm_calls
    ledger and the run store as well as from telemetry events: a run
    that only wrote llm_calls used to leave this page at 0 events and
    $0.0000 even though real model spend happened.
    """
    from app.services import mcp_service, run_store

    since = datetime.now(timezone.utc) - timedelta(days=days)
    since_iso = since.isoformat()

    # Four independent reads: events, the llm_calls ledger, the run
    # count, and the audit log. They used to run one after another, each
    # paying its own Firestore round trip. Overlap them in worker
    # threads: every one of these is a sync read (list_runs is an async
    # shell around one), and the Firestore client is thread-safe while
    # the SQLite fallback serializes on its own lock.
    rows, llm_rows, (_, run_total), audit_rows = await asyncio.gather(
        asyncio.to_thread(db.query_since, EVENTS, "workspace_id", str(workspace_id), since_iso),
        asyncio.to_thread(db.query_since, mcp_service.LLM_CALLS, "workspace_id", str(workspace_id), since_iso),
        asyncio.to_thread(
            asyncio.run,
            run_store.list_runs(db, workspace_id=str(workspace_id), since_iso=since_iso, page=1, page_size=1),
        ),
        asyncio.to_thread(db.query_since, AUDIT, "workspace_id", str(workspace_id), since_iso),
    )

    event_counts: dict[str, int] = {}
    error_count = 0
    durations = []
    for r in rows:
        etype = r.get("event_type") or "unknown"
        event_counts[etype] = event_counts.get(etype, 0) + 1
        if r.get("severity") in ("error", "critical"):
            error_count += 1
        if r.get("duration_ms") is not None:
            durations.append(r["duration_ms"])
    event_cost = _deduped_event_cost(rows)

    audit_counts: dict[str, int] = {}
    for r in audit_rows:
        act = r.get("action") or "unknown"
        audit_counts[act] = audit_counts.get(act, 0) + 1

    # One ledger for cost: the llm_calls ledger. Telemetry events only
    # exist for agent and workflow executions, so summing event cost
    # undercounted direct chat, streaming and eval judge calls, and the
    # Telemetry page disagreed with the Budget page and the dashboard
    # for the same workspace and window. total_cost_usd is now the
    # ledger sum; the event-only sum is kept separately so a reader can
    # still see what the events themselves carried. Failed provider
    # attempts are not calls: their rows carry estimated tokens for a
    # call that never happened, so they stay out of the call count and
    # the token total, same as the cost summaries do.
    llm_rows = [r for r in llm_rows if not r.get("is_error")]
    llm_cost = round(float(sum(r.get("cost_usd") or 0 for r in llm_rows)), 8)
    return {
        "period_days": days,
        "total_events": sum(event_counts.values()),
        "errors": error_count,
        "total_cost_usd": llm_cost,
        "telemetry_event_cost_usd": round(event_cost, 8),
        "avg_duration_ms": round(sum(durations) / len(durations), 2) if durations else 0.0,
        "events_by_type": event_counts,
        "audit_by_action": audit_counts,
        "llm_calls": len(llm_rows),
        "total_tokens": sum(_call_tokens(r) for r in llm_rows),
        "llm_cost_usd": llm_cost,
        "agent_runs": run_total,
    }
