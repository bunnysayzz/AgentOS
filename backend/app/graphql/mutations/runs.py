"""Run mutations (PR 8).

Same service functions, same checks, same roles as the REST
twins: member or above for cancel and for answering an approval
prompt. Starting a run is NOT a mutation and stays REST. Cancel
mirrors ``api/agent_runs.py:cancel_run`` exactly, including the
400 for a run that already ended. Continue mirrors
``api/agent_runs.py:continue_run`` exactly, including the 400
when a run waits on approval and no decision is given, and the
error field in the envelope when the run is not paused.
"""

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    _bad_input,
    _not_found,
    build_input,
    require_signed_in,
    set_fields,
)
from app.graphql.mutations.inputs import ContinueRunInput
from app.graphql.types.run import Run
from app.api.agent_runs import ContinueRun
from app.services import agent_runtime, agent_service, run_store


@strawberry.type
class ContinueRunPayload:
    """Continue result: the run envelope REST returns, as fields."""

    run_id: str
    session_id: str | None
    status: str
    output: str | None
    error: str | None
    tool_calls: strawberry.scalars.JSON | None
    usage: strawberry.scalars.JSON | None
    provider: str | None
    model: str | None
    pending_approval: strawberry.scalars.JSON | None


async def _run_in_workspace(
    ctx: GraphQLContext, workspace: dict, run_id: str
) -> dict:
    """Load a run that belongs to this workspace, or 404.

    The run store has no workspace index lookup, so the run is
    fetched by id and its workspace checked, exactly as REST
    does in ``get_workspace_for_run``.
    """
    run = await run_store.get_run(ctx.db, str(run_id))
    if run is None or str(run.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Run not found")
    return run


async def resolve_cancel_run(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> Run:
    """Cancel a run. REST twin: POST .../agent-runs/{id}/cancel."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    run = await _run_in_workspace(ctx, workspace, id)
    agent = await agent_service.get_agent_by_id(
        ctx.db, str(run.get("agent_id") or "")
    )
    try:
        outcome = await agent_runtime.request_run_cancel(ctx.db, run, agent)
    except ValueError as exc:
        raise _bad_input(str(exc))
    if outcome == "cancelled":
        from app.api.agent_runs import _notify_run_finished

        if agent is not None:
            await _notify_run_finished(ctx.db, agent, run_store.public_run(run))
    return Run.from_public(run_store.public_run(run))


async def resolve_continue_run(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    id: str,
    input: ContinueRunInput,
) -> ContinueRunPayload:
    """Answer an approval prompt, or resume a paused run. REST twin: POST .../agent-runs/{id}/continue."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    run = await _run_in_workspace(ctx, workspace, id)
    body = build_input(ContinueRun, set_fields(input))
    if str(run.get("status") or "") == "awaiting_approval" and body.decision is None:
        raise _bad_input(
            "Run is waiting for an approval decision: "
            "send {decision: approve|reject|edit}."
        )
    agent = await agent_service.get_agent_by_id(
        ctx.db, str(run.get("agent_id") or "")
    )
    if agent is None:
        raise _not_found("Agent not found")
    decision = None
    if body.decision is not None:
        from app.core.db import now_iso

        decision = {
            "decision": body.decision,
            "edited_args": body.edited_args,
            "note": body.note,
            "decided_by": str(ctx.user.get("id") or ""),
            "decided_at": now_iso(),
        }
    try:
        result = await agent_runtime.continue_run(
            ctx.db, run, agent, str(ctx.user.get("id") or ""), decision
        )
    except Exception as exc:  # noqa: BLE001 - REST maps any error here to 400
        raise _bad_input(str(exc))
    return ContinueRunPayload(
        run_id=str(result.get("run_id") or str(id)),
        session_id=result.get("session_id"),
        status=str(result.get("status") or ""),
        output=result.get("output"),
        error=result.get("error"),
        tool_calls=result.get("tool_calls") or [],
        usage=result.get("usage") or {},
        provider=result.get("provider") or "",
        model=result.get("model") or "",
        pending_approval=result.get("pending_approval"),
    )
