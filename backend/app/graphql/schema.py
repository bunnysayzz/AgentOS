"""GraphQL schema for AgentOS.

PR 4 adds the dashboard reads on top of PR 3: ``DashboardStats`` and
``WorkspaceStats`` types with the ``dashboardStats`` and
``workspaceStats`` queries, and the frontend Dashboard migration.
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
    resolve_agents,
    resolve_dashboard_stats,
    resolve_workspace,
    resolve_workspace_stats,
    resolve_workspaces,
)
from app.graphql.types.agent import Agent
from app.graphql.types.common import parse_datetime as _as_datetime
from app.graphql.types.dashboard import DashboardStats, WorkspaceStats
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
