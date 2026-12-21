"""Workflow mutations (PR 8).

Same service functions, same checks, same roles as the REST
twins. Create, update, execute, start, pause, resume and cancel
are member or above. Delete, approve and webhook-token creation
are admin: REST deletes and approves with ``require_workspace_role
(ADMIN)`` and mints tokens the same way, even though the
section 5 table lists all of these as member+. GraphQL matches
REST here, and the table is wrong about those three. REST has
no reject path for approvals: approving is the only move.
Webhook tokens are returned once, on creation,
and never again.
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
from app.graphql.mutations.inputs import (
    WorkflowCreateInput,
    WorkflowUpdateInput,
)
from app.graphql.types.workflow import Workflow, WorkflowExecution
from app.schemas.workflow import WorkflowCreate, WorkflowUpdate
from app.services import run_queue, workflow_service
from app.services.workflow_service import InvalidDAGError, WorkflowError


@strawberry.type
class DeleteWorkflowPayload:
    """Delete result: the workflow as it was, plus a success flag."""

    success: bool
    workflow: Workflow


@strawberry.type
class CreateWorkflowWebhookTokenPayload:
    """Webhook-token result: the token, shown once and never stored."""

    success: bool
    token: str
    workflow_id: str


async def _workflow_in_workspace(
    ctx: GraphQLContext, workspace: dict, workflow_id: str
) -> dict:
    """Load a workflow that belongs to this workspace, or 404."""
    row = await workflow_service.get_workflow_by_id(ctx.db, str(workflow_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Workflow not found")
    return row


async def _execution_in_workspace(
    ctx: GraphQLContext, workspace: dict, execution_id: str
) -> tuple[dict, dict]:
    """Load an execution and its workflow, both in this workspace, or 404."""
    execution = await workflow_service.get_execution(ctx.db, str(execution_id))
    if execution is None:
        raise _not_found("Execution not found")
    workflow = await workflow_service.get_workflow_by_id(
        ctx.db, str(execution.get("workflow_id") or "")
    )
    if workflow is None or str(workflow.get("workspace_id") or "") != str(
        workspace["id"]
    ):
        raise _not_found("Execution not found")
    return execution, workflow


def _schedule_workflow_run(ctx: GraphQLContext, execution: dict) -> None:
    """Run a workflow DAG in the background, exactly as REST does."""
    from app.services.execution_engine import run_workflow_execution, schedule

    schedule(
        ctx.db,
        lambda: run_workflow_execution(ctx.db, str(execution["id"])),
        job=run_queue.descriptor("workflow_execution", execution["id"]),
    )


async def resolve_create_workflow(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: WorkflowCreateInput,
) -> Workflow:
    """Create a workflow. REST twin: POST .../workflows."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    body = build_input(WorkflowCreate, set_fields(input))
    try:
        row = await workflow_service.create_workflow(
            ctx.db, str(workspace["id"]), body
        )
    except (WorkflowError, InvalidDAGError) as exc:
        raise map_service_error(exc)
    return Workflow.from_row(row)


