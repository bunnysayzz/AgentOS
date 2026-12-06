"""GraphQL schema for AgentOS.

PR 5 adds the runs and telemetry reads on top of PR 4: ``Run``,
``RunStep`` and ``ExecutionTrace`` types with the ``agentRuns``,
``agentRun``, ``orchestratorRuns``, ``orchestratorRun``,
``teamRuns``, ``teamRun`` and ``executionTrace`` queries, plus
``TelemetryEvent``, ``AuditLog`` and ``TelemetryStats`` with the
``telemetryEvents``, ``telemetryStats`` and ``auditLogs`` queries.
No business logic lives in resolvers: they call the same services
REST calls.
"""

from datetime import datetime, timezone

import strawberry
from strawberry.extensions import DisableIntrospection
from strawberry.schema.config import StrawberryConfig
from strawberry.types import Info

from app.core.config import settings
from app.graphql.context import GraphQLContext
from app.graphql.queries import (
    resolve_agent,
    resolve_agent_run,
    resolve_agent_runs,
    resolve_agents,
    resolve_audit_logs,
    resolve_dashboard_stats,
    resolve_execution_trace,
    resolve_orchestrator_run,
    resolve_orchestrator_runs,
    resolve_team_run,
    resolve_team_runs,
    resolve_telemetry_events,
    resolve_telemetry_stats,
    resolve_workspace,
    resolve_workspace_stats,
    resolve_workspaces,
)
from app.graphql.types.agent import Agent
from app.graphql.types.common import parse_datetime as _as_datetime
from app.graphql.types.dashboard import DashboardStats, WorkspaceStats
from app.graphql.types.run import ExecutionTrace, Run, RunConnection
from app.graphql.types.telemetry import (
    AuditAction,
    AuditLogConnection,
    EventSeverity,
    TelemetryEventConnection,
    TelemetryStats,
)
from app.graphql.types.workspace import AgentConnection, Workspace, WorkspaceConnection


@strawberry.type
class User:
    """The current user, mirroring ``schemas/user.py`` UserResponse.

    No password fields anywhere: the hash, the TOTP secret and the
    backup codes are stripped by ``auth_service.normalize_user``
    before a user dict ever reaches a schema.
    """

    id: str
    email: str
    username: str
    full_name: str | None
    is_active: bool
    is_superuser: bool
    is_verified: bool
    totp_enabled: bool
    avatar_url: str | None
    last_login_at: datetime | None
    created_at: datetime
    updated_at: datetime | None


def _user_from_dict(user: dict) -> User:
    created_at = _as_datetime(user.get("created_at"))
    return User(
        id=str(user.get("id") or ""),
        email=str(user.get("email") or ""),
        username=str(user.get("username") or ""),
        full_name=user.get("full_name"),
        is_active=bool(user.get("is_active", False)),
        is_superuser=bool(user.get("is_superuser", False)),
        is_verified=bool(user.get("is_verified", False)),
        totp_enabled=bool(user.get("totp_enabled", False)),
        avatar_url=user.get("avatar_url"),
        last_login_at=_as_datetime(user.get("last_login_at")),
        created_at=created_at or datetime.now(timezone.utc),
        updated_at=_as_datetime(user.get("updated_at")),
    )


