"""Batch 6 agent improvement routes: forecast, lessons, shadow, tool diet."""

from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException

from app.api.deps import get_current_active_user
from app.api.workspaces import workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import UserRow, WorkspaceRow
from app.services import agent_improvements as svc
from app.services import agent_service
from app.services.agent_runtime import load_agent_tools, tool_to_openai_schema

router = APIRouter(
    prefix="/workspaces/{workspace_id}/agents/{agent_id}",
    tags=["Agent improvements"],
)


async def _agent(db: AnyDB, workspace: WorkspaceRow, agent_id: UUID) -> dict:
    agent = await agent_service.get_agent_by_id(db, agent_id)
    if agent is None or str(agent.get("workspace_id")) != str(workspace.id):
        raise HTTPException(status_code=404, detail="Agent not found")
    return agent.model_dump() if hasattr(agent, "model_dump") else dict(agent)


@router.post("/cost-forecast")
async def cost_forecast(
    agent_id: UUID,
    payload: dict = Body(default={}),
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    agent = await _agent(db, workspace, agent_id)
    return svc.cost_forecast(
        db, str(workspace.id), agent,
        input_text=str(payload.get("input") or ""),
        remaining_budget_usd=payload.get("remaining_budget_usd"),
    )


@router.get("/tool-diet")
async def tool_diet(
    agent_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    agent = await _agent(db, workspace, agent_id)
    tools = await load_agent_tools(db, agent)
    plan = svc.tool_diet_plan(agent, [tool_to_openai_schema(t) for t in tools])
    return {
        "active": plan["active"], "mode": plan["mode"],
        "offered_tools": [
            (s.get("function") or {}).get("name") for s in plan["offered"]
        ],
        "catalog_tools": [
            (s.get("function") or {}).get("name") for s in plan["catalog"]
        ],
        "schema_tokens_before": plan["schema_tokens_before"],
        "schema_tokens_after": plan["schema_tokens_after"],
        "saved_tokens": plan["saved_tokens"],
    }


@router.put("/tool-diet")
async def set_tool_diet(
    agent_id: UUID,
    payload: dict = Body(...),
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    agent = await _agent(db, workspace, agent_id)
    mode = str(payload.get("mode") or "auto").lower()
    if mode not in ("auto", "always", "off"):
        raise HTTPException(status_code=400, detail="mode must be auto, always or off")
    config = dict(agent.get("config") or {})
    config["tool_diet"] = {
        "mode": mode,
        "pinned": [str(p) for p in payload.get("pinned") or []],
    }
    agent["config"] = config
    from app.core.collections import AGENTS
    from app.core.db import now_iso

    agent["updated_at"] = now_iso()
    db.set(AGENTS, str(agent["id"]), dict(agent))
    return config["tool_diet"]


@router.get("/lessons")
async def lessons(
    agent_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    await _agent(db, workspace, agent_id)
    return {"lessons": svc.list_lessons(db, str(workspace.id), str(agent_id))}


@router.post("/lessons", status_code=201)
async def create_lesson(
    agent_id: UUID,
    payload: dict = Body(...),
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    await _agent(db, workspace, agent_id)
    row = svc.capture_correction(
        db, str(workspace.id), str(agent_id),
        first_draft=str(payload.get("first_draft") or ""),
        final_version=str(payload.get("final_version") or ""),
        reason=str(payload.get("reason") or ""),
        author_id=str(current_user.id),
        run_id=payload.get("run_id"),
        source=str(payload.get("source") or "manual_edit"),
    )
    if row is None:
        raise HTTPException(status_code=400, detail="correction needs a changed final version")
    return row


@router.post("/lessons/{lesson_id}/decision")
async def lesson_decision(
    agent_id: UUID,
    lesson_id: str,
    payload: dict = Body(...),
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    await _agent(db, workspace, agent_id)
    try:
        row = svc.decide_lesson(
            db, str(workspace.id), str(agent_id), lesson_id,
            str(payload.get("decision") or ""), rule=payload.get("rule"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="Lesson not found")
    return row


@router.get("/shadow")
async def shadow(
    agent_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    agent = await _agent(db, workspace, agent_id)
    return {
        "config": svc.shadow_config(agent),
        "spend_today_usd": svc.shadow_spend_today(db, str(workspace.id), str(agent_id)),
        "comparisons": svc.compare_shadow(db, str(workspace.id), str(agent_id)),
    }


@router.put("/shadow")
async def set_shadow(
    agent_id: UUID,
    payload: dict = Body(...),
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    if getattr(workspace, "is_demo", False):
        raise HTTPException(status_code=400, detail="shadow mode is off in the demo workspace")
    agent = await _agent(db, workspace, agent_id)
    return svc.set_shadow(db, agent, payload)


@router.post("/shadow/promote")
async def promote_shadow(
    agent_id: UUID,
    payload: dict = Body(default={}),
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    agent = await _agent(db, workspace, agent_id)
    try:
        updated = svc.promote_shadow(db, agent, rollback=bool(payload.get("rollback")))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "system_prompt": updated.get("system_prompt"),
        "model_provider": updated.get("model_provider"),
        "model_name": updated.get("model_name"),
        "shadow": svc.shadow_config(updated),
    }


@router.get("/trifecta")
async def trifecta(
    agent_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    agent = await _agent(db, workspace, agent_id)
    tools = await load_agent_tools(db, agent)
    return svc.trifecta_report(agent, tools)


@router.get("/self-review")
async def self_review(
    agent_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    agent = await _agent(db, workspace, agent_id)
    return svc.self_review_checklist(db, str(workspace.id), agent)


@router.put("/self-review")
async def set_self_review(
    agent_id: UUID,
    payload: dict = Body(...),
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    agent = await _agent(db, workspace, agent_id)
    svc.set_self_review(db, agent, payload)
    return svc.self_review_checklist(db, str(workspace.id), agent)
