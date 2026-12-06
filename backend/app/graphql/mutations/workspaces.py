"""Workspace mutations (PR 7).

Same service functions, same workspace checks, same roles as the
REST twins: any signed-in user creates; update needs admin or
owner, delete needs owner. Delete returns a payload with the
workspace plus a success flag, because REST answers 204 there and
the client still needs to confirm the write without a refetch.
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
from app.graphql.mutations.inputs import (
    WorkspaceCreateInput,
    WorkspaceUpdateInput,
)
from app.graphql.types.workspace import Workspace
from app.schemas.workspace import WorkspaceCreate, WorkspaceUpdate
from app.services import workspace_service


@strawberry.type
class DeleteWorkspacePayload:
    """Delete result: the workspace as it was, plus a success flag."""

    success: bool
    workspace: Workspace


async def resolve_create_workspace(
    info: Info[GraphQLContext, None], input: WorkspaceCreateInput
) -> Workspace:
    """Create a workspace. REST twin: POST /api/v1/workspaces."""
    ctx = info.context
    require_signed_in(ctx)
    workspace_in = build_input(WorkspaceCreate, set_fields(input))
    try:
        row = await workspace_service.create_workspace(
            ctx.db, workspace_in, ctx.user
        )
    except workspace_service.WorkspaceError as exc:
        raise map_service_error(exc)
    row = dict(row)
    row["member_count"] = 1
    return Workspace.from_row(row)


async def resolve_update_workspace(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: WorkspaceUpdateInput,
) -> Workspace:
    """Update a workspace. REST twin: PATCH /workspaces/{id} (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    workspace_in = build_input(WorkspaceUpdate, set_fields(input))
    row = await workspace_service.update_workspace(
        ctx.db, workspace, workspace_in
    )
    row = dict(row)
    row["member_count"] = await workspace_service.get_member_count(
        ctx.db, str(row["id"])
    )
    return Workspace.from_row(row)


async def resolve_delete_workspace(
    info: Info[GraphQLContext, None], workspace_id: str
) -> DeleteWorkspacePayload:
    """Delete a workspace. REST twin: DELETE /workspaces/{id} (Owner)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "owner")
    row = dict(workspace)
    row["member_count"] = await workspace_service.get_member_count(
        ctx.db, str(row["id"])
    )
    await workspace_service.delete_workspace(ctx.db, workspace)
    return DeleteWorkspacePayload(success=True, workspace=Workspace.from_row(row))
