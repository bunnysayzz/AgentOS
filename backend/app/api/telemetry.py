"""Telemetry & Observability API routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.deps import get_current_active_user, get_current_user_or_guest, is_guest_user
from app.api.workspaces import workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import AuditAction, EventSeverity
from app.core.rows import UserRow, WorkspaceRow
from app.schemas.telemetry import (
    AuditLogResponse,
    TelemetryEventCreate,
    TelemetryEventResponse,
)
from app.services import run_store, telemetry_service

router = APIRouter(
    prefix="/workspaces/{workspace_id}",
    tags=["Telemetry & Observability"],
)


# ─── Telemetry Events ────────────────────────────────


@router.post("/events", response_model=TelemetryEventResponse, status_code=status.HTTP_201_CREATED)
async def create_event(
    event_in: TelemetryEventCreate,
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Record a telemetry event."""
    event = await telemetry_service.create_event(
        db, workspace.id, event_in, user_id=current_user.id
    )
    return TelemetryEventResponse.model_validate(event)


@router.get("/events", response_model=list[TelemetryEventResponse])
async def list_events(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    current_user: UserRow = Depends(get_current_user_or_guest),
    event_type: str | None = Query(None),
    severity: EventSeverity | None = Query(None),
    execution_id: UUID | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AnyDB = Depends(get_db),
):
    """List telemetry events with optional filters."""
    events, total = await telemetry_service.list_events(
        db,
        workspace_id=workspace.id,
        event_type=event_type,
        severity=severity,
        execution_id=execution_id,
        limit=limit,
        offset=offset,
    )
    guest = is_guest_user(current_user)
    return [
        TelemetryEventResponse.model_validate(
            run_store.redact_run_content({**e}) if guest else e
        )
        for e in events
    ]


@router.get("/events/stats")
async def get_event_stats(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    days: int = Query(7, ge=1, le=90),
    db: AnyDB = Depends(get_db),
):
    """Get workspace dashboard statistics."""
    stats = await telemetry_service.get_workspace_stats(db, workspace.id, days=days)
    return stats


@router.get("/events/{event_id}", response_model=TelemetryEventResponse)
async def get_event(
    event_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    current_user: UserRow = Depends(get_current_user_or_guest),
    db: AnyDB = Depends(get_db),
):
    """Get a specific telemetry event."""
    event = await telemetry_service.get_event_by_id(db, event_id)
    if event is None or event.workspace_id != workspace.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    if is_guest_user(current_user):
        event = run_store.redact_run_content({**event})
    return TelemetryEventResponse.model_validate(event)


# ─── Audit Logs ──────────────────────────────────────


@router.get("/audit-logs", response_model=list[AuditLogResponse])
async def list_audit_logs(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    current_user: UserRow = Depends(get_current_user_or_guest),
    action: AuditAction | None = Query(None),
    resource_type: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AnyDB = Depends(get_db),
):
    """List audit logs for a workspace."""
    logs, total = await telemetry_service.list_audit_logs(
        db,
        workspace_id=workspace.id,
        action=action,
        resource_type=resource_type,
        limit=limit,
        offset=offset,
    )
    guest = is_guest_user(current_user)
    return [
        AuditLogResponse.model_validate(
            run_store.redact_run_content({**l}) if guest else l
        )
        for l in logs
    ]
