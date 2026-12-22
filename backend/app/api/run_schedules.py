"""Scheduled agent, team and orchestrator runs.

A user can schedule an agent run, a team run, or an orchestrator run
from the UI (one-time at a time, or recurring on a cron-style
schedule). Scheduled runs execute on the same in-process tick as
scheduled workflows, through the same runner and the same run store,
with ``trigger_source="schedule"``.

- POST /workspaces/{wid}/schedules: create (target agent, team or
  orchestrator, input, once with run_at, or cron with an expression
  and a timezone).
- GET /workspaces/{wid}/schedules: list, filterable by target.
- GET/PATCH/DELETE /workspaces/{wid}/schedules/{id}: read, change
  (timing re-validated), remove.
- POST /workspaces/{wid}/schedules/{id}/run-now: fire once right now
  as a manual run, without touching the schedule's timing.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.api.deps import get_current_user
from app.api.workspaces import workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import UserRow, WorkspaceRow
from app.services import run_schedule_service
from app.services.run_schedule_service import ScheduleValidationError

router = APIRouter(
    prefix="/workspaces/{workspace_id}/schedules",
    tags=["Run Schedules"],
)


class ScheduleCreate(BaseModel):
    target_type: str = Field(..., pattern="^(agent|team|orchestrator)$")
    target_id: str = Field(..., min_length=1, max_length=128)
    input: str = Field(..., min_length=1, max_length=20000)
    schedule_type: str = Field(..., pattern="^(once|cron)$")
    run_at: str | None = Field(None, max_length=64)
    cron: str | None = Field(None, max_length=128)
    timezone: str | None = Field(None, max_length=64)
    overlap_policy: str | None = Field(None, pattern="^(parallel|skip|queue)$")


class ScheduleUpdate(BaseModel):
    input: str | None = Field(None, min_length=1, max_length=20000)
    schedule_type: str | None = Field(None, pattern="^(once|cron)$")
    run_at: str | None = Field(None, max_length=64)
    cron: str | None = Field(None, max_length=128)
    timezone: str | None = Field(None, max_length=64)
    overlap_policy: str | None = Field(None, pattern="^(parallel|skip|queue)$")
    enabled: bool | None = None


async def _get_schedule_or_404(db: AnyDB, workspace: dict, schedule_id: UUID) -> dict:
    schedule = await run_schedule_service.get_schedule_by_id(db, str(schedule_id))
    if schedule is None or str(schedule.get("workspace_id") or "") != str(workspace.id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schedule not found")
    return schedule


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_schedule_endpoint(
    body: ScheduleCreate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Create a schedule for an agent run, a team run, or an orchestrator run."""
    try:
        schedule = await run_schedule_service.create_schedule(
            db, str(workspace.id), body.target_type, body.target_id,
            body.input, body.schedule_type,
            run_at=body.run_at, cron=body.cron, timezone_name=body.timezone,
            created_by=str(current_user.get("id") or ""),
            overlap_policy=body.overlap_policy,
        )
    except ScheduleValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return run_schedule_service.public_schedule(schedule)


@router.get("")
async def list_schedules(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    target_type: str | None = Query(None, pattern="^(agent|team|orchestrator)$"),
    target_id: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
):
    """List schedules in the workspace, soonest next run first."""
    schedules, total = await run_schedule_service.list_workspace_schedules(
        db, str(workspace.id), target_type=target_type, target_id=target_id,
        page=page, page_size=page_size,
    )
    return {
        "schedules": [run_schedule_service.public_schedule(s) for s in schedules],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/{schedule_id}")
async def get_schedule(
    schedule_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
):
    schedule = await _get_schedule_or_404(db, workspace, schedule_id)
    return run_schedule_service.public_schedule(schedule)


@router.patch("/{schedule_id}")
async def update_schedule_endpoint(
    schedule_id: UUID,
    body: ScheduleUpdate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    schedule = await _get_schedule_or_404(db, workspace, schedule_id)
    try:
        updated = await run_schedule_service.update_schedule(
            db, schedule, body.model_dump(exclude_unset=True),
        )
    except ScheduleValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return run_schedule_service.public_schedule(updated)


@router.delete("/{schedule_id}")
async def delete_schedule_endpoint(
    schedule_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    schedule = await _get_schedule_or_404(db, workspace, schedule_id)
    await run_schedule_service.delete_schedule(db, schedule)
    return {"deleted": True, "schedule_id": str(schedule["id"])}


@router.post("/{schedule_id}/run-now")
async def run_schedule_now(
    schedule_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Fire a schedule once right now, as a manual run."""
    schedule = await _get_schedule_or_404(db, workspace, schedule_id)
    if not schedule.get("enabled", True):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Schedule is disabled")
    try:
        run = await run_schedule_service.fire_schedule_now(
            db, schedule, str(current_user.get("id") or ""),
        )
    except ScheduleValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return {"run_id": str(run["id"]), "status": run.get("status")}