async def resolve_update_workflow(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    id: str,
    input: WorkflowUpdateInput,
) -> Workflow:
    """Update a workflow. REST twin: PUT .../workflows/{id}."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _workflow_in_workspace(ctx, workspace, id)
    body = build_input(WorkflowUpdate, set_fields(input))
    try:
        row = await workflow_service.update_workflow(ctx.db, row, body)
    except (WorkflowError, InvalidDAGError) as exc:
        raise map_service_error(exc)
    return Workflow.from_row(row)


async def resolve_delete_workflow(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> DeleteWorkflowPayload:
    """Delete a workflow and its executions. REST twin: DELETE .../workflows/{id} (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    row = await _workflow_in_workspace(ctx, workspace, id)
    await workflow_service.delete_workflow(ctx.db, row)
    return DeleteWorkflowPayload(success=True, workflow=Workflow.from_row(row))


async def resolve_execute_workflow(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    id: str,
    input_data: strawberry.scalars.JSON | None = None,
    is_test: bool = False,
    deliver_for_real: bool = False,
    deliver_email_to: str | None = None,
) -> WorkflowExecution:
    """Run a workflow once. REST twin: POST .../workflows/{id}/execute.

    Only creates the execution, exactly as REST does: the run
    starts when the execution is started, not here. ``is_test``
    (canvas C6) marks a test run: it may start from a DRAFT
    workflow and its deliver nodes stub their deliveries.
    ``deliver_for_real`` / ``deliver_email_to`` (canvas C7) are the
    per-run delivery override from the test drawer.
    """
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    workflow = await _workflow_in_workspace(ctx, workspace, id)
    try:
        execution = await workflow_service.create_execution(
            ctx.db,
            workflow,
            input_data=input_data,
            triggered_by=str(ctx.user.get("id") or ""),
            trigger_source="test" if is_test else "manual",
            is_test=is_test,
            deliver_for_real=deliver_for_real,
            deliver_email_to=deliver_email_to,
        )
    except (WorkflowError, InvalidDAGError) as exc:
        raise map_service_error(exc)
    return WorkflowExecution.from_row(execution)


async def resolve_run_single_node(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    workflow_id: str,
    execution_id: str,
    node_id: str,
    input_override: strawberry.scalars.JSON | None = None,
) -> WorkflowExecution:
    """Re-run one node of a finished execution (canvas C6, plan 7.2).

    REST twin: POST .../workflows/{id}/executions/{eid}/nodes/{nid}/rerun.
    Same service function, same checks: the original run must be
    finished and the node must be in its frozen DAG. The new run is a
    test run that replays the original's stored outputs up to the node
    instead of running them again.
    """
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    workflow = await _workflow_in_workspace(ctx, workspace, workflow_id)
    execution, _ = await _execution_in_workspace(ctx, workspace, execution_id)
    if str(execution.get("workflow_id") or "") != str(workflow["id"]):
        raise _not_found("Execution not found")
    try:
        new_execution = await workflow_service.rerun_execution_node(
            ctx.db,
            workflow,
            execution,
            str(node_id),
            input_override=(
                input_override if isinstance(input_override, dict) else None
            ),
            triggered_by=str(ctx.user.get("id") or ""),
        )
    except (WorkflowError, InvalidDAGError) as exc:
        raise map_service_error(exc)
    return WorkflowExecution.from_row(new_execution)


async def resolve_start_workflow_execution(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    id: str,
    auto_run: bool = True,
) -> WorkflowExecution:
    """Start a pending workflow execution. REST twin: POST .../executions/{id}/start."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    execution, _workflow = await _execution_in_workspace(ctx, workspace, id)
    try:
        execution = await workflow_service.start_execution(ctx.db, execution)
    except (WorkflowError, InvalidDAGError) as exc:
        raise map_service_error(exc)
    if auto_run:
        _schedule_workflow_run(ctx, execution)
    return WorkflowExecution.from_row(execution)


async def resolve_pause_workflow_execution(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> WorkflowExecution:
    """Pause a running workflow execution. REST twin: POST .../executions/{id}/pause."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    execution, _workflow = await _execution_in_workspace(ctx, workspace, id)
    try:
        execution = await workflow_service.pause_execution(ctx.db, execution)
    except (WorkflowError, InvalidDAGError) as exc:
        raise map_service_error(exc)
    return WorkflowExecution.from_row(execution)


async def resolve_resume_workflow_execution(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    id: str,
    auto_run: bool = True,
) -> WorkflowExecution:
    """Resume a paused workflow execution. REST twin: POST .../executions/{id}/resume."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    execution, _workflow = await _execution_in_workspace(ctx, workspace, id)
    try:
        execution = await workflow_service.resume_execution(ctx.db, execution)
    except (WorkflowError, InvalidDAGError) as exc:
        raise map_service_error(exc)
    if auto_run:
        _schedule_workflow_run(ctx, execution)
    return WorkflowExecution.from_row(execution)


async def resolve_cancel_workflow_execution(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> WorkflowExecution:
    """Cancel a workflow execution. REST twin: POST .../executions/{id}/cancel."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    execution, _workflow = await _execution_in_workspace(ctx, workspace, id)
    try:
        execution = await workflow_service.cancel_execution(ctx.db, execution)
    except (WorkflowError, InvalidDAGError) as exc:
        raise map_service_error(exc)
    return WorkflowExecution.from_row(execution)


async def resolve_approve_workflow_execution(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    id: str,
    auto_run: bool = True,
    decision: str | None = None,
    note: str | None = None,
) -> WorkflowExecution:
    """Approve a workflow execution waiting on a human. REST twin: POST .../executions/{id}/approve (Admin+).

    REST has no reject path: approving is the only move, and
    anything not waiting on approval is a 400.
    """
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    execution, _workflow = await _execution_in_workspace(ctx, workspace, id)
    from app.services import approval_service, audit_service

    decider_id = str(ctx.user.get("id") or "")
    allowed, solo_fallback, reason = approval_service.check_decider(
        ctx.db, str(workspace_id), execution.get("triggered_by"), decider_id
    )
    if not allowed:
        audit_service.record_security_event(
            ctx.db, "approval.self_approve_blocked",
            user_id=decider_id, workspace_id=str(workspace_id),
            resource_type="workflow_execution",
            resource_id=str(execution.get("id") or ""),
            details={"decision": decision or "approve", "surface": "graphql"},
        )
        raise _bad_input(reason)
    audit_service.record_security_event(
        ctx.db, f"approval.{decision or 'approve'}",
        user_id=decider_id, workspace_id=str(workspace_id),
        resource_type="workflow_execution",
        resource_id=str(execution.get("id") or ""),
        details={
            "requester_id": str(execution.get("triggered_by") or "") or None,
            "solo_fallback": solo_fallback,
            "surface": "graphql",
        },
    )
    try:
        execution = await workflow_service.approve_execution(
            ctx.db, execution,
            decision={"decision": decision, "note": note} if decision else None,
            decided_by=str(ctx.user.get("id") or "") or None,
        )
    except (WorkflowError, InvalidDAGError) as exc:
        raise map_service_error(exc)
    if auto_run:
        _schedule_workflow_run(ctx, execution)
    return WorkflowExecution.from_row(execution)


async def resolve_create_workflow_webhook_token(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> CreateWorkflowWebhookTokenPayload:
    """Mint a webhook token for a workflow. REST twin: POST .../workflows/{id}/webhook-token (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    workflow = await _workflow_in_workspace(ctx, workspace, id)
    token = await workflow_service.get_or_create_webhook_token(ctx.db, workflow)
    return CreateWorkflowWebhookTokenPayload(
        success=True, token=token, workflow_id=str(workflow["id"])
    )
