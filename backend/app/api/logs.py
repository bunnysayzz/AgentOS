"""Logs management API: search, tail, stats, sinks, export.

Workspace scope is always server-derived from membership. A forged
workspace_id filter outside the caller's membership matches nothing.
Sink config is instance owner/admin only (superuser), because a sink
can send every workspace's logs to an external account. Guests read
only the demo workspace, metadata capture only.
"""

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from app.api.deps import get_current_user_or_guest, is_guest_user, require_superuser
from app.core.collections import MEMBERS, WORKSPACES
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.rows import UserRow
from app.services import log_service

router = APIRouter(prefix="/logs", tags=["Logs"])


class SinkIn(BaseModel):
    name: str = "sink"
    type: str
    enabled: bool = True
    level: str = "info"
    sampling_rate: float = Field(default=1.0, ge=0, le=1)
    retention_days: int = Field(default=30, ge=1, le=3650)
    daily_byte_cap: int = Field(default=0, ge=0)
    config: dict = {}
    secret: str | None = None
    clear_secret: bool = False


def _scope(db, user):
    """(allowed workspace ids, include system events)."""
    if is_guest_user(user):
        demo = [r["id"] for r in db.query(WORKSPACES, "is_demo", True) if not r.get("deleted_at")]
        # Guest Logs page is never an empty shell: seed metadata demo
        # events on first read. External sinks stay off on the demo.
        try:
            from app.services import demo_service

            for workspace_id in demo:
                demo_service._seed_demo_log_events(db, str(workspace_id))
        except Exception:  # noqa: BLE001
            pass
        return set(demo), False
    if user.get("is_superuser"):
        return {r["id"] for r in db.query(WORKSPACES) if not r.get("deleted_at")}, True
    rows = db.query(MEMBERS, "user_id", str(user.get("id")))
    return {str(r["workspace_id"]) for r in rows}, False


def _filters(workspace_id, severity, min_severity, component, event_type, run_id, agent_id, search):
    return {
        "workspace_id": workspace_id, "severity": severity,
        "min_severity": min_severity, "component": component,
        "event_type": event_type, "run_id": run_id,
        "agent_id": agent_id, "search": search,
    }


@router.get("")
async def list_logs(
    workspace_id: str | None = Query(None),
    severity: str | None = Query(None),
    min_severity: str | None = Query(None),
    component: str | None = Query(None),
    event_type: str | None = Query(None),
    run_id: str | None = Query(None),
    agent_id: str | None = Query(None),
    search: str | None = Query(None),
    cursor: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_user_or_guest),
):
    allowed, system = _scope(db, current_user)
    result = log_service.query_events(
        db, allowed_workspaces=allowed, include_system=system,
        filters=_filters(workspace_id, severity, min_severity, component,
                         event_type, run_id, agent_id, search),
        cursor=cursor, limit=limit,
    )
    result["tail_mode"] = "polling"
    return result


@router.get("/tail")
async def tail_logs(
    request: Request,
    workspace_id: str | None = Query(None),
    severity: str | None = Query(None),
    component: str | None = Query(None),
    search: str | None = Query(None),
    run_id: str | None = Query(None),
    agent_id: str | None = Query(None),
    cursor: str | None = Query(None),
    stream: bool = Query(False),
    limit: int = Query(100, ge=1, le=500),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_user_or_guest),
):
    """Polling cursor tail by default, labelled as polling. stream=true
    gives a short-lived SSE feed the client reconnects with the cursor."""
    allowed, system = _scope(db, current_user)
    filters = _filters(workspace_id, severity, None, component, None, run_id, agent_id, search)
    if not stream:
        result = log_service.query_events(
            db, allowed_workspaces=allowed, include_system=system,
            filters=filters, cursor=cursor, limit=limit, after_cursor=bool(cursor),
        )
        if not cursor:
            result = log_service.query_events(
                db, allowed_workspaces=allowed, include_system=system,
                filters=filters, limit=limit,
            )
            if result["events"]:
                last = result["events"][-1]
                result["cursor"] = f"{last.get('occurred_at')}|{last.get('event_id')}"
        result["tail_mode"] = "polling"
        return result

    async def feed():
        current = cursor
        for _ in range(25):
            if await request.is_disconnected():
                return
            result = log_service.query_events(
                db, allowed_workspaces=allowed, include_system=system,
                filters=filters, cursor=current, limit=limit,
                after_cursor=bool(current),
            )
            for event in result["events"]:
                yield f"data: {json.dumps(event, default=str)}\n\n"
                current = f"{event.get('occurred_at')}|{event.get('event_id')}"
            yield f"event: cursor\ndata: {json.dumps({'cursor': current, 'tail_mode': 'sse'})}\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(feed(), media_type="text/event-stream")


