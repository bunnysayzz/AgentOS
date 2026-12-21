"""Telemetry queries (PR 5).

Each resolver calls the same service function its REST twin calls,
with the same workspace check through ``require_workspace`` from
``context.py``. No business logic lives in resolvers. The filters
mirror the REST query params one for one: ``event_type``,
``severity`` and ``execution_id`` on events, ``action`` and
``resource_type`` on audit logs. Events and audit logs sort by
``created_at`` descending, which is the order the telemetry service
already uses for REST.
"""

from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection, fetch_all
from app.graphql.types.telemetry import (
    AuditAction,
    AuditLog,
    AuditLogConnection,
    EventSeverity,
    TelemetryEvent,
    TelemetryEventConnection,
    TelemetryStats,
)
from app.services import telemetry_service


async def resolve_telemetry_events(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    event_type: str | None = None,
    severity: EventSeverity | None = None,
    execution_id: str | None = None,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> TelemetryEventConnection:
    """Telemetry events, newest first. REST twin: GET .../events."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    rows, total = await fetch_all(
        lambda page, page_size: telemetry_service.list_events(
            ctx.db,
            workspace_id=str(workspace["id"]),
            event_type=event_type,
            severity=severity,
            execution_id=str(execution_id) if execution_id else None,
            limit=page_size,
            offset=(page - 1) * page_size,
        )
    )
    return build_connection(
        TelemetryEventConnection,
        [TelemetryEvent.from_row(row, redact_content=ctx.is_guest) for row in rows],
        total,
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_telemetry_stats(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    days: int = 7,
) -> TelemetryStats:
    """Workspace telemetry totals. REST twin: GET .../events/stats.

    ``days`` mirrors the REST validation (1..90): an out-of-range
    value clamps, it must not fall through to the default.
    """
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    days = max(1, min(90, days if days is not None else 7))
    stats = await telemetry_service.get_workspace_stats(
        ctx.db, str(workspace["id"]), days=days
    )
    return TelemetryStats.from_dict(stats)


async def resolve_audit_logs(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    action: AuditAction | None = None,
    resource_type: str | None = None,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> AuditLogConnection:
    """Audit logs, newest first. REST twin: GET .../audit-logs."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    rows, total = await fetch_all(
        lambda page, page_size: telemetry_service.list_audit_logs(
            ctx.db,
            workspace_id=str(workspace["id"]),
            action=action,
            resource_type=resource_type,
            limit=page_size,
            offset=(page - 1) * page_size,
        )
    )
    return build_connection(
        AuditLogConnection,
        [AuditLog.from_row(row, redact_content=ctx.is_guest) for row in rows],
        total,
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )
