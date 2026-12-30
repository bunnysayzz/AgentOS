"""Workflow Engine API routes."""

from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from pydantic import BaseModel

from app.api.deps import get_current_active_user, get_current_user_or_guest, is_guest_user
from app.api.workspaces import require_workspace_access, workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import UserRow, WorkspaceRow
from app.schemas.workflow import (
    WorkflowCreate,
    WorkflowExecutionResponse,
    WorkflowResponse,
    WorkflowUpdate,
)
from app.services import draft_service, run_queue, run_store, workflow_node_registry, workflow_service

router = APIRouter(
    prefix="/workspaces/{workspace_id}/workflows",
    tags=["Workflows"],
)


# ─── Dependency ─────────────────────────────────────


async def get_workflow_or_404(
    workflow_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
) -> dict:
    wf = await workflow_service.get_workflow_by_id(db, workflow_id)
    if wf is None or wf.workspace_id != workspace.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")
    return wf


# ─── Workflow CRUD ─────────────────────────────────


@router.get("", response_model=list[WorkflowResponse])
@router.get("/", response_model=list[WorkflowResponse])
async def list_workflows(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
):
    workflows, total = await workflow_service.list_workspace_workflows(
        db, workspace.id, page=page, page_size=page_size
    )
    return [WorkflowResponse.model_validate(w) for w in workflows]


@router.post("", response_model=WorkflowResponse, status_code=status.HTTP_201_CREATED)
@router.post("/", response_model=WorkflowResponse, status_code=status.HTTP_201_CREATED)
async def create_workflow(
    wf_in: WorkflowCreate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    try:
        wf = await workflow_service.create_workflow(db, workspace.id, wf_in)
        return WorkflowResponse.model_validate(wf)
    except workflow_service.WorkflowError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.message)


@router.get("/node-types")
async def list_node_types(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
):
    """Node type registry for the canvas palette (read-only).

    The palette renders from this endpoint, never from a hardcoded
    frontend list. Registered before the /{workflow_id} routes so the
    literal path wins over the UUID parameter.
    """
    return workflow_node_registry.list_node_types(db)


@router.get("/{workflow_id}", response_model=WorkflowResponse)
async def get_workflow(workflow: dict = Depends(get_workflow_or_404)):
    return WorkflowResponse.model_validate(workflow)


