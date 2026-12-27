"""Agent API routes."""

from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status

from app.api.deps import get_current_user, get_current_user_or_guest, is_guest_user
from app.api.workspaces import require_workspace_access, workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import AgentStatus, ExecutionStatus, MembershipRole
from app.core.rows import UserRow, WorkspaceRow
from app.schemas.agent import (
    AgentCreate,
    AgentExecutionCreate,
    AgentExecutionResponse,
    AgentFromTemplateCreate,
    AgentResponse,
    AgentTemplate,
    AgentUpdate,
)
from app.services import agent_service, agent_templates, draft_service, run_queue, run_store

router = APIRouter(prefix="/workspaces/{workspace_id}/agents", tags=["Agents"])

# Curated agent templates are global (not workspace-scoped), so they live on
# their own router registered alongside the workspace agents routes.
templates_router = APIRouter(prefix="/templates", tags=["Agent Templates"])


@templates_router.get("", response_model=list[AgentTemplate])
@templates_router.get("/", response_model=list[AgentTemplate])
async def list_agent_templates() -> list[dict]:
    """List curated agent templates for one-click creation."""
    return agent_templates.list_templates()


# ─── Dependency ─────────────────────────────────────


async def get_agent_or_404(
    agent_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
) -> dict:
    """Get an agent and verify it belongs to the workspace."""
    agent = await agent_service.get_agent_by_id(db, agent_id)
    if agent is None or agent.workspace_id != workspace.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")
    return agent


# ─── Agent CRUD ─────────────────────────────────────


@router.get("", response_model=list[AgentResponse])
@router.get("/", response_model=list[AgentResponse])
async def list_agents(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
):
    """List all agents in a workspace."""
    agents, total = await agent_service.list_workspace_agents(
        db, workspace.id, page=page, page_size=page_size
    )
    return [AgentResponse.model_validate(a) for a in agents]


