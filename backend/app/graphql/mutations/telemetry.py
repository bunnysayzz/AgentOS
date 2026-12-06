"""Telemetry mutation (PR 8).

Same service function and same check as the REST twin: any
workspace member may record an event, exactly as REST has it
(``get_workspace_or_404`` only), so this uses the strict
membership check, not the member floor the section 5 table
lists. GraphQL matches REST, and the table is wrong about
this one.
"""

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    build_input,
    map_service_error,
    require_signed_in,
    set_fields,
)
from app.graphql.mutations.inputs import TelemetryEventCreateInput
from app.graphql.types.telemetry import TelemetryEvent
from app.schemas.telemetry import TelemetryEventCreate
from app.services import telemetry_service


async def resolve_record_telemetry_event(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: TelemetryEventCreateInput,
    execution_id: str | None = None,
) -> TelemetryEvent:
    """Record a telemetry event. REST twin: POST .../telemetry/events."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    body = build_input(TelemetryEventCreate, set_fields(input))
    try:
        row = await telemetry_service.create_event(
            ctx.db,
            str(workspace["id"]),
            body,
            execution_id=execution_id,
            user_id=str(ctx.user.get("id") or ""),
        )
    except telemetry_service.TelemetryError as exc:
        raise map_service_error(exc)
    return TelemetryEvent.from_row(row)
