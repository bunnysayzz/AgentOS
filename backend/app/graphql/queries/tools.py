"""Tool queries (PR 6).

Each resolver calls the same service function its REST twin calls,
with the same workspace check through ``require_workspace`` from
``context.py``. No business logic lives in resolvers. The circuit
breaker state on the list is filled in per row, exactly as the
REST list does it. ``mcpTools`` builds the same ``MCPToolSummary``
shape the REST endpoint builds, from the same service call.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection, fetch_all
from app.graphql.types.tool import (
    McpTool,
    McpToolConnection,
    Tool,
    ToolConnection,
    ToolExecution,
    ToolExecutionConnection,
)
from app.services import circuit_breaker, custom_mcp_service, tool_service


def _not_found(detail: str = "Tool not found") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


async def _fill_circuit_breakers(rows: list[dict]) -> None:
    for row in rows:
        row["circuit_breaker"] = circuit_breaker.breaker_state(
            str(row.get("id"))
        )


async def resolve_tools(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
    include_inactive: bool | None = None,
) -> ToolConnection:
    """Tools in a workspace (own plus public). REST twin: GET .../tools."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    rows, total = await fetch_all(
        lambda page, page_size: tool_service.list_workspace_tools(
            ctx.db, str(workspace["id"]), page=page, page_size=page_size,
            include_inactive=bool(include_inactive),
        )
    )
    await _fill_circuit_breakers(rows)
    return build_connection(
        ToolConnection,
        [Tool.from_row(row) for row in rows],
        total,
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_tool(
    info: Info[GraphQLContext, None], workspace_id: str, tool_id: str
) -> Tool:
    """One tool. REST twin: GET /tools/{id}.

    The workspace must be readable, and the tool must belong to it
    or be public, exactly as REST's workspace-scoped checks allow.
    """
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    row = await tool_service.get_tool_by_id(ctx.db, str(tool_id))
    if row is None or row.get("deleted_at"):
        raise _not_found()
    if row.get("is_public"):
        return Tool.from_row(row)
    if str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found()
    return Tool.from_row(row)


async def resolve_tool_executions(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    tool_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> ToolExecutionConnection:
    """Executions for a tool. REST twin: GET /tools/{id}/executions."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    row = await tool_service.get_tool_by_id(ctx.db, str(tool_id))
    if row is None or row.get("deleted_at"):
        raise _not_found()
    if not row.get("is_public") and str(
        row.get("workspace_id") or ""
    ) != str(workspace["id"]):
        raise _not_found()
    rows, total = await fetch_all(
        lambda page, page_size: tool_service.list_tool_executions(
            ctx.db, str(row["id"]), page=page, page_size=page_size
        )
    )
    return build_connection(
        ToolExecutionConnection,
        [ToolExecution.from_row(execution, redact_content=ctx.is_guest) for execution in rows],
        total,
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_public_tools(
    info: Info[GraphQLContext, None],
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
    include_inactive: bool | None = None,
) -> ToolConnection:
    """Public tools. REST twin: GET /tools/public.

    Public to everyone, guests included, exactly as REST.
    ``include_inactive`` matches the workspace tools list so the
    "Show disabled" toggle can surface a disabled public tool.
    """
    ctx = info.context
    rows, total = await fetch_all(
        lambda page, page_size: tool_service.list_public_tools(
            ctx.db, page=page, page_size=page_size,
            include_inactive=bool(include_inactive),
        )
    )
    return build_connection(
        ToolConnection,
        [Tool.from_row(row) for row in rows],
        total,
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_mcp_tools(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> McpToolConnection:
    """Tools from the workspace's enabled custom MCP servers.

    REST twin: GET .../mcp-tools. Only servers that listed tools
    successfully appear, exactly as REST builds the list.
    """
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    servers = await custom_mcp_service.list_custom_mcp_servers(
        ctx.db, str(workspace["id"]), include_instance=True
    )
    server_names = {
        str(s.get("id")): s.get("name") or "MCP server" for s in servers
    }
    mcp_tools, _unavailable = await custom_mcp_service.list_enabled_mcp_tools(
        ctx.db, str(workspace["id"])
    )
    rows = [
        {
            "id": str(t.get("id")),
            "slug": str(t.get("slug") or ""),
            "name": str(t.get("name") or ""),
            "description": str(t.get("description") or ""),
            "tool_type": "mcp",
            "server_id": str((t.get("parameters") or {}).get("mcp_server_id") or ""),
            "server_name": server_names.get(
                str((t.get("parameters") or {}).get("mcp_server_id") or ""),
                "MCP server",
            ),
            "schema_definition": (t.get("schema_definition") or {}).get("parameters")
            or (t.get("schema_definition") or {}),
        }
        for t in mcp_tools
    ]
    return build_connection(
        McpToolConnection,
        [McpTool.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )
