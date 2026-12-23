"""Skill routes: save a successful run, list skills, reuse one.

Internal REST like every workspace route; outside callers use
GraphQL or MCP. Guests never write skills.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.api.workspaces import workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import WorkspaceRow
from app.schemas.agent import AgentResponse
from app.services import agent_service, skill_service

router = APIRouter(prefix="/workspaces/{workspace_id}/skills", tags=["Skills"])


class SkillFromRunCreate(BaseModel):
    run_id: str = Field(..., min_length=1, max_length=128)
    name: str | None = Field(None, max_length=256)


class SkillCreateAgent(BaseModel):
    name: str | None = Field(None, max_length=256)


@router.get("")
@router.get("/")
async def list_skills(
    workspace: WorkspaceRow = Depends(
        workspace_access(allow_demo_read=True)
    ),
    db: AnyDB = Depends(get_db),
):
    """Skills saved in this workspace, newest first."""
    return skill_service.list_skills(db, str(workspace.id))


@router.post("/from-run", status_code=status.HTTP_201_CREATED)
async def create_skill_from_run(
    body: SkillFromRunCreate,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    """Save a completed run as a reusable skill (Member+)."""
    try:
        return skill_service.create_skill_from_run(
            db, str(workspace.id), body.run_id, body.name
        )
    except skill_service.SkillError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@router.post("/{skill_id}/create-agent", response_model=AgentResponse,
             status_code=status.HTTP_201_CREATED)
async def create_agent_from_skill(
    skill_id: UUID,
    body: SkillCreateAgent,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    """Create an agent from a saved skill (Member+)."""
    try:
        agent = await skill_service.create_agent_from_skill(
            db, str(workspace.id), str(skill_id), body.name
        )
    except skill_service.SkillError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except agent_service.AgentError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return AgentResponse.model_validate(agent)


@router.delete("/{skill_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_skill(
    skill_id: UUID,
    workspace: WorkspaceRow = Depends(
        workspace_access(minimum_role=MembershipRole.MEMBER)
    ),
    db: AnyDB = Depends(get_db),
):
    """Delete a saved skill (Member+)."""
    if not skill_service.delete_skill(db, str(workspace.id), str(skill_id)):
        raise HTTPException(status_code=404, detail="Skill not found")
    return None
