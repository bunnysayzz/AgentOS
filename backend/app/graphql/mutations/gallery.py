"""Gallery clone mutation (PR 8).

Same service function and same rule as the REST twin: any
signed-in user may clone a gallery agent into one of their own
workspaces. With no workspace given, the clone lands in the
user's default workspace ("Personal" if there is no other),
exactly as REST picks it. Cloning twice into the same
workspace returns the existing clone, not a duplicate.
"""

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    _not_found,
    require_signed_in,
)
from app.graphql.types.agent import Agent
from app.schemas.workspace import WorkspaceCreate
from app.services import agent_service, workspace_service


async def resolve_clone_gallery_agent(
    info: Info[GraphQLContext, None],
    id: str,
    workspace_id: str | None = None,
) -> Agent:
    """Clone a gallery agent into my workspace. REST twin: POST .../gallery/{id}/clone."""
    ctx = info.context
    require_signed_in(ctx)
    source = await agent_service.get_published_agent_by_id(ctx.db, str(id))
    if source is None:
        raise _not_found("Gallery agent not found")
    if workspace_id is not None:
        target = await require_workspace(ctx, str(workspace_id), "write")
    else:
        workspaces, _ = await workspace_service.list_user_workspaces(
            ctx.db, ctx.user
        )
        target = workspace_service.pick_default_workspace(workspaces)
        if target is None:
            target = await workspace_service.create_workspace(
                ctx.db,
                WorkspaceCreate(name="Personal"),
                ctx.user,
            )
    existing = next(
        (
            row
            for row in ctx.db.query(
                agent_service.AGENTS, "workspace_id", str(target["id"])
            )
            if str(row.get("cloned_from") or "") == str(id)
            and not row.get("deleted_at")
        ),
        None,
    )
    if existing is not None:
        return Agent.from_row(existing)
    row = await agent_service.clone_agent(ctx.db, source, str(target["id"]))
    return Agent.from_row(row)