@strawberry.type
class Query:
    @strawberry.field
    def ping(self) -> str:
        return "pong"

    @strawberry.field
    def viewer(self, info: Info[GraphQLContext, None]) -> User:
        """The current user: signed-in user, local user, or guest.

        The context user is never None, so this always resolves.
        Guests get the synthetic guest user (id ``guest``).
        """
        return _user_from_dict(info.context.user)

    @strawberry.field
    async def workspaces(
        self,
        info: Info[GraphQLContext, None],
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> WorkspaceConnection:
        """Own workspaces only. REST twin: GET /api/v1/workspaces."""
        return await resolve_workspaces(
            info, first=first, after=after, last=last, before=before
        )

    @strawberry.field
    async def workspace(
        self, info: Info[GraphQLContext, None], id: strawberry.ID
    ) -> Workspace:
        """One workspace. REST twin: GET /api/v1/workspaces/{id}."""
        return await resolve_workspace(info, str(id))

    @strawberry.field
    async def agents(
        self,
        info: Info[GraphQLContext, None],
        workspace_id: strawberry.ID,
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> AgentConnection:
        """Agents in a workspace. REST twin: GET /workspaces/{id}/agents."""
        return await resolve_agents(
            info,
            str(workspace_id),
            first=first,
            after=after,
            last=last,
            before=before,
        )

    @strawberry.field
    async def agent(
        self,
        info: Info[GraphQLContext, None],
        workspace_id: strawberry.ID,
        id: strawberry.ID,
    ) -> Agent:
        """One agent. REST twin: GET /workspaces/{id}/agents/{aid}."""
        return await resolve_agent(info, str(workspace_id), str(id))

    @strawberry.field
    async def dashboard_stats(
        self,
        info: Info[GraphQLContext, None],
        workspace_id: strawberry.ID | None = None,
        days: int = 30,
    ) -> DashboardStats:
        """Aggregate dashboard numbers. REST twin: GET /api/v1/dashboard/stats."""
        return await resolve_dashboard_stats(
            info,
            str(workspace_id) if workspace_id else None,
            days=days,
        )

    @strawberry.field
    async def workspace_stats(
        self, info: Info[GraphQLContext, None], workspace_id: strawberry.ID
    ) -> WorkspaceStats:
        """Resource counts for one workspace. REST twin: GET /workspaces/{id}/stats."""
        return await resolve_workspace_stats(info, str(workspace_id))

    @strawberry.field
    async def agent_runs(
        self,
        info: Info[GraphQLContext, None],
        workspace_id: strawberry.ID,
        agent_id: strawberry.ID,
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> RunConnection:
        """Runs for an agent. REST twin: GET /workspaces/{id}/agents/{aid}/runs."""
        return await resolve_agent_runs(
            info,
            str(workspace_id),
            str(agent_id),
            first=first,
            after=after,
            last=last,
            before=before,
        )

    @strawberry.field
    async def agent_run(
        self,
        info: Info[GraphQLContext, None],
        workspace_id: strawberry.ID,
        agent_id: strawberry.ID,
        run_id: strawberry.ID,
    ) -> Run:
        """One agent run, with trace steps. REST twin: GET .../runs/{rid}."""
        return await resolve_agent_run(
            info, str(workspace_id), str(agent_id), str(run_id)
        )

    @strawberry.field
    async def orchestrator_runs(
        self,
        info: Info[GraphQLContext, None],
        workspace_id: strawberry.ID,
        orchestrator_id: strawberry.ID,
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> RunConnection:
        """Parent runs for an orchestrator. REST twin: GET .../orchestrators/{oid}/runs."""
        return await resolve_orchestrator_runs(
            info,
            str(workspace_id),
            str(orchestrator_id),
            first=first,
            after=after,
            last=last,
            before=before,
        )

    @strawberry.field
    async def orchestrator_run(
        self,
        info: Info[GraphQLContext, None],
        workspace_id: strawberry.ID,
        orchestrator_id: strawberry.ID,
        run_id: strawberry.ID,
    ) -> Run:
        """One orchestrator parent run. REST twin: GET .../runs/{rid}."""
        return await resolve_orchestrator_run(
            info, str(workspace_id), str(orchestrator_id), str(run_id)
        )

    @strawberry.field
    async def team_runs(
        self,
        info: Info[GraphQLContext, None],
        workspace_id: strawberry.ID,
        team_id: strawberry.ID,
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> RunConnection:
        """Parent runs for a team. REST twin: GET .../teams/{tid}/runs."""
        return await resolve_team_runs(
            info,
            str(workspace_id),
            str(team_id),
            first=first,
            after=after,
            last=last,
            before=before,
        )

    @strawberry.field
    async def team_run(
        self,
        info: Info[GraphQLContext, None],
        workspace_id: strawberry.ID,
        team_id: strawberry.ID,
        run_id: strawberry.ID,
    ) -> Run:
        """One team parent run. REST twin: GET .../runs/{rid}."""
        return await resolve_team_run(
            info, str(workspace_id), str(team_id), str(run_id)
        )

    @strawberry.field
    async def telemetry_events(
        self,
        info: Info[GraphQLContext, None],
        workspace_id: strawberry.ID,
        event_type: str | None = None,
        severity: EventSeverity | None = None,
        execution_id: strawberry.ID | None = None,
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> TelemetryEventConnection:
        """Telemetry events. REST twin: GET /workspaces/{id}/events."""
        return await resolve_telemetry_events(
            info,
            str(workspace_id),
            event_type=event_type,
            severity=severity,
            execution_id=str(execution_id) if execution_id else None,
            first=first,
            after=after,
            last=last,
            before=before,
        )

    @strawberry.field
    async def telemetry_stats(
        self,
        info: Info[GraphQLContext, None],
        workspace_id: strawberry.ID,
        days: int = 7,
    ) -> TelemetryStats:
        """Workspace telemetry totals. REST twin: GET .../events/stats."""
        return await resolve_telemetry_stats(info, str(workspace_id), days=days)

    @strawberry.field
    async def audit_logs(
        self,
        info: Info[GraphQLContext, None],
        workspace_id: strawberry.ID,
        action: AuditAction | None = None,
        resource_type: str | None = None,
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> AuditLogConnection:
        """Audit logs. REST twin: GET /workspaces/{id}/audit-logs."""
        return await resolve_audit_logs(
            info,
            str(workspace_id),
            action=action,
            resource_type=resource_type,
            first=first,
            after=after,
            last=last,
            before=before,
        )

    @strawberry.field
    async def execution_trace(
        self, info: Info[GraphQLContext, None], execution_id: strawberry.ID
    ) -> ExecutionTrace:
        """One trace for a run or a workflow execution.

        REST twin: GET .../executions/{eid}/trace.
        """
        return await resolve_execution_trace(info, str(execution_id))


def _build_schema() -> strawberry.Schema:
    # Introspection is blocked in production with Strawberry's own
    # DisableIntrospection extension (graphql-core's
    # NoSchemaIntrospectionCustomRule underneath). In DEBUG the
    # extension is off, so GraphiQL can introspect locally.
    extensions = [] if settings.DEBUG else [DisableIntrospection]
    return strawberry.Schema(
        query=Query,
        config=StrawberryConfig(auto_camel_case=True, relay_max_results=100),
        extensions=extensions,
    )


schema = _build_schema()
