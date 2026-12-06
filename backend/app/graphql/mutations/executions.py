"""Legacy agent execution mutations (PR 8).

Same service functions, same checks, same roles as the REST
twins: member or above. Creating an execution needs an ACTIVE
agent, exactly as REST enforces. Start and resume take an
``autoRun`` flag, defaulting to true like REST's ``auto_run``
query parameter, so the caller can create or start without the
background engine running when they only need the row. Cancel
flags a linked run that is still in flight first, exactly as
REST does, so it stops before its next LLM call.
"""

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    _bad_input,
    _not_found,
    build_input,
    map_service_error,
    require_signed_in,
    set_fields,
)
from app.graphql.mutations.inputs import AgentExecutionCreateInput
from app.graphql.types.agent import AgentExecution
from app.models.agent import AgentStatus as AgentStatusModel
from app.schemas.agent import AgentExecutionCreate
from app.services import agent_service, run_store
from app.services.execution_engine import run_agent_execution, schedule


def _schedule_run(ctx: GraphQLContext, execution: dict) -> None:
    """Run the agent in the background, exactly as REST does."""
    schedule(
        ctx.db, lambda: run_agent_execution(ctx.db, str(execution["id"]))
    )


async def _agent_in_workspace(
    ctx: GraphQLContext, workspace: dict, agent_id: str
) -> dict:
    """Load an agent that belongs to this workspace, or 404."""
    row = await agent_service.get_agent_by_id(ctx.db, str(agent_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Agent not found")
    return row


async def _execution_in_workspace(
    ctx: GraphQLContext, workspace: dict, execution_id: str
) -> dict:
    """Load an execution whose agent belongs to this workspace, or 404."""
    row = await agent_service.get_execution_by_id(ctx.db, str(execution_id))
    if row is None:
        raise _not_found("Execution not found")
    agent = await agent_service.get_agent_by_id(
        ctx.db, str(row.get("agent_id") or "")
    )
    if agent is None or str(agent.get("workspace_id") or "") != str(
        workspace["id"]
    ):
        raise _not_found("Execution not found")
    return row


async def resolve_create_agent_execution(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    agent_id: str,
    input: AgentExecutionCreateInput | None = None,
    auto_start: bool = True,
) -> AgentExecution:
    """Create an execution for an agent. REST twin: POST .../agents/{id}/executions."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    agent = await _agent_in_workspace(ctx, workspace, agent_id)
    raw_status = agent.get("status")
    status = (
        raw_status.value
        if isinstance(raw_status, AgentStatusModel)
        else str(raw_status or "")
    )
    if status != "active":
        raise _bad_input("Agent is not active")
    body = None
    if input is not None:
        body = build_input(AgentExecutionCreate, set_fields(input))
    try:
        row = await agent_service.create_execution(
            ctx.db, str(agent_id), body, user_id=str(ctx.user.get("id") or "")
        )
    except agent_service.AgentError as exc:
        raise map_service_error(exc)
    if auto_start:
        try:
            row = await agent_service.start_execution(ctx.db, row)
        except agent_service.AgentError as exc:
            raise map_service_error(exc)
        _schedule_run(ctx, row)
    return AgentExecution.from_row(row)


async def resolve_start_agent_execution(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    id: str,
    auto_run: bool = True,
) -> AgentExecution:
    """Start an execution. REST twin: POST .../agents/executions/{id}/start."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _execution_in_workspace(ctx, workspace, id)
    try:
        row = await agent_service.start_execution(ctx.db, row)
    except agent_service.AgentError as exc:
        raise map_service_error(exc)
    if auto_run:
        _schedule_run(ctx, row)
    return AgentExecution.from_row(row)


async def resolve_pause_agent_execution(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> AgentExecution:
    """Pause an execution. REST twin: POST .../agents/executions/{id}/pause."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _execution_in_workspace(ctx, workspace, id)
    try:
        row = await agent_service.pause_execution(ctx.db, row)
    except agent_service.AgentError as exc:
        raise map_service_error(exc)
    return AgentExecution.from_row(row)


async def resolve_resume_agent_execution(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    id: str,
    auto_run: bool = True,
) -> AgentExecution:
    """Resume an execution. REST twin: POST .../agents/executions/{id}/resume."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _execution_in_workspace(ctx, workspace, id)
    try:
        row = await agent_service.resume_execution(ctx.db, row)
    except agent_service.AgentError as exc:
        raise map_service_error(exc)
    if auto_run:
        _schedule_run(ctx, row)
    return AgentExecution.from_row(row)


async def resolve_cancel_agent_execution(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> AgentExecution:
    """Cancel an execution. REST twin: POST .../agents/executions/{id}/cancel."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _execution_in_workspace(ctx, workspace, id)
    try:
        run = await run_store.get_run_by_execution(ctx.db, str(id))
        if run is not None and run.get("status") in ("pending", "running"):
            run["cancel_requested"] = True
            if run.get("status") == "pending":
                run_store.finish_run(
                    ctx.db, run, "cancelled", error_message="Run cancelled."
                )
            else:
                run_store.save_run(ctx.db, run)
        row = await agent_service.cancel_execution(ctx.db, row)
    except agent_service.AgentError as exc:
        raise map_service_error(exc)
    return AgentExecution.from_row(row)
