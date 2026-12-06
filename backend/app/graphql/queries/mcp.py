"""MCP gateway and custom MCP server queries (PR 6).

Each resolver calls the same service function its REST twin calls.
No business logic lives in resolvers.

The cost scope rule (A-Z audit gap G1) is fixed at the REST layer
by ``api/mcp.py:_resolve_cost_scope`` and is mirrored here, not
reproduced: ``mcpCosts`` / ``mcpCalls`` need a signed-in user; a
``workspaceId`` narrows to that one workspace after a membership
check; without one the caller sees only their own workspaces and
superusers see the global total. Guests get UNAUTHENTICATED, and a
non-member asking for another workspace gets FORBIDDEN, never the
global numbers. The marketplace, gateway tools and model lists are
public on REST (no auth dependency), so they are public here too.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection
from app.graphql.types.catalog import (
    McpCall,
    McpCallConnection,
    McpCostByModel,
    McpCostByProvider,
    McpCostDashboard,
    McpCostSummary,
    McpMarketplaceItem,
    McpMarketplaceItemConnection,
    McpServer,
    McpServerConnection,
    McpToolInfo,
    McpToolInfoConnection,
    ModelInfo,
    ModelInfoConnection,
)
from app.models.mcp import LLMProvider
from app.services import custom_mcp_service, mcp_service, workspace_service


def _not_found(detail: str = "MCP server not found") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


def _forbidden(detail: str = "Access denied") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "FORBIDDEN"})


def _require_signed_in(ctx: GraphQLContext) -> None:
    """Guests cannot read costs or calls, exactly as REST 401s them."""
    if ctx.is_guest:
        raise GraphQLError(
            "Authentication required", extensions={"code": "UNAUTHENTICATED"}
        )


async def _resolve_cost_scope(
    ctx: GraphQLContext, workspace_id: str | None
) -> list[str] | None:
    """Workspace ids the caller may read costs for, or None for global.

    Mirrors ``api/mcp.py:_resolve_cost_scope`` exactly: one
    workspace after a membership check, or the caller's own
    workspaces, or the global list for superusers.
    """
    _require_signed_in(ctx)
    user_id = str(ctx.user.get("id") or "")
    if workspace_id is not None:
        membership = await workspace_service.get_workspace_membership(
            ctx.db, user_id, str(workspace_id)
        )
        if membership is None and not ctx.user.get("is_superuser"):
            raise _forbidden("Access denied to workspace")
        return [str(workspace_id)]
    if ctx.user.get("is_superuser"):
        return None
    return await workspace_service.get_user_workspace_ids(ctx.db, user_id)


async def resolve_mcp_servers(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> McpServerConnection:
    """Custom MCP servers for a workspace. REST twin: GET .../mcp-servers."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    rows = await custom_mcp_service.list_custom_mcp_servers(
        ctx.db, str(workspace["id"]), include_instance=True
    )
    return build_connection(
        McpServerConnection,
        [McpServer.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_instance_mcp_servers(
    info: Info[GraphQLContext, None],
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> McpServerConnection:
    """Instance-level MCP servers. REST twin: GET /mcp/servers.

    Superuser only, exactly as REST.
    """
    ctx = info.context
    if not ctx.user.get("is_superuser"):
        raise _forbidden("Superuser required")
    rows = await custom_mcp_service.list_instance_mcp_servers(ctx.db)
    return build_connection(
        McpServerConnection,
        [McpServer.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_mcp_server(
    info: Info[GraphQLContext, None], workspace_id: str, server_id: str
) -> McpServer:
    """One workspace MCP server. REST twin: GET .../mcp-servers/{id}."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    row = await custom_mcp_service.get_custom_mcp_server(ctx.db, str(server_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found()
    return McpServer.from_row(row)


async def resolve_mcp_marketplace(
    info: Info[GraphQLContext, None],
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> McpMarketplaceItemConnection:
    """Curated MCP servers. REST twin: GET /mcp/marketplace (public)."""
    ctx = info.context
    rows = mcp_service.list_marketplace(ctx.db)
    return build_connection(
        McpMarketplaceItemConnection,
        [McpMarketplaceItem.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_mcp_gateway_tools(
    info: Info[GraphQLContext, None],
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> McpToolInfoConnection:
    """Tools the AgentOS MCP server exposes, read live.

    REST twin: GET /mcp/tools (public).
    """
    from app.services.mcp_server import mcp

    tools = await mcp.list_tools()
    rows = [
        {"name": t.name, "description": t.description or ""} for t in tools
    ]
    return build_connection(
        McpToolInfoConnection,
        [McpToolInfo.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_mcp_models(
    info: Info[GraphQLContext, None],
    provider: str | None = None,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> ModelInfoConnection:
    """Available LLM models with pricing. REST twin: GET /mcp/models (public).

    Falls back to the hardcoded defaults when the registry is empty,
    exactly as the REST endpoint does.
    """
    ctx = info.context
    provider_enum = None
    if provider is not None:
        try:
            provider_enum = LLMProvider(str(provider))
        except ValueError:
            provider_enum = None
    rows = await mcp_service.get_available_models(ctx.db, provider=provider_enum)
    model_infos = []
    for m in rows:
        provider_value = getattr(m.provider, "value", m.provider)
        model_infos.append(
            ModelInfo(
                id=f"{provider_value}/{m.model_name}",
                provider=str(provider_value),
                model_name=str(m.model_name),
                capabilities=list(m.capabilities or []),
                input_price_per_1k=float(m.input_price_per_1k or 0.0),
                output_price_per_1k=float(m.output_price_per_1k or 0.0),
                context_window=int(m.context_window or 0),
                max_output_tokens=int(m.max_output_tokens or 0),
                is_active=bool(m.is_active),
                description=m.description,
            )
        )
    if not model_infos:
        for model_name, pricing in mcp_service.DEFAULT_MODEL_PRICING.items():
            provider_name = LLMProvider.OPENAI
            if model_name.startswith("claude"):
                provider_name = LLMProvider.ANTHROPIC
            elif model_name.startswith("gemini"):
                provider_name = LLMProvider.GOOGLE
            elif model_name.startswith("gpt-oss"):
                provider_name = LLMProvider.GROQ
            model_infos.append(
                ModelInfo(
                    id=f"{provider_name.value}/{model_name}",
                    provider=provider_name.value,
                    model_name=model_name,
                    capabilities=["chat", "function_calling", "streaming"],
                    input_price_per_1k=float(pricing["input"]),
                    output_price_per_1k=float(pricing["output"]),
                    context_window=int(pricing["context"]),
                    max_output_tokens=8192,
                    is_active=True,
                    description=None,
                )
            )
    return build_connection(
        ModelInfoConnection,
        model_infos,
        len(model_infos),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_mcp_costs(
    info: Info[GraphQLContext, None],
    workspace_id: str | None = None,
    days: int = 30,
) -> McpCostDashboard:
    """LLM cost dashboard. REST twin: GET /mcp/costs.

    Scoped by ``_resolve_cost_scope``: never global for a
    non-superuser, never another workspace's numbers.
    """
    ctx = info.context
    workspace_ids = await _resolve_cost_scope(ctx, workspace_id)
    summary = await mcp_service.get_cost_summary(
        ctx.db, workspace_ids=workspace_ids, days=days
    )
    by_provider = await mcp_service.get_cost_by_provider(
        ctx.db, workspace_ids=workspace_ids, days=days
    )
    by_model = await mcp_service.get_cost_by_model(
        ctx.db, workspace_ids=workspace_ids, days=days
    )
    return McpCostDashboard(
        summary=McpCostSummary.from_row(summary),
        by_provider=[McpCostByProvider.from_row(p) for p in by_provider],
        by_model=[McpCostByModel.from_row(m) for m in by_model],
    )


async def resolve_mcp_calls(
    info: Info[GraphQLContext, None],
    workspace_id: str | None = None,
    execution_id: str | None = None,
    limit: int = 50,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> McpCallConnection:
    """Recent LLM calls. REST twin: GET /mcp/calls.

    Same scoping as ``mcpCosts``: the caller's workspaces only,
    global only for superusers.
    """
    ctx = info.context
    workspace_ids = await _resolve_cost_scope(ctx, workspace_id)
    rows = await mcp_service.get_recent_calls(
        ctx.db,
        limit=limit,
        execution_id=execution_id,
        workspace_ids=workspace_ids,
    )
    return build_connection(
        McpCallConnection,
        [McpCall.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )
