"""Run schedule queries (PR 6).

Each resolver calls the same service function its REST twin calls,
with the same workspace check through ``require_workspace`` from
``context.py``. No business logic lives in resolvers.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection, fetch_all
from app.graphql.types.ops import RunSchedule, RunScheduleConnection
from app.services import run_schedule_service


def _not_found(detail: str = "Schedule not found") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


async def resolve_run_schedules(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    target_type: str | None = None,
    target_id: str | None = None,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> RunScheduleConnection:
    """Schedules in a workspace. REST twin: GET .../schedules."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    rows, total = await fetch_all(
        lambda page, page_size: run_schedule_service.list_workspace_schedules(
            ctx.db,
            str(workspace["id"]),
            target_type=target_type,
            target_id=target_id,
            page=page,
            page_size=page_size,
        )
    )
    return build_connection(
        RunScheduleConnection,
        [RunSchedule.from_row(row) for row in rows],
        total,
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_run_schedule(
    info: Info[GraphQLContext, None], workspace_id: str, schedule_id: str
) -> RunSchedule:
    """One schedule. REST twin: GET .../schedules/{id}."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    row = await run_schedule_service.get_schedule_by_id(ctx.db, str(schedule_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found()
    return RunSchedule.from_row(row)
