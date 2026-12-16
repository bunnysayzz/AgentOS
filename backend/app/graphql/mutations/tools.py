"""Tool mutations (PR 7).

Same service functions, same workspace checks, same roles as the
REST twins: create and edit are admin-only, delete and execute
are member or above. Delete returns a payload with the tool plus
a success flag, because REST answers 204 there. Execute runs the
tool, so it is a mutation with side effects, and it follows the
REST execute endpoint step for step: the tool resolves through the
one registry, args validated against the schema first, then through
the tool runner's retry and circuit breaker.
"""

import time

import strawberry
from strawberry.scalars import JSON
from strawberry.types import Info

from app.core.db import new_id
from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    _bad_input,
    _not_found,
    build_input,
    map_service_error,
    require_signed_in,
    set_fields,
)
from app.graphql.mutations.inputs import ToolCreateInput, ToolUpdateInput
from app.graphql.types.tool import Tool, ToolExecuteResult
from app.schemas.tool import ToolCreate, ToolUpdate
from app.services import agent_runtime, guardrails, tool_registry, tool_service


@strawberry.type
class DeleteToolPayload:
    """Delete result: the tool as it was, plus a success flag."""

    success: bool
    tool: Tool


async def _tool_in_workspace(
    ctx: GraphQLContext, workspace: dict, tool_id: str
) -> dict:
    """Load a tool that belongs to this workspace, or 404.

    Global tools (no workspace) cannot be edited through a
    workspace-scoped mutation: REST only lets a superuser touch
    those.
    """
    row = await tool_service.get_tool_by_id(ctx.db, str(tool_id))
    if row is None or row.get("deleted_at"):
        raise _not_found("Tool not found")
    if str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Tool not found")
    return row


async def resolve_create_tool(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: ToolCreateInput,
) -> Tool:
    """Create a tool. REST twin: POST /workspaces/{id}/tools (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    tool_in = build_input(ToolCreate, set_fields(input))
    try:
        row = await tool_service.create_tool(
            ctx.db, tool_in, workspace_id=str(workspace["id"]),
            server_managed=False,
        )
    except tool_service.ToolError as exc:
        raise map_service_error(exc)
    return Tool.from_row(row)


async def resolve_update_tool(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    tool_id: str,
    input: ToolUpdateInput,
) -> Tool:
    """Update a tool. REST twin: PATCH /tools/{id} (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    row = await _tool_in_workspace(ctx, workspace, tool_id)
    tool_in = build_input(ToolUpdate, set_fields(input))
    try:
        row = await tool_service.update_tool(ctx.db, row, tool_in, server_managed=False)
    except tool_service.ToolError as exc:
        raise map_service_error(exc)
    return Tool.from_row(row)


async def resolve_delete_tool(
    info: Info[GraphQLContext, None], workspace_id: str, tool_id: str
) -> DeleteToolPayload:
    """Delete a tool. REST twin: DELETE /tools/{id}."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    row = await _tool_in_workspace(ctx, workspace, tool_id)
    await tool_service.delete_tool(ctx.db, row)
    return DeleteToolPayload(success=True, tool=Tool.from_row(row))


async def resolve_execute_tool(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    tool_id: str,
    args: JSON | None = None,
) -> ToolExecuteResult:
    """Execute one tool directly. REST twin: POST .../tools/{id}/execute."""
    from app.services.execution_engine import run_tool

    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    tool = await tool_registry.resolve_tool(ctx.db, str(workspace["id"]), tool_id)
    if tool is None:
        raise _not_found("Tool not found")
    # Same gate as REST/MCP direct execute: destructive tools need
    # an agent run where the approval gate can ask first.
    needs, reason = guardrails.requires_approval(tool, None)
    if needs:
        from app.graphql.mutations.common import _forbidden

        raise _forbidden(
            f"Tool '{tool.get('slug') or tool.get('name')}' is destructive "
            f"({reason}) and needs approval. Run it through an agent instead."
        )
    problems = agent_runtime.validate_tool_args(tool, args or {})
    if problems:
        raise _bad_input("Invalid tool arguments: " + "; ".join(problems))
    execution_id = new_id()
    started = time.monotonic()
    result, attempts = await run_tool(
        ctx.db,
        tool,
        params=args or {},
        execution_id=execution_id,
        user_id=str(ctx.user.get("id") or ""),
        workspace_id=str(workspace["id"]),
    )
    return ToolExecuteResult(
        tool_id=strawberry.ID(str(tool.get("id"))),
        ok=bool(result.get("ok")),
        result=result,
        duration_ms=int((time.monotonic() - started) * 1000),
        attempts=attempts,
        cost_usd=0.0,
        execution_id=strawberry.ID(execution_id),
    )
