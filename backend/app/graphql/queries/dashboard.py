"""Dashboard queries (PR 4).

Each resolver calls the same service function its REST twin calls.
``dashboardStats`` mirrors ``GET /api/v1/dashboard/stats`` exactly,
including the one thing that endpoint deliberately does not do: it
takes no workspace dependency, because the service itself scopes to
the caller's own workspaces plus the public demo workspace and falls
back to the default workspace for a stale selection. Putting a
``require_workspace`` check here would turn that heal into a
FORBIDDEN error on the Dashboard. ``workspaceStats`` mirrors
``GET /api/v1/workspaces/{id}/stats`` and goes through
``require_workspace`` with ``read`` access, exactly as REST's
``workspace_access(allow_demo_read=True)``. No business logic in resolvers.
"""

from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.types.dashboard import DashboardStats, WorkspaceStats
from app.services import dashboard_service, workspace_service


async def resolve_dashboard_stats(
    info: Info[GraphQLContext, None],
    workspace_id: str | None = None,
    days: int = 30,
) -> DashboardStats:
    """Aggregate dashboard numbers. REST twin: GET /api/v1/dashboard/stats."""
    ctx = info.context
    # Mirror the REST query validation (days 1..365). An explicit 0
    # clamps to 1, it must not fall through to the 30 default: only a
    # missing value (None) means "not passed".
    days = max(1, min(365, days if days is not None else 30))
    payload = await dashboard_service.get_dashboard_stats(
        ctx.db,
        user=ctx.user,
        workspace_id=str(workspace_id) if workspace_id else None,
        days=days,
    )
    return DashboardStats.from_dict(payload)


async def resolve_workspace_stats(
    info: Info[GraphQLContext, None], workspace_id: str
) -> WorkspaceStats:
    """Resource counts for one workspace.

    REST twin: GET /api/v1/workspaces/{id}/stats.
    """
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    counts = await dashboard_service.get_workspace_resource_counts(
        ctx.db, str(workspace["id"])
    )
    counts["member_count"] = await workspace_service.get_member_count(
        ctx.db, str(workspace["id"])
    )
    return WorkspaceStats.from_dict(counts)
