"""Agent mutations (PR 7).

Same service functions, same workspace checks, same roles as the
REST twins: member or above for create, update, delete, publish
and unpublish. Delete returns a payload with the agent plus a
success flag, and the names of the workflows left with nodes bound
to the deleted agent (REST twin returns the same list with ids).
"""

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    _not_found,
    build_input,
    map_service_error,
    require_signed_in,
    set_fields,
)
from app.graphql.mutations.inputs import AgentCreateInput, AgentUpdateInput
from app.graphql.types.agent import Agent
from app.schemas.agent import AgentCreate, AgentUpdate
from app.services import agent_service


@strawberry.type
class DeleteAgentPayload:
    """Delete result: the agent as it was, plus a success flag."""

    success: bool
    agent: Agent
    # Names of the workflows left with nodes bound to this agent.
    # Empty when nothing references it.
    affected_workflows: list[str] = strawberry.field(default_factory=list)


async def _agent_in_workspace(
    ctx: GraphQLContext, workspace: dict, agent_id: str
) -> dict:
    """Load an agent that belongs to this workspace, or 404.

    An agent that lives in another workspace 404s here, exactly as
    REST's ``get_agent_or_404`` answers when the workspace ids do
    not match.
    """
    row = await agent_service.get_agent_by_id(ctx.db, str(agent_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Agent not found")
    return row


async def _with_warnings(ctx: GraphQLContext, workspace: dict, row: dict) -> Agent:
    """Fill the provider warnings, exactly as REST does on create/update."""
    row = dict(row)
    row["warnings"] = await agent_service.agent_provider_warnings(
        ctx.db, row.get("model_provider"), str(workspace["id"])
    )
    return Agent.from_row(row)


async def resolve_create_agent(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: AgentCreateInput,
) -> Agent:
    """Create an agent. REST twin: POST /workspaces/{id}/agents."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    agent_in = build_input(AgentCreate, set_fields(input))
    try:
        row = await agent_service.create_agent(
            ctx.db, str(workspace["id"]), agent_in
        )
    except agent_service.AgentError as exc:
        raise map_service_error(exc)
    return await _with_warnings(ctx, workspace, row)


async def resolve_update_agent(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    agent_id: str,
    input: AgentUpdateInput,
) -> Agent:
    """Update an agent. REST twin: PATCH .../agents/{aid}."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _agent_in_workspace(ctx, workspace, agent_id)
    agent_in = build_input(AgentUpdate, set_fields(input))
    try:
        row = await agent_service.update_agent(ctx.db, row, agent_in)
    except agent_service.AgentError as exc:
        raise map_service_error(exc)
    return await _with_warnings(ctx, workspace, row)


async def resolve_delete_agent(
    info: Info[GraphQLContext, None], workspace_id: str, agent_id: str
) -> DeleteAgentPayload:
    """Delete an agent. REST twin: DELETE .../agents/{aid}."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _agent_in_workspace(ctx, workspace, agent_id)
    affected = await agent_service.delete_agent(ctx.db, row)
    return DeleteAgentPayload(
        success=True,
        agent=Agent.from_row(row),
        affected_workflows=[str(w.get("name") or "") for w in affected],
    )


async def resolve_publish_agent(
    info: Info[GraphQLContext, None], workspace_id: str, agent_id: str
) -> Agent:
    """Publish an agent to the gallery. REST twin: POST .../agents/{aid}/publish."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _agent_in_workspace(ctx, workspace, agent_id)
    try:
        row = await agent_service.set_published(ctx.db, row, True)
    except agent_service.AgentError as exc:
        raise map_service_error(exc)
    return Agent.from_row(row)


async def resolve_unpublish_agent(
    info: Info[GraphQLContext, None], workspace_id: str, agent_id: str
) -> Agent:
    """Remove an agent from the gallery. REST twin: DELETE .../agents/{aid}/publish."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _agent_in_workspace(ctx, workspace, agent_id)
    row = await agent_service.set_published(ctx.db, row, False)
    return Agent.from_row(row)