@router.get("/stats")
async def log_stats(
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_user_or_guest),
):
    allowed, system = _scope(db, current_user)
    result = log_service.stats(db, allowed_workspaces=allowed, include_system=system)
    if is_guest_user(current_user):
        result["sinks"] = []
        result["counters"] = {}
    return result


@router.get("/export")
async def export_logs(
    workspace_id: str | None = Query(None),
    severity: str | None = Query(None),
    component: str | None = Query(None),
    search: str | None = Query(None),
    format: str = Query("jsonl"),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_user_or_guest),
):
    # Export is a download of the whole filtered log, not a page view.
    # Guests may tail the redacted demo metadata on the Logs page, but
    # bulk export needs a signed-in account, same gate the sink routes
    # give an unauthenticated caller: 401.
    if is_guest_user(current_user):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in to export logs.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    allowed, system = _scope(db, current_user)
    result = log_service.query_events(
        db, allowed_workspaces=allowed, include_system=system,
        filters=_filters(workspace_id, severity, None, component, None, None, None, search),
        limit=500,
    )
    events = result["events"][-500:]
    body, media = log_service.export_events(events, format)
    log_service.emit(
        db, "export.logs", component="logs", severity="info",
        message=f"Log export ({format}, {len(events)} events)",
        workspace_id=workspace_id if workspace_id in allowed else None,
        user_id=current_user.get("id"), guest=is_guest_user(current_user),
        plane="audit",
    )
    ext = "csv" if format == "csv" else "jsonl"
    return Response(
        content=body, media_type=media,
        headers={"Content-Disposition": f'attachment; filename="agentos-logs.{ext}"'},
    )


@router.get("/sinks")
async def list_sinks(
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    cfg = log_service.env_config()
    return {
        "sinks": [log_service.public_sink(s) for s in log_service.list_sinks(db)],
        "env_sinks_active": cfg["env_sinks_active"],
        "env_override_warning": (
            "AGENTOS_LOG_SINKS is set, env sinks win over Settings sinks."
            if cfg["env_sinks_active"] else None
        ),
        "sink_types": list(log_service.SINK_TYPES),
    }


@router.post("/sinks", status_code=status.HTTP_201_CREATED)
async def create_sink(
    payload: SinkIn,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    try:
        return log_service.create_sink(db, payload.model_dump(), user_id=current_user.get("id"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/sinks/{sink_id}")
async def update_sink(
    sink_id: str,
    payload: SinkIn,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    updated = log_service.update_sink(
        db, sink_id, payload.model_dump(exclude_unset=True), user_id=current_user.get("id")
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Sink not found")
    return updated


@router.delete("/sinks/{sink_id}")
async def delete_sink(
    sink_id: str,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    if not log_service.delete_sink(db, sink_id, user_id=current_user.get("id")):
        raise HTTPException(status_code=404, detail="Sink not found")
    return {"deleted": True}


@router.post("/sinks/{sink_id}/test")
async def test_sink(
    sink_id: str,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    result = log_service.test_sink(db, sink_id, user_id=current_user.get("id"))
    if result is None:
        raise HTTPException(status_code=404, detail="Sink not found")
    return result


@router.post("/deadletter/replay")
async def replay_deadletter(
    sink_id: str | None = Query(None),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    return log_service.replay_dead_letters(db, sink_id)


@router.post("/retention/prune")
async def prune_logs(
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    result = log_service.prune(db)
    log_service.emit(
        db, "logs.retention.pruned", component="logs",
        message=f"Log retention pruned {result['deleted']} events",
        user_id=current_user.get("id"), plane="audit",
    )
    return result
