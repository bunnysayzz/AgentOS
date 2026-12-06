"""Execution Graph API routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.db import FirestoreDB
from app.core.database import get_db
from app.api.workspaces import workspace_access
from app.api.deps import get_current_user_or_guest
from app.schemas.execution_graph import (
    ExecutionGraphNodeResponse,
    ExecutionGraphResponse,
)
from app.schemas.workflow import WorkspaceExecutionResponse
from app.models.workspace import Workspace
from app.services import execution_graph_service, workflow_service

router = APIRouter(
    prefix="/workspaces/{workspace_id}/executions/{execution_id}",
    tags=["Execution Graph"],
)

# Workspace-wide recent executions, for the Execution Graphs picker.
recent_router = APIRouter(
    prefix="/workspaces/{workspace_id}/executions",
    tags=["Execution Graph"],
)


@recent_router.get("", response_model=list[WorkspaceExecutionResponse])
@recent_router.get("/", response_model=list[WorkspaceExecutionResponse])
async def list_recent_executions(
    workspace: Workspace = Depends(workspace_access(allow_demo_read=True)),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: FirestoreDB = Depends(get_db),
):
    """Recent executions across every workflow in the workspace, newest first."""
    executions, _ = await workflow_service.list_workspace_executions(
        db, str(workspace.id), page=page, page_size=page_size
    )
    return [WorkspaceExecutionResponse.model_validate(e) for e in executions]


@router.get("/trace")
async def get_execution_trace(
    execution_id: UUID,
    workspace: Workspace = Depends(workspace_access(allow_demo_read=True)),
    db: FirestoreDB = Depends(get_db),
    current_user: dict = Depends(get_current_user_or_guest),
):
    """One trace for one run: execution, graph nodes, linked runs and
    steps, ledger calls, and telemetry events, with the totals from
    each source side by side.

    The id may be a workflow execution id or an agent/team run id.
    A 404 means no execution or run with that id exists in this
    workspace. Runs from another workspace are never returned: the
    trace is checked against the workspace the execution belongs to.
    """
    from app.api.deps import is_guest_user

    trace = await execution_graph_service.get_execution_trace(db, execution_id)
    if trace is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")
    trace_ws = trace.get("workspace_id")
    if trace_ws and str(trace_ws) != str(workspace.id):
        # The demo workspace is readable by guests only. A guest
        # asking with a stale demo id (rotated by the hourly reset)
        # still gets the current demo's trace; a signed-in user
        # asking for a trace in the demo workspace gets 404, the
        # same answer as the graph endpoint gives them there.
        if not is_guest_user(current_user):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")
        from app.services import demo_service

        demo = await demo_service.get_demo_workspace(db)
        if demo is None or str(demo["id"]) != str(trace_ws):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")
    return trace


@router.get("/graph", response_model=ExecutionGraphResponse)
async def get_execution_graph(
    execution_id: UUID,
    workspace: Workspace = Depends(workspace_access(allow_demo_read=True)),
    db: FirestoreDB = Depends(get_db),
):
    """Get the full execution graph with all nodes and summary stats."""
    nodes, stats = await execution_graph_service.get_execution_graph(db, execution_id)
    return ExecutionGraphResponse(
        nodes=[ExecutionGraphNodeResponse.model_validate(n) for n in nodes],
        total_duration_ms=stats["total_duration_ms"],
        total_cost_usd=stats["total_cost_usd"],
        total_tokens=stats["total_tokens"],
    )


@router.get("/graph/nodes", response_model=list[ExecutionGraphNodeResponse])
async def list_execution_nodes(
    execution_id: UUID,
    workspace: Workspace = Depends(workspace_access(allow_demo_read=True)),
    db: FirestoreDB = Depends(get_db),
):
    """List all nodes in an execution graph."""
    nodes = await execution_graph_service.list_execution_nodes(db, execution_id)
    return [ExecutionGraphNodeResponse.model_validate(n) for n in nodes]


@router.get("/graph/nodes/{node_id}", response_model=ExecutionGraphNodeResponse)
async def get_execution_node(
    execution_id: UUID,
    node_id: UUID,
    workspace: Workspace = Depends(workspace_access(allow_demo_read=True)),
    db: FirestoreDB = Depends(get_db),
):
    """Get a specific execution graph node."""
    node = await execution_graph_service.get_node_by_id(db, node_id)
    if node is None or str(node.execution_id) != str(execution_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Node not found")
    return ExecutionGraphNodeResponse.model_validate(node)
