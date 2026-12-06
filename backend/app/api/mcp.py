"""MCP Gateway API routes - LLM chat, model registry, cost governance."""

import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse

from app.core.db import FirestoreDB
from app.core.database import get_db
from app.api.deps import get_current_active_user, require_superuser
from app.schemas.mcp import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    MCPToolInfo,
    ModelInfo,
    ModelListResponse,
    CostSummary,
    CostByProvider,
    CostByModel,
    CostDashboardResponse,
    MCPMarketplaceItem,
)
from app.models.mcp import LLMProvider
from app.services import mcp_service

router = APIRouter(tags=["MCP Gateway"])


# ─── Marketplace ────────────────────────────────────


@router.get("/mcp/marketplace", response_model=list[MCPMarketplaceItem])
async def mcp_marketplace(db: FirestoreDB = Depends(get_db)) -> list[dict]:
    """List curated MCP servers for one-click discovery.

    Data-driven: the ``mcp_marketplace`` collection is the source,
    seeded with the curated 10 on first read when empty.
    """
    return mcp_service.list_marketplace(db)


@router.post(
    "/mcp/marketplace",
    response_model=MCPMarketplaceItem,
    status_code=status.HTTP_201_CREATED,
)
async def add_mcp_marketplace_entry(
    item: MCPMarketplaceItem,
    db: FirestoreDB = Depends(get_db),
    _admin: dict = Depends(require_superuser),
):
    """Add a marketplace entry (superuser only)."""
    return mcp_service.add_marketplace_entry(db, item.model_dump())


