"""Workspace queries (PR 3).

Each resolver calls the same service function its REST twin calls,
with the same workspace check through ``require_workspace`` from
``context.py``. No business logic lives in resolvers.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection, fetch_all
from app.graphql.types.workspace import Workspace, WorkspaceConnection
from app.services import workspace_service


def _forbidden(detail: str = "Access denied") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "FORBIDDEN"})


async def _workspace_role(ctx: GraphQLContext, workspace_id: str) -> str | None:
    """The caller's role in a workspace, as REST reports it."""
    membership = await workspace_service.get_workspace_membership(
        ctx.db, str(ctx.user.get("id") or ""), workspace_id
    )
    if membership is None:
        return None
    role = membership.get("role") if isinstance(membership, dict) else getattr(
        membership, "role", None
    )
    return getattr(role, "value", str(role)) if role is not None else None


async def resolve_workspaces(
    info: Info[GraphQLContext, None],
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> WorkspaceConnection:
    """Own workspaces only. REST twin: GET /api/v1/workspaces.

    Guests resolve nothing here: the guest surface is the demo
    workspace, gallery, and public prompts, and every other root
    field answers FORBIDDEN for a guest.
    """
    ctx = info.context
    if ctx.is_guest:
        raise _forbidden(
            "This workspace is not public. Sign in to access your workspaces."
        )
    rows, total = await fetch_all(
        lambda page, page_size: workspace_service.list_user_workspaces(
            ctx.db, ctx.user, page=page, page_size=page_size
        )
    )
    return build_connection(
        WorkspaceConnection,
        [Workspace.from_row(row) for row in rows],
        total,
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_workspace(
    info: Info[GraphQLContext, None], workspace_id: str
) -> Workspace:
    """One workspace. REST twin: GET /api/v1/workspaces/{id}.

    Membership or the demo carve-out, through ``require_workspace``
    with ``read`` access, exactly as REST's
    ``workspace_access(allow_demo_read=True)``.
    """
    ctx = info.context
    row = await require_workspace(ctx, str(workspace_id), "read")
    role = await _workspace_role(ctx, str(row["id"]))
    return Workspace.from_row(row, role=role)
