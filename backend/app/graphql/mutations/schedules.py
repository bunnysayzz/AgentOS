"""Run schedule mutations (PR 8).

Same service functions, same workspace checks, same roles as the
REST twins: member or above for create, update, delete and
run-now. The service raises ``ScheduleValidationError`` (a plain
``ValueError``) for a bad target or timing, and REST maps that to
400, so the resolvers do the same. Delete returns a payload with
the schedule plus a success flag, because REST answers 204
there. Run-now returns the run it started, with its status.
"""

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    _bad_input,
    _not_found,
    build_input,
    require_signed_in,
    set_fields,
)
from app.graphql.mutations.inputs import (
    ScheduleCreateInput,
    ScheduleUpdateInput,
)
from app.graphql.types.ops import RunSchedule
from app.graphql.types.run import Run
from app.api.run_schedules import ScheduleCreate, ScheduleUpdate
from app.services import run_schedule_service


@strawberry.type
class DeleteRunSchedulePayload:
    """Delete result: the schedule as it was, plus a success flag."""

    success: bool
    schedule: RunSchedule


@strawberry.type
class RunScheduleNowPayload:
    """Run-now result: the run the schedule started, plus its status."""

    success: bool
    run: Run
    status: str


async def _schedule_in_workspace(
    ctx: GraphQLContext, workspace: dict, schedule_id: str
) -> dict:
    """Load a schedule that belongs to this workspace, or 404."""
    row = await run_schedule_service.get_schedule_by_id(ctx.db, str(schedule_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Schedule not found")
    return row


async def resolve_create_run_schedule(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: ScheduleCreateInput,
) -> RunSchedule:
    """Create a schedule. REST twin: POST /workspaces/{id}/schedules."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    body = build_input(ScheduleCreate, set_fields(input))
    try:
        row = await run_schedule_service.create_schedule(
            ctx.db,
            str(workspace["id"]),
            body.target_type,
            body.target_id,
            body.input,
            body.schedule_type,
            run_at=body.run_at,
            cron=body.cron,
            timezone_name=body.timezone,
            created_by=str(ctx.user.get("id") or ""),
        )
    except run_schedule_service.ScheduleValidationError as exc:
        raise _bad_input(str(exc))
    return RunSchedule.from_row(row)


async def resolve_update_run_schedule(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    id: str,
    input: ScheduleUpdateInput,
) -> RunSchedule:
    """Update a schedule. REST twin: PATCH .../schedules/{id}."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _schedule_in_workspace(ctx, workspace, id)
    body = build_input(ScheduleUpdate, set_fields(input))
    try:
        row = await run_schedule_service.update_schedule(
            ctx.db, row, body.model_dump(exclude_unset=True)
        )
    except run_schedule_service.ScheduleValidationError as exc:
        raise _bad_input(str(exc))
    return RunSchedule.from_row(row)


async def resolve_delete_run_schedule(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> DeleteRunSchedulePayload:
    """Delete a schedule. REST twin: DELETE .../schedules/{id}."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _schedule_in_workspace(ctx, workspace, id)
    await run_schedule_service.delete_schedule(ctx.db, row)
    return DeleteRunSchedulePayload(
        success=True, schedule=RunSchedule.from_row(row)
    )


async def resolve_run_schedule_now(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> RunScheduleNowPayload:
    """Fire a schedule once right now. REST twin: POST .../schedules/{id}/run-now."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _schedule_in_workspace(ctx, workspace, id)
    if not row.get("enabled", True):
        raise _bad_input("Schedule is disabled")
    try:
        run = await run_schedule_service.fire_schedule_now(
            ctx.db, row, str(ctx.user.get("id") or "")
        )
    except run_schedule_service.ScheduleValidationError as exc:
        raise _bad_input(str(exc))
    return RunScheduleNowPayload(
        success=True,
        run=Run.from_row(run),
        status=str(run.get("status") or ""),
    )