@router.patch("/{workflow_id}", response_model=WorkflowResponse)
async def update_workflow(
    wf_in: WorkflowUpdate,
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    try:
        wf = await workflow_service.update_workflow(db, workflow, wf_in)
        return WorkflowResponse.model_validate(wf)
    except workflow_service.WorkflowError as e:
        # The service carries the status: 409 for a stale
        # expected_version, 400 for everything else.
        raise HTTPException(status_code=getattr(e, "status_code", status.HTTP_400_BAD_REQUEST), detail=e.message)


@router.delete("/{workflow_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workflow(
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
):
    await workflow_service.delete_workflow(db, workflow)
    return None



@router.post("/{workflow_id}/duplicate", response_model=WorkflowResponse, status_code=status.HTTP_201_CREATED)
async def duplicate_workflow(
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """One-click copy for canvas variants (#472).

    Copies the DAG only. Trigger, schedule and webhook config are
    deliberately not copied: a duplicate that also fires on the same
    schedule or webhook would double-run real work. The copy lands
    draft with a manual trigger for the owner to arm.
    """
    import copy as _copy

    wf_in = WorkflowCreate(
        name=f"{workflow.get('name') or 'Workflow'} (copy)"[:256],
        description=workflow.get("description"),
        dag_definition=_copy.deepcopy(workflow.get("dag_definition")),
        trigger_type="manual",
        trigger_config=None,
        schedule_cron=None,
        schedule_timezone=workflow.get("schedule_timezone") or "UTC",
        timeout_seconds=workflow.get("timeout_seconds"),
    )
    try:
        wf = await workflow_service.create_workflow(db, workspace.id, wf_in)
        return WorkflowResponse.model_validate(wf)
    except workflow_service.WorkflowError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.message)


# ─── Draft / publish review ─────────────────────────
# Canvas edits save here as a draft, never straight to live:
# review the diff, publish when ready, discard to walk away.
# Executions and triggers only ever read the live fields.

@router.get("/{workflow_id}/draft")
async def get_workflow_draft(
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Draft + semantic diff against the live workflow (Member+)."""
    return await draft_service.review(db, "workflow", workflow)


@router.put("/{workflow_id}/draft")
async def save_workflow_draft(
    body: dict = Body(...),
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
):
    """Save draft fields without changing the live workflow (Member+)."""
    try:
        draft_service.save_draft(
            db, "workflow", workflow, body.get("fields") or {},
            user_id=str(current_user.id),
            merge=bool(body.get("merge")),
        )
    except draft_service.DraftError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return await draft_service.review(db, "workflow", workflow)


@router.post("/{workflow_id}/draft/publish")
async def publish_workflow_draft(
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
):
    """Publish the reviewed draft onto the live workflow (Member+)."""
    try:
        updated = await draft_service.publish(
            db, "workflow", workflow, user_id=str(current_user.id)
        )
    except draft_service.DraftError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return WorkflowResponse.model_validate(updated)


@router.delete("/{workflow_id}/draft")
async def discard_workflow_draft(
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Discard the draft; the live workflow is untouched (Member+)."""
    return {"discarded": draft_service.discard_draft(db, "workflow", workflow)}


# ─── Execution ─────────────────────────────────────


class WorkflowExecuteRequest(BaseModel):
    """Optional JSON body for workflow execution (empty body is allowed)."""

    input_data: dict | None = None
    is_test: bool = False
    deliver_for_real: bool = False
    deliver_email_to: str | None = None


@router.post("/{workflow_id}/execute", response_model=WorkflowExecutionResponse)
async def execute_workflow(
    body: WorkflowExecuteRequest | None = Body(default=None),
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
):
    try:
        execution = await workflow_service.create_execution(
            db,
            workflow,
            input_data=body.input_data if body else None,
            triggered_by=str(current_user.id),
            trigger_source="test" if (body and body.is_test) else "manual",
            is_test=body.is_test if body else False,
            deliver_for_real=body.deliver_for_real if body else False,
            deliver_email_to=body.deliver_email_to if body else None,
        )
        return WorkflowExecutionResponse.model_validate(execution)
    except workflow_service.WorkflowError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.message)


@router.get("/{workflow_id}/test-preflight")
async def test_preflight(
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Pre-flight numbers for a canvas test run (C7, plan section 7.1).

    The write-node list, the cost estimate for the agent nodes, and
    the workspace budget with remaining amounts. The drawer shows
    these before the run; the execute endpoint enforces them.
    """
    return await workflow_service.compute_test_preflight(
        db, str(workspace["id"]), workflow
    )


@router.get("/{workflow_id}/executions", response_model=list[WorkflowExecutionResponse])
async def list_executions(
    workflow: dict = Depends(get_workflow_or_404),
    current_user: UserRow = Depends(get_current_user_or_guest),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
):
    executions, total = await workflow_service.list_executions(
        db, workflow.id, page=page, page_size=page_size
    )
    guest = is_guest_user(current_user)
    items = []
    for e in executions:
        payload = {
            **e,
            "child_runs": await workflow_service.list_execution_child_runs(db, str(e["id"])),
        }
        if guest:
            payload = run_store.redact_run_content(payload)
        items.append(WorkflowExecutionResponse.model_validate(payload))
    return items


@router.get("/{workflow_id}/executions/{execution_id}", response_model=WorkflowExecutionResponse)
async def get_execution(
    execution_id: UUID,
    workflow: dict = Depends(get_workflow_or_404),
    current_user: UserRow = Depends(get_current_user_or_guest),
    db: AnyDB = Depends(get_db),
):
    execution = await workflow_service.get_execution(db, execution_id)
    if execution is None or execution.workflow_id != workflow.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")
    payload = {
        **execution,
        "child_runs": await workflow_service.list_execution_child_runs(db, str(execution["id"])),
    }
    if is_guest_user(current_user):
        payload = run_store.redact_run_content(payload)
    return WorkflowExecutionResponse.model_validate(payload)


@router.post("/{workflow_id}/executions/{execution_id}/start", response_model=WorkflowExecutionResponse)
async def start_execution(
    execution_id: UUID,
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
    auto_run: bool = Query(True, description="Run the workflow DAG immediately in the background"),
):
    execution = await workflow_service.get_execution(db, execution_id)
    if execution is None or execution.workflow_id != workflow.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")
    try:
        execution = await workflow_service.start_execution(db, execution)
        if auto_run:
            from app.services.execution_engine import run_workflow_execution, schedule
            schedule(db, lambda: run_workflow_execution(db, str(execution["id"])), job=run_queue.descriptor("workflow_execution", execution["id"], workspace.id))
        return WorkflowExecutionResponse.model_validate(execution)
    except workflow_service.WorkflowError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.message)


@router.post("/{workflow_id}/executions/{execution_id}/pause", response_model=WorkflowExecutionResponse)
async def pause_execution(
    execution_id: UUID,
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    execution = await workflow_service.get_execution(db, execution_id)
    if execution is None or execution.workflow_id != workflow.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")
    try:
        execution = await workflow_service.pause_execution(db, execution)
        return WorkflowExecutionResponse.model_validate(execution)
    except workflow_service.WorkflowError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.message)


@router.post("/{workflow_id}/executions/{execution_id}/resume", response_model=WorkflowExecutionResponse)
async def resume_execution(
    execution_id: UUID,
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
    auto_run: bool = Query(True, description="Re-run the workflow DAG from its snapshot right away"),
):
    execution = await workflow_service.get_execution(db, execution_id)
    if execution is None or execution.workflow_id != workflow.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")
    try:
        execution = await workflow_service.resume_execution(db, execution)
        if auto_run:
            from app.services.execution_engine import run_workflow_execution, schedule

            schedule(db, lambda: run_workflow_execution(db, str(execution["id"])), job=run_queue.descriptor("workflow_execution", execution["id"], workspace.id))
        return WorkflowExecutionResponse.model_validate(execution)
    except workflow_service.WorkflowError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.message)


@router.post("/{workflow_id}/executions/{execution_id}/cancel", response_model=WorkflowExecutionResponse)
async def cancel_execution(
    execution_id: UUID,
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    execution = await workflow_service.get_execution(db, execution_id)
    if execution is None or execution.workflow_id != workflow.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")
    try:
        execution = await workflow_service.cancel_execution(db, execution)
        return WorkflowExecutionResponse.model_validate(execution)
    except workflow_service.WorkflowError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.message)


@router.get("/{workflow_id}/webhook-access")
async def get_webhook_access(
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    current_user: UserRow = Depends(get_current_user_or_guest),
    db: AnyDB = Depends(get_db),
):
    """Whether the caller may read this workflow's webhook token.

    The token itself is a secret (Admin+ only), so the canvas asks
    here first and only shows the "Get webhook URL" button to callers
    who can use it, instead of showing every member a button that
    fails with a 403 toast. No secret is returned by this endpoint.
    """
    try:
        await require_workspace_access(
            db,
            current_user,
            str(workspace.id),
            minimum_role=MembershipRole.ADMIN,
        )
        can_manage = True
    except HTTPException:
        can_manage = False
    return {"can_manage_webhook": can_manage}


@router.get("/{workflow_id}/webhook-token")
@router.post("/{workflow_id}/webhook-token")
async def get_webhook_token(
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
):
    """Get (or lazily generate) the webhook token for a workflow (Admin+).

    The inbound URL is ``POST /api/v1/webhooks/{token}``. The token is a secret -
    treat it like a password.
    """
    token = await workflow_service.get_or_create_webhook_token(db, workflow)
    return {
        "token": token,
        "webhook_path": f"/api/v1/webhooks/{token}",
    }


@router.post("/{workflow_id}/webhook-token/rotate")
async def rotate_webhook_token(
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
):
    """Issue a new webhook token for a workflow (Admin+).

    The old token stops working at once: it answers 404 on the
    inbound webhook URL. The token is a secret - treat it like a
    password.
    """
    token = await workflow_service.rotate_webhook_token(db, workflow)
    return {
        "token": token,
        "webhook_path": f"/api/v1/webhooks/{token}",
    }


@router.post("/{workflow_id}/executions/{execution_id}/approve", response_model=WorkflowExecutionResponse)
async def approve_execution(
    execution_id: UUID,
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
    body: dict | None = Body(default=None),
):
    """Approve a workflow execution that's waiting for approval (Admin+).

    The body is optional: ``{"decision": "approve"|"reject", "note": ...}``
    decides a tool-level approval park (a plain approval gate just
    approves). No body means approve.
    """
    execution = await workflow_service.get_execution(db, execution_id)
    if execution is None or execution.workflow_id != workflow.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")
    from app.services import approval_service, audit_service

    decider_id = str(current_user.get("id") or "")
    allowed, solo_fallback, reason = approval_service.check_decider(
        db, str(workspace.id), execution.get("triggered_by"), decider_id
    )
    if not allowed:
        audit_service.record_security_event(
            db, "approval.self_approve_blocked",
            user_id=decider_id, workspace_id=str(workspace.id),
            resource_type="workflow_execution",
            resource_id=str(execution.get("id") or ""),
            details={"decision": (body or {}).get("decision") or "approve"},
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=reason)
    audit_service.record_security_event(
        db, f"approval.{(body or {}).get('decision') or 'approve'}",
        user_id=decider_id, workspace_id=str(workspace.id),
        resource_type="workflow_execution",
        resource_id=str(execution.get("id") or ""),
        details={
            "requester_id": str(execution.get("triggered_by") or "") or None,
            "solo_fallback": solo_fallback,
        },
    )
    try:
        execution = await workflow_service.approve_execution(
            db, execution, decision=body, decided_by=decider_id
        )
        # Resume the DAG from where it parked at the approval gate.
        from app.services.execution_engine import run_workflow_execution, schedule
        schedule(db, lambda: run_workflow_execution(db, str(execution["id"])), job=run_queue.descriptor("workflow_execution", execution["id"], workspace.id))
        return WorkflowExecutionResponse.model_validate(execution)
    except workflow_service.WorkflowError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.message)


class WorkflowRerunNodeRequest(BaseModel):
    """Optional JSON body for a single-node re-run (empty body is allowed)."""

    input_override: dict | None = None


@router.post(
    "/{workflow_id}/executions/{execution_id}/nodes/{node_id}/rerun",
    response_model=WorkflowExecutionResponse,
)
async def rerun_execution_node(
    execution_id: UUID,
    node_id: str,
    body: WorkflowRerunNodeRequest | None = Body(default=None),
    workflow: dict = Depends(get_workflow_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_active_user),
    db: AnyDB = Depends(get_db),
):
    """Re-run one node of a finished execution (canvas C6, plan 7.2).

    GraphQL twin: ``runSingleNode``. Same service function: the new
    run is a test run that replays the original's stored outputs up
    to the node instead of running them again.
    """
    execution = await workflow_service.get_execution(db, execution_id)
    if execution is None or execution.workflow_id != workflow.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")
    try:
        new_execution = await workflow_service.rerun_execution_node(
            db,
            workflow,
            execution,
            node_id,
            input_override=body.input_override if body else None,
            triggered_by=str(current_user.id),
        )
        return WorkflowExecutionResponse.model_validate(new_execution)
    except workflow_service.WorkflowError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.message)
