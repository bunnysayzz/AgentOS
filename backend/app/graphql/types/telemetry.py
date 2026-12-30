"""Telemetry and audit log GraphQL types (PR 5).

``TelemetryEvent`` and ``AuditLog`` mirror
``schemas/telemetry.py`` ``TelemetryEventResponse`` and
``AuditLogResponse`` field for field. ``attributes`` and ``details``
are JSON scalars, and ``AuditLog.userId`` stays a string: local mode
audit rows carry the synthetic id ``"local-user"``.

The enums come from the same Python enums REST uses
(``models/telemetry.py``). The event row also carries an
``execution_id`` that links the event to its run; it is kept as a
private attribute (never exposed in the schema) so the ``run`` field
can resolve through the loader.
"""

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Annotated

if TYPE_CHECKING:
    from app.graphql.types.run import Run

import strawberry
from strawberry.scalars import JSON
from strawberry.types import Info

from app.core.enums import AuditAction as AuditActionModel
from app.core.enums import EventSeverity as EventSeverityModel
from app.graphql.context import GraphQLContext
from app.graphql.pagination import CountedConnection
from app.graphql.types.common import parse_datetime

EventSeverity = strawberry.enum(EventSeverityModel)
AuditAction = strawberry.enum(AuditActionModel)


@strawberry.type
class TelemetryEvent:
    """One telemetry event in a workspace."""

    id: strawberry.ID
    event_name: str
    event_type: str
    severity: EventSeverity
    attributes: JSON | None
    duration_ms: int | None
    error_message: str | None
    cost_usd: float | None
    trace_id: str | None
    created_at: datetime

    # Link to the run this event was recorded against. Private: the
    # REST response model does not expose it, but the ``run`` field
    # needs it to load through ``run_by_id``.
    execution_id: strawberry.Private[str | None] = None
    workspace_id: strawberry.Private[str | None] = None

    @staticmethod
    def _severity(value) -> EventSeverityModel:
        try:
            return EventSeverityModel(str(value or "info"))
        except ValueError:
            return EventSeverityModel.INFO

    @staticmethod
    def from_row(row: dict, redact_content: bool = False) -> "TelemetryEvent":
        """Build a TelemetryEvent from a service row, as REST does."""
        return TelemetryEvent(
            id=strawberry.ID(str(row.get("id") or "")),
            event_name=str(row.get("event_name") or ""),
            event_type=str(row.get("event_type") or ""),
            severity=TelemetryEvent._severity(row.get("severity")),
            attributes=None if redact_content else row.get("attributes"),
            duration_ms=row.get("duration_ms"),
            error_message=None if redact_content else row.get("error_message"),
            cost_usd=row.get("cost_usd"),
            trace_id=row.get("trace_id"),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
            execution_id=str(row.get("execution_id"))
            if row.get("execution_id")
            else None,
            workspace_id=str(row.get("workspace_id"))
            if row.get("workspace_id")
            else None,
        )

    @strawberry.field
    async def run(
        self, info: Info[GraphQLContext, None]
    ) -> Annotated["Run", strawberry.lazy("app.graphql.types.run")] | None:
        """The run this event was recorded against, if it is a run id.

        Events recorded against a workflow execution id resolve to
        null here: the id is not a run. The loader returns null for
        missing or unreadable rows, never an error.
        """
        if self.execution_id is None:
            return None
        ctx = info.context
        row = await ctx.loaders.run_by_id.load(str(self.execution_id))
        if row is None:
            return None
        from app.graphql.types.run import Run

        return Run.from_row(row, redact_content=ctx.is_guest)


TelemetryEventConnection = CountedConnection[TelemetryEvent]


@strawberry.type
class AuditLog:
    """One audit log entry in a workspace."""

    id: strawberry.ID
    workspace_id: strawberry.ID | None
    user_id: str | None
    action: AuditAction
    resource_type: str
    resource_id: str | None
    details: JSON | None
    ip_address: str | None
    created_at: datetime

    @staticmethod
    def _action(value) -> AuditActionModel:
        try:
            return AuditActionModel(str(value or "read"))
        except ValueError:
            return AuditActionModel.READ

    @staticmethod
    def from_row(row: dict, redact_content: bool = False) -> "AuditLog":
        """Build an AuditLog from a service row, as REST does."""
        return AuditLog(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id")))
            if row.get("workspace_id")
            else None,
            user_id=None if redact_content else (
                str(row.get("user_id")) if row.get("user_id") else None
            ),
            action=AuditLog._action(row.get("action")),
            resource_type=str(row.get("resource_type") or ""),
            resource_id=row.get("resource_id"),
            details=None if redact_content else row.get("details"),
            ip_address=None if redact_content else row.get("ip_address"),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
        )


AuditLogConnection = CountedConnection[AuditLog]


@strawberry.type
class TelemetryStats:
    """Workspace telemetry totals for a window.

    Mirrors the dict ``telemetry_service.get_workspace_stats``
    returns for ``GET .../events/stats``. Cost is the LLM-call ledger
    sum; the event-only sum is kept separately.
    """

    period_days: int
    total_events: int
    errors: int
    total_cost_usd: float
    telemetry_event_cost_usd: float
    avg_duration_ms: float
    events_by_type: JSON | None
    audit_by_action: JSON | None
    llm_calls: int
    total_tokens: int
    llm_cost_usd: float
    agent_runs: int

    @staticmethod
    def from_dict(row: dict) -> "TelemetryStats":
        return TelemetryStats(
            period_days=int(row.get("period_days") or 0),
            total_events=int(row.get("total_events") or 0),
            errors=int(row.get("errors") or 0),
            total_cost_usd=float(row.get("total_cost_usd") or 0.0),
            telemetry_event_cost_usd=float(
                row.get("telemetry_event_cost_usd") or 0.0
            ),
            avg_duration_ms=float(row.get("avg_duration_ms") or 0.0),
            events_by_type=row.get("events_by_type"),
            audit_by_action=row.get("audit_by_action"),
            llm_calls=int(row.get("llm_calls") or 0),
            total_tokens=int(row.get("total_tokens") or 0),
            llm_cost_usd=float(row.get("llm_cost_usd") or 0.0),
            agent_runs=int(row.get("agent_runs") or 0),
        )
