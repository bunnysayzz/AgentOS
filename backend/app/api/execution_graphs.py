"""Execution Graph API routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.deps import get_current_user_or_guest, is_guest_user
from app.api.workspaces import workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.rows import UserRow, WorkspaceRow
from app.schemas.execution_graph import (
    ExecutionGraphNodeResponse,
    ExecutionGraphResponse,
    RecentExecutionResponse,
)
from app.services import execution_graph_service, run_store, workflow_service

router = APIRouter(
    prefix="/workspaces/{workspace_id}/executions/{execution_id}",
    tags=["Execution Graph"],
)

# Workspace-wide recent executions, for the Execution Graphs picker.
recent_router = APIRouter(
    prefix="/workspaces/{workspace_id}/executions",
    tags=["Execution Graph"],
)


@recent_router.get("", response_model=list[RecentExecutionResponse])
@recent_router.get("/", response_model=list[RecentExecutionResponse])
async def list_recent_executions(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AnyDB = Depends(get_db),
):
    """Recent executions and runs across the workspace, newest first.

    Workflow executions plus top-level agent, team and orchestrator
    runs, so a run that shows up in Telemetry shows up here too with
    the same id, and picking it loads its trace. Child runs are left
    out: workflow node runs belong to their workflow execution row,
    and team/orchestrator member runs belong to their parent run.
    """
    # Fetch wider than one page from each source, then merge and slice.
    # Page sized fetches dropped runs whenever workflows filled the page,
    # so this list disagreed with telemetry and the dashboard run count.
    fetch_size = min(100, page * page_size)
    executions, _ = await workflow_service.list_workspace_executions(
        db, str(workspace.id), page=1, page_size=fetch_size
    )
    runs, _ = await run_store.list_runs(
        db, workspace_id=str(workspace.id), parent_only=True, page=1, page_size=fetch_size
    )

    # Team/orchestrator runs carry the supervisor agent name on the
    # row; prefer the team or orchestrator name when it still exists.
    from app.services import agent_team_service, orchestrator_service

    team_names: dict[str, str] = {}
    orch_names: dict[str, str] = {}

    async def _team_name(team_id: str) -> str | None:
        if team_id not in team_names:
            team = await agent_team_service.get_team_by_id(db, team_id)
            if team is not None:
                team_names[team_id] = str(team.get("name") or "")
        return team_names.get(team_id) or None

    async def _orchestrator_name(orchestrator_id: str) -> str | None:
        if orchestrator_id not in orch_names:
            orch = await orchestrator_service.get_orchestrator_by_id(db, orchestrator_id)
            if orch is not None:
                orch_names[orchestrator_id] = str(orch.get("name") or "")
        return orch_names.get(orchestrator_id) or None

    items: list[RecentExecutionResponse] = []
    for e in executions:
        items.append(
            RecentExecutionResponse(
                id=e["id"],
                kind="workflow",
                status=str(e.get("status")),
                name=e.get("workflow_name"),
                workflow_id=e.get("workflow_id"),
                workflow_name=e.get("workflow_name"),
                started_at=e.get("started_at"),
                completed_at=e.get("completed_at"),
                duration_ms=e.get("duration_ms"),
                total_tokens=e.get("total_tokens"),
                total_cost_usd=e.get("total_cost_usd"),
                created_at=e["created_at"],
            )
        )
    for r in runs:
        if r.get("team_id"):
            kind = "team"
            name = await _team_name(str(r["team_id"])) or r.get("agent_name")
        elif r.get("orchestrator_id"):
            kind = "orchestrator"
            name = await _orchestrator_name(str(r["orchestrator_id"])) or r.get("agent_name")
        else:
            kind = "agent"
            name = r.get("agent_name")
        items.append(
            RecentExecutionResponse(
                id=r["id"],
                kind=kind,
                status=str(r.get("status")),
                name=name,
                agent_id=r.get("agent_id"),
                agent_name=r.get("agent_name"),
                team_id=r.get("team_id"),
                orchestrator_id=r.get("orchestrator_id"),
                started_at=r.get("started_at"),
                completed_at=r.get("completed_at"),
                duration_ms=r.get("duration_ms"),
                total_tokens=r.get("total_tokens"),
                total_cost_usd=r.get("cost_usd"),
                created_at=r["created_at"],
            )
        )
    items.sort(key=lambda i: i.created_at, reverse=True)
    seen: set[str] = set()
    unique: list[RecentExecutionResponse] = []
    for item in items:
        if str(item.id) in seen:
            continue
        seen.add(str(item.id))
        unique.append(item)
    start = (page - 1) * page_size
    return unique[start : start + page_size]


@router.get("/trace")
async def get_execution_trace(
    execution_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_user_or_guest),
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
    if is_guest_user(current_user):
        # The trace joins runs, steps, graph nodes and telemetry:
        # guests see status and totals, never visitor content.
        trace = run_store.redact_run_content(trace)
    return trace


@router.get("/graph", response_model=ExecutionGraphResponse)
async def get_execution_graph(
    execution_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    current_user: UserRow = Depends(get_current_user_or_guest),
    db: AnyDB = Depends(get_db),
):
    """Get the full execution graph with all nodes and summary stats."""
    nodes, stats = await execution_graph_service.get_execution_graph(db, execution_id)
    guest = is_guest_user(current_user)
    return ExecutionGraphResponse(
        nodes=[
            ExecutionGraphNodeResponse.model_validate(
                run_store.redact_run_content({**n}) if guest else n
            )
            for n in nodes
        ],
        total_duration_ms=stats["total_duration_ms"],
        total_cost_usd=stats["total_cost_usd"],
        total_tokens=stats["total_tokens"],
    )


@router.get("/graph/nodes", response_model=list[ExecutionGraphNodeResponse])
async def list_execution_nodes(
    execution_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    current_user: UserRow = Depends(get_current_user_or_guest),
    db: AnyDB = Depends(get_db),
):
    """List all nodes in an execution graph."""
    nodes = await execution_graph_service.list_execution_nodes(db, execution_id)
    guest = is_guest_user(current_user)
    return [
        ExecutionGraphNodeResponse.model_validate(
            run_store.redact_run_content({**n}) if guest else n
        )
        for n in nodes
    ]


@router.get("/graph/nodes/{node_id}", response_model=ExecutionGraphNodeResponse)
async def get_execution_node(
    execution_id: UUID,
    node_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    current_user: UserRow = Depends(get_current_user_or_guest),
    db: AnyDB = Depends(get_db),
):
    """Get a specific execution graph node."""
    node = await execution_graph_service.get_node_by_id(db, node_id)
    if node is None or str(node.execution_id) != str(execution_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Node not found")
    if is_guest_user(current_user):
        node = run_store.redact_run_content({**node})
    return ExecutionGraphNodeResponse.model_validate(node)