@router.delete("/mcp/marketplace/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_mcp_marketplace_entry(
    entry_id: str,
    db: FirestoreDB = Depends(get_db),
    _admin: dict = Depends(require_superuser),
):
    """Delete a marketplace entry (superuser only)."""
    if not mcp_service.delete_marketplace_entry(db, entry_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Marketplace entry not found")
    return None


# ─── Server tools (live) ──────────────────────────────────


@router.get("/mcp/tools", response_model=list[MCPToolInfo])
async def list_mcp_tools():
    """List the tools the AgentOS MCP server exposes, read live from the
    server object - not a hardcoded list. If a tool is added or removed
    in app.services.mcp_server, this list changes with it on the next
    load, and the API Keys guide renders it without a code change."""
    from app.services.mcp_server import mcp

    tools = await mcp.list_tools()
    return [MCPToolInfo(name=t.name, description=t.description or "") for t in tools]


# ─── Chat/Completion ────────────────────────────────


@router.post("/mcp/chat/completions", response_model=ChatCompletionResponse)
async def chat_completions(
    request: ChatCompletionRequest,
    workspace_id: UUID | None = Query(None),
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """Send a chat completion request to an LLM model.

    Sign-in required: the old open path (no workspace, no user) let anyone
    spend the operator's provider key. Guests use the capped
    POST /demo/chat with a published demo agent instead.

    If workspace_id is provided, the call is scoped to that workspace
    and the user must have access.
    """
    # Verify workspace access if specified
    if workspace_id:
        if not current_user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required for workspace-scoped chat",
            )
        from app.services import workspace_service
        membership = await workspace_service.get_workspace_membership(
            db, current_user.id, workspace_id
        )
        if membership is None and not current_user.is_superuser:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied to workspace")

    try:
        # request.prompt_id / request.ab_test_id ride along on the request:
        # route_chat_completion uses them for A/B variant routing.
        response = await mcp_service.route_chat_completion(
            db=db,
            request=request,
            workspace_id=workspace_id,
        )
        return response
    except mcp_service.MCPError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@router.post("/mcp/chat/stream")
async def chat_stream(
    request: ChatCompletionRequest,
    workspace_id: UUID | None = Query(None),
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """Stream a chat completion to an LLM model (Server-Sent Events).

    Emits ``data: {json}`` frames: ``{"type":"delta","content":...}`` for each
    token, optional ``{"type":"usage",...}``, then ``{"type":"done",...}`` or
    ``{"type":"error",...}``. Same workspace auth as the non-streaming route.
    """
    if workspace_id:
        if not current_user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required for workspace-scoped chat",
            )
        from app.services import workspace_service
        membership = await workspace_service.get_workspace_membership(
            db, current_user.id, workspace_id
        )
        if membership is None and not current_user.is_superuser:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied to workspace")

    async def event_stream():
        async for evt in mcp_service.stream_chat_completion(
            db=db,
            request=request,
            workspace_id=workspace_id,
        ):
            yield f"data: {json.dumps(evt)}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


# ─── Models ─────────────────────────────────────────


@router.get("/mcp/models", response_model=ModelListResponse)
async def list_models(
    provider: LLMProvider | None = Query(None),
    db: FirestoreDB = Depends(get_db),
):
    """List all available LLM models with pricing and capabilities."""
    models = await mcp_service.get_available_models(db, provider=provider)
    model_infos = [
        ModelInfo(
            id=f"{m.provider}/{m.model_name}",
            provider=m.provider,
            model_name=m.model_name,
            capabilities=m.capabilities if m.capabilities else [],
            input_price_per_1k=m.input_price_per_1k,
            output_price_per_1k=m.output_price_per_1k,
            context_window=m.context_window,
            max_output_tokens=m.max_output_tokens,
            is_active=m.is_active,
            description=m.description,
        )
        for m in models
    ]
    # Fall back to hardcoded defaults if DB is empty
    if not model_infos:
        for model_name, pricing in mcp_service.DEFAULT_MODEL_PRICING.items():
            provider_name = LLMProvider.OPENAI
            if model_name.startswith("claude"):
                provider_name = LLMProvider.ANTHROPIC
            elif model_name.startswith("gemini"):
                provider_name = LLMProvider.GOOGLE
            model_infos.append(
                ModelInfo(
                    id=f"{provider_name.value}/{model_name}",
                    provider=provider_name,
                    model_name=model_name,
                    capabilities=["chat", "function_calling", "streaming"],
                    input_price_per_1k=pricing["input"],
                    output_price_per_1k=pricing["output"],
                    context_window=pricing["context"],
                    max_output_tokens=8192,
                    is_active=True,
                    description=None,
                )
            )

    return ModelListResponse(models=model_infos, total=len(model_infos))


@router.post("/mcp/models/seed", status_code=status.HTTP_200_OK)
async def seed_models(
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """Seed default model pricing into the registry (idempotent)."""
    count = await mcp_service.seed_default_models(db)
    return {"seeded": count, "message": f"Seeded {count} default models (0 if already seeded)"}


# ─── Cost Dashboard ─────────────────────────────────


async def _resolve_cost_scope(
    db: FirestoreDB, current_user: dict, workspace_id: UUID | None
) -> list[str] | None:
    """Workspace ids the caller may read costs for, or None for global.

    A workspace_id narrows to that one workspace after the same
    membership check the chat endpoints use. Without one, the caller
    sees only their own memberships; superusers see the global total.
    """
    from app.services import workspace_service

    user_id = str(current_user.get("id") or "")
    if workspace_id is not None:
        membership = await workspace_service.get_workspace_membership(db, user_id, workspace_id)
        if membership is None and not current_user.get("is_superuser"):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied to workspace")
        return [str(workspace_id)]
    if current_user.get("is_superuser"):
        return None
    return await workspace_service.get_user_workspace_ids(db, user_id)


@router.get("/mcp/costs", response_model=CostDashboardResponse)
async def get_cost_dashboard(
    workspace_id: UUID | None = Query(None),
    days: int = Query(30, ge=1, le=365),
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """Get LLM cost dashboard with breakdowns by provider and model.

    Sign-in required. A workspace_id shows that workspace only when
    the caller is a member (or a superuser). Without one, the caller
    sees only their own workspaces; superusers see the global total.
    """
    workspace_ids = await _resolve_cost_scope(db, current_user, workspace_id)
    summary = await mcp_service.get_cost_summary(db, workspace_ids=workspace_ids, days=days)
    by_provider = await mcp_service.get_cost_by_provider(db, workspace_ids=workspace_ids, days=days)
    by_model = await mcp_service.get_cost_by_model(db, workspace_ids=workspace_ids, days=days)

    return CostDashboardResponse(
        summary=CostSummary(**summary),
        by_provider=[CostByProvider(**p) for p in by_provider],
        by_model=[CostByModel(**m) for m in by_model],
    )


@router.get("/mcp/calls", response_model=list[dict])
async def list_recent_calls(
    workspace_id: UUID | None = Query(None),
    execution_id: UUID | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_active_user),
):
    """List recent LLM calls for observability.

    Sign-in required, scoped like the cost dashboard: one workspace
    after a membership check, or the caller's own workspaces, or the
    global list for superusers. An execution_id narrows to one run
    inside that scope.
    """
    workspace_ids = await _resolve_cost_scope(db, current_user, workspace_id)
    calls = await mcp_service.get_recent_calls(
        db, limit=limit, execution_id=execution_id, workspace_ids=workspace_ids
    )
    return [
        {
            "id": str(c.get("id", "")),
            "provider": c.get("provider", ""),
            "model_name": c.get("model_name", ""),
            "execution_id": c.get("execution_id"),
            "agent_id": c.get("agent_id"),
            "prompt_tokens": c.get("prompt_tokens", 0),
            "completion_tokens": c.get("completion_tokens", 0),
            "total_tokens": c.get("total_tokens", 0),
            "cost_usd": c.get("cost_usd", 0),
            "cost_known": c.get("cost_known", True),
            "cost_source": c.get("cost_source", "table"),
            "duration_ms": c.get("duration_ms", 0),
            "is_error": c.get("is_error", False),
            "status": "error" if c.get("is_error") else "success",
            "created_at": c.get("created_at", ""),
        }
        for c in calls
    ]