@router.post("", response_model=AgentResponse, status_code=status.HTTP_201_CREATED)
@router.post("/", response_model=AgentResponse, status_code=status.HTTP_201_CREATED)
async def create_agent(
    agent_in: AgentCreate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Create a new agent (Member+ required)."""
    try:
        agent = await agent_service.create_agent(db, workspace.id, agent_in)
    except agent_service.AgentError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    agent["warnings"] = await agent_service.agent_provider_warnings(
        db, agent["model_provider"], str(workspace.id)
    )
    return AgentResponse.model_validate(agent)


@router.post(
    "/from-template",
    response_model=AgentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_agent_from_template(
    body: AgentFromTemplateCreate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Create a new agent from a curated template (Member+ required)."""
    template = agent_templates.get_template(body.template_id)
    if template is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown agent template")
    # One click means ready to run: seed the public builtin tools if
    # this install has none yet, then bind the template's real tools.
    # No credentials are invented; every slug is a builtin executor.
    from app.services import demo_service, tool_service

    await demo_service.seed_public_content(db)
    tool_ids = []
    for slug in template.get("tool_slugs") or []:
        tool = await tool_service.get_tool_by_slug(db, slug)
        if tool is not None and not tool.get("deleted_at"):
            tool_ids.append(str(tool["id"]))
    agent_in = AgentCreate(
        name=template["name"],
        description=template["description"],
        system_prompt=template["system_prompt"],
        model_provider=template["model_provider"],
        model_name=template["model_name"],
        tool_ids=tool_ids,
        # Same default as the create form: workspace memory on, plus
        # cited knowledge retrieval where the template's job needs it.
        config={
            "memory_mode": "workspace",
            "memory_enabled": True,
            "knowledge_enabled": bool(template.get("knowledge_enabled")),
        },
    )
    try:
        agent = await agent_service.create_agent(db, workspace.id, agent_in)
        # Ready to run means active: plain create stays draft on
        # purpose, but a one-click template the copy promises is
        # ready must not land stuck in draft with no way to run it.
        agent = await agent_service.update_agent(
            db, agent, AgentUpdate(status=AgentStatus.ACTIVE)
        )
    except agent_service.AgentError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    agent["warnings"] = await agent_service.agent_provider_warnings(
        db, agent["model_provider"], str(workspace.id)
    )
    return AgentResponse.model_validate(agent)


@router.get("/{agent_id}", response_model=AgentResponse)
async def get_agent(
    agent: dict = Depends(get_agent_or_404),
):
    """Get an agent by ID."""
    return AgentResponse.model_validate(agent)


@router.patch("/{agent_id}", response_model=AgentResponse)
async def update_agent(
    agent_in: AgentUpdate,
    agent: dict = Depends(get_agent_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Update an agent (Member+)."""
    try:
        agent = await agent_service.update_agent(db, agent, agent_in)
    except agent_service.AgentError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    agent["warnings"] = await agent_service.agent_provider_warnings(
        db, agent["model_provider"], str(workspace.id)
    )
    return AgentResponse.model_validate(agent)


@router.delete("/{agent_id}", status_code=status.HTTP_200_OK)
async def delete_agent(
    agent: dict = Depends(get_agent_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
):
    """Delete an agent (Admin+).

    200, not 204: the body names the workflows left with nodes bound
    to this agent, so the client can warn about the orphaned nodes
    instead of the delete looking clean while a workflow quietly
    breaks. No affected workflows means an empty list.
    """
    affected = await agent_service.delete_agent(db, agent)
    return {
        "deleted": True,
        "agent_id": str(agent["id"]),
        "affected_workflows": affected,
    }


@router.post("/{agent_id}/duplicate", response_model=AgentResponse, status_code=status.HTTP_201_CREATED)
async def duplicate_agent(
    agent: dict = Depends(get_agent_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """One-click copy for prompt/model variants (#472).

    Copies prompt, model, config and tool bindings. The copy lands
    draft and unpublished, so it never runs or shows in the gallery
    until the owner reviews and activates it.
    """
    import copy as _copy

    name = f"{agent.get('name') or 'Agent'} (copy)"[:256]
    agent_in = AgentCreate(
        name=name,
        description=agent.get("description"),
        system_prompt=agent.get("system_prompt"),
        prompt_id=agent.get("prompt_id"),
        prompt_version=agent.get("prompt_version"),
        model_provider=agent.get("model_provider") or "openai",
        **({"model_name": agent["model_name"]} if agent.get("model_name") else {}),
        temperature=agent.get("temperature") if agent.get("temperature") is not None else 0.7,
        max_tokens=agent.get("max_tokens") or 4096,
        config=_copy.deepcopy(agent.get("config")),
        tool_ids=list(agent.get("tool_ids") or []),
        save_output_as_artifact=bool(agent.get("save_output_as_artifact")),
    )
    try:
        created = await agent_service.create_agent(db, workspace.id, agent_in)
    except agent_service.AgentError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    created["warnings"] = await agent_service.agent_provider_warnings(
        db, created["model_provider"], str(workspace.id)
    )
    return AgentResponse.model_validate(created)


# ─── Gallery publishing ───────────────────────────────


@router.post("/{agent_id}/publish", response_model=AgentResponse)
async def publish_agent(
    agent: dict = Depends(get_agent_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Publish an agent to the public community gallery (Member+)."""
    try:
        agent = await agent_service.set_published(db, agent, True)
        return AgentResponse.model_validate(agent)
    except agent_service.AgentError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@router.delete("/{agent_id}/publish", response_model=AgentResponse)
async def unpublish_agent(
    agent: dict = Depends(get_agent_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Remove an agent from the public community gallery (Member+)."""
    agent = await agent_service.set_published(db, agent, False)
    return AgentResponse.model_validate(agent)



# ─── Draft / publish review ─────────────────────────
# A draft never touches live fields: runs keep using the published
# agent until the draft is reviewed and published. Distinct from
# the gallery publish above.

@router.get("/{agent_id}/draft")
async def get_agent_draft(
    agent: dict = Depends(get_agent_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Draft + semantic diff against the live agent (Member+)."""
    return await draft_service.review(db, "agent", agent)


@router.put("/{agent_id}/draft")
async def save_agent_draft(
    body: dict = Body(...),
    agent: dict = Depends(get_agent_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Save draft fields without changing the live agent (Member+)."""
    try:
        draft_service.save_draft(
            db, "agent", agent, body.get("fields") or {},
            user_id=str(current_user.id),
        )
    except draft_service.DraftError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return await draft_service.review(db, "agent", agent)


@router.post("/{agent_id}/draft/publish")
async def publish_agent_draft(
    body: dict | None = Body(None),
    agent: dict = Depends(get_agent_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Publish the reviewed draft onto the live agent (Member+)."""
    try:
        updated = await draft_service.publish(
            db, "agent", agent, user_id=str(current_user.id),
            override_reason=(body or {}).get("override_reason"),
        )
    except draft_service.DraftError as e:
        detail = (
            {"message": e.message, "gate": e.gate} if e.gate else e.message
        )
        raise HTTPException(status_code=e.status_code, detail=detail)
    return AgentResponse.model_validate(updated)


@router.delete("/{agent_id}/draft")
async def discard_agent_draft(
    agent: dict = Depends(get_agent_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Discard the draft; the live agent is untouched (Member+)."""
    return {"discarded": draft_service.discard_draft(db, "agent", agent)}


# ─── Agent Execution ────────────────────────────────


@router.post("/{agent_id}/execute", response_model=AgentExecutionResponse, status_code=status.HTTP_201_CREATED)
async def execute_agent(
    exec_in: AgentExecutionCreate | None = None,
    agent: dict = Depends(get_agent_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
    auto_start: bool = Query(True, description="Start the run right away (default). Pass false for the two-step create-then-start path."),
):
    """Execute an agent (creates a new execution, and starts it by default).

    ``auto_start`` is true by default, so one call runs the agent: the
    old two-step path (execute, then POST .../start) still works for
    callers that want to create the execution first and start it later.
    Either way the run goes through the shared runtime and lands in the
    same run store as POST .../runs.
    """
    if agent.status != AgentStatus.ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot execute agent in '{agent.status}' status. Set to 'active' first.",
        )

    execution = await agent_service.create_execution(
        db, agent.id, exec_in, user_id=str(current_user.get("id") or "") or None
    )
    if auto_start:
        try:
            execution = await agent_service.start_execution(db, execution)
        except agent_service.InvalidTransitionError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.message)
        from app.services.execution_engine import run_agent_execution, schedule
        schedule(db, lambda: run_agent_execution(db, str(execution["id"])), job=run_queue.descriptor("agent_execution", execution["id"], workspace.id))
    return AgentExecutionResponse.model_validate(execution)


@router.get("/{agent_id}/executions", response_model=list[AgentExecutionResponse])
async def list_executions(
    agent: dict = Depends(get_agent_or_404),
    current_user: UserRow = Depends(get_current_user_or_guest),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    status_filter: ExecutionStatus | None = Query(None),
    db: AnyDB = Depends(get_db),
):
    """List all executions for an agent."""
    executions, total = await agent_service.list_agent_executions(
        db, agent.id, page=page, page_size=page_size, status_filter=status_filter
    )
    guest = is_guest_user(current_user)
    return [
        AgentExecutionResponse.model_validate(
            run_store.redact_run_content({**e}) if guest else e
        )
        for e in executions
    ]


@router.get("/{agent_id}/executions/{execution_id}", response_model=AgentExecutionResponse)
async def get_execution(
    execution_id: UUID,
    agent: dict = Depends(get_agent_or_404),
    current_user: UserRow = Depends(get_current_user_or_guest),
    db: AnyDB = Depends(get_db),
):
    """Get an execution by ID."""
    execution = await agent_service.get_execution_by_id(db, execution_id)
    if execution is None or execution.agent_id != agent.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")
    if is_guest_user(current_user):
        execution = run_store.redact_run_content({**execution})
    return AgentExecutionResponse.model_validate(execution)


@router.post("/{agent_id}/executions/{execution_id}/start", response_model=AgentExecutionResponse)
async def start_execution(
    execution_id: UUID,
    agent: dict = Depends(get_agent_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
    auto_run: bool = Query(True, description="Run the agent immediately in the background"),
):
    """Start a pending execution and run the agent in the background."""
    execution = await agent_service.get_execution_by_id(db, execution_id)
    if execution is None or execution.agent_id != agent.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")
    try:
        execution = await agent_service.start_execution(db, execution)
        if auto_run:
            from app.services.execution_engine import run_agent_execution, schedule
            schedule(db, lambda: run_agent_execution(db, str(execution["id"])), job=run_queue.descriptor("agent_execution", execution["id"], workspace.id))
        return AgentExecutionResponse.model_validate(execution)
    except agent_service.InvalidTransitionError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.message)


@router.post("/{agent_id}/executions/{execution_id}/cancel", response_model=AgentExecutionResponse)
async def cancel_execution(
    execution_id: UUID,
    agent: dict = Depends(get_agent_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Cancel a running/paused execution.

    Flags the linked run too, so a run in flight stops before its next
    LLM call instead of running on after the execution row says cancelled.
    """
    execution = await agent_service.get_execution_by_id(db, execution_id)
    if execution is None or execution.agent_id != agent.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")
    try:
        from app.services import run_store

        run = await run_store.get_run(db, str(execution_id))
        if run is not None and run.get("status") in ("pending", "running"):
            run["cancel_requested"] = True
            run_store.save_run(db, run)
        execution = await agent_service.cancel_execution(db, execution)
        return AgentExecutionResponse.model_validate(execution)
    except agent_service.InvalidTransitionError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.message)


@router.post("/{agent_id}/executions/{execution_id}/pause", response_model=AgentExecutionResponse)
async def pause_execution(
    execution_id: UUID,
    agent: dict = Depends(get_agent_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
):
    """Pause a running execution.

    Flags the linked run, so the runtime checkpoints and stops at the
    next step boundary instead of running on while the row says paused.
    """
    execution = await agent_service.get_execution_by_id(db, execution_id)
    if execution is None or execution.agent_id != agent.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")
    try:
        from app.services import run_store

        run = await run_store.get_run(db, str(execution_id))
        if run is not None and run.get("status") == "running":
            run["pause_requested"] = True
            run_store.save_run(db, run)
        execution = await agent_service.pause_execution(db, execution)
        return AgentExecutionResponse.model_validate(execution)
    except agent_service.InvalidTransitionError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.message)


@router.post("/{agent_id}/executions/{execution_id}/resume", response_model=AgentExecutionResponse)
async def resume_execution(
    execution_id: UUID,
    agent: dict = Depends(get_agent_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.MEMBER)),
    db: AnyDB = Depends(get_db),
    auto_run: bool = Query(True, description="Re-run the agent from its checkpoint right away"),
):
    """Resume a paused execution from its checkpoint.

    Flips the row back to RUNNING and re-schedules the engine, which
    picks the run up from its checkpointed messages instead of starting
    over. Pass auto_run=false to flip the state only, like start does.
    """
    execution = await agent_service.get_execution_by_id(db, execution_id)
    if execution is None or execution.agent_id != agent.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Execution not found")
    try:
        execution = await agent_service.resume_execution(db, execution)
        if auto_run:
            from app.services.execution_engine import run_agent_execution, schedule
            schedule(db, lambda: run_agent_execution(db, str(execution["id"])), job=run_queue.descriptor("agent_execution", execution["id"], workspace.id))
        return AgentExecutionResponse.model_validate(execution)
    except agent_service.InvalidTransitionError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.message)


# ─── Sessions ───────────────────────────────────────


@router.get("/sessions/{session_id}/executions", response_model=list[AgentExecutionResponse])
async def list_session_executions(
    session_id: str,
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    """List all executions in a session (scoped to workspace)."""
    executions = await agent_service.list_session_executions(
        db, session_id, workspace_id=workspace.id
    )
    return [AgentExecutionResponse.model_validate(e) for e in executions]


# ─── Inbound webhook token ──────────────────────────


@router.post("/{agent_id}/webhook-token")
async def get_agent_webhook_token(
    agent: dict = Depends(get_agent_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Get (or lazily generate) the inbound webhook token for an agent (Admin+).

    POSTing to ``/api/v1/webhooks/{token}`` starts an agent run with
    ``trigger_source="webhook"``. The token is a secret - treat it
    like a password.
    """
    from app.services import inbound_webhooks

    row = inbound_webhooks.issue_token(
        db, str(workspace.id), "agent", str(agent["id"]),
        created_by=str(current_user.get("id") or ""),
    )
    return inbound_webhooks.token_response(row)


@router.post("/{agent_id}/webhook-token/rotate")
async def rotate_agent_webhook_token(
    agent: dict = Depends(get_agent_or_404),
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Issue a new inbound webhook token for an agent (Admin+).

    The old token stops working at once: it answers 404 on the
    inbound webhook URL.
    """
    from app.services import inbound_webhooks

    row = inbound_webhooks.rotate_token(
        db, str(workspace.id), "agent", str(agent["id"]),
        created_by=str(current_user.get("id") or ""),
    )
    return inbound_webhooks.token_response(row)
