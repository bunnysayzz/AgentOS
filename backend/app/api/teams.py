"""Agent team API (Phase 5 supervisor).

A Team is a supervisor agent plus member agents with roles. Endpoints:

- POST/GET /workspaces/{wid}/teams, GET/PATCH/DELETE .../teams/{team_id}
- POST .../teams/{team_id}/runs: run the team (sync, supervisor loop)
- GET .../teams/{team_id}/runs: list parent runs for the team
- GET .../teams/{team_id}/runs/{run_id}: parent trace with child runs

This is ``api/teams.py`` (agent teams). The workspace invites API is
``api/team.py`` (singular) and is untouched.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.core.db import FirestoreDB
from app.core.database import get_db
from app.api.deps import get_current_user
from app.api.workspaces import get_workspace_for_guest_read, require_workspace_role
from app.models.workspace import MembershipRole, Workspace
from app.services import agent_team_service, run_store, supervisor_service
from app.services.agent_team_service import TeamValidationError

router = APIRouter(
    prefix="/workspaces/{workspace_id}/teams",
    tags=["Agent Teams"],
)


class TeamMemberIn(BaseModel):
    agent_id: str = Field(..., min_length=1, max_length=128)
    role: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(None, max_length=1000)


class TeamCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=256)
    description: str | None = Field(None, max_length=2000)
    supervisor_agent_id: str = Field(..., min_length=1, max_length=128)
    members: list[TeamMemberIn] = Field(..., min_length=1, max_length=10)
    routing_mode: str = Field("supervisor", max_length=32)
    max_handoffs: int | None = Field(None, ge=1, le=25)
    max_retries_per_member: int | None = Field(None, ge=0, le=3)


class TeamUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=256)
    description: str | None = Field(None, max_length=2000)
    supervisor_agent_id: str | None = Field(None, min_length=1, max_length=128)
    members: list[TeamMemberIn] | None = Field(None, min_length=1, max_length=10)
    routing_mode: str | None = Field(None, max_length=32)
    max_handoffs: int | None = Field(None, ge=1, le=25)
    max_retries_per_member: int | None = Field(None, ge=0, le=3)


class TeamRunCreate(BaseModel):
    input: str = Field(..., min_length=1, max_length=20000)
    session_id: str | None = Field(None, max_length=128)
    max_handoffs: int | None = Field(None, ge=1, le=25)
    max_turns: int | None = Field(None, ge=1, le=25)
    max_tokens_total: int | None = Field(None, ge=1)
    max_cost_usd: float | None = Field(None, ge=0)


async def _get_team_or_404(db: FirestoreDB, workspace: Workspace, team_id: UUID) -> dict:
    team = await agent_team_service.get_team_by_id(db, str(team_id))
    if team is None or str(team.get("workspace_id") or "") != str(workspace.id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found")
    return team


def _budget_overrides(body: TeamRunCreate) -> dict:
    overrides: dict = {}
    if body.max_turns is not None:
        overrides["max_turns"] = body.max_turns
    if body.max_tokens_total is not None:
        overrides["max_tokens_total"] = body.max_tokens_total
    if body.max_cost_usd is not None:
        overrides["max_cost_usd"] = body.max_cost_usd
    return overrides


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_team(
    body: TeamCreate,
    workspace: Workspace = Depends(require_workspace_role(MembershipRole.MEMBER)),
    current_user: dict = Depends(get_current_user),
    db: FirestoreDB = Depends(get_db),
):
    """Create a supervisor team. Members and supervisor are validated now."""
    try:
        team = await agent_team_service.create_team(
            db, str(workspace.id), body.name, body.supervisor_agent_id,
            [m.model_dump() for m in body.members],
            description=body.description,
            routing_mode=body.routing_mode,
            max_handoffs=body.max_handoffs,
            max_retries_per_member=body.max_retries_per_member,
            created_by=str(current_user.get("id") or ""),
        )
    except TeamValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return agent_team_service.public_team(team)


@router.get("")
async def list_teams(
    workspace: Workspace = Depends(get_workspace_for_guest_read),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    db: FirestoreDB = Depends(get_db),
):
    """List teams in the workspace, newest first."""
    teams, total = await agent_team_service.list_workspace_teams(
        db, str(workspace.id), page=page, page_size=page_size,
    )
    return {
        "teams": [agent_team_service.public_team(t) for t in teams],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/{team_id}")
async def get_team(
    team_id: UUID,
    workspace: Workspace = Depends(get_workspace_for_guest_read),
    db: FirestoreDB = Depends(get_db),
):
    team = await _get_team_or_404(db, workspace, team_id)
    return agent_team_service.public_team(team)


@router.patch("/{team_id}")
async def update_team(
    team_id: UUID,
    body: TeamUpdate,
    workspace: Workspace = Depends(require_workspace_role(MembershipRole.MEMBER)),
    db: FirestoreDB = Depends(get_db),
):
    team = await _get_team_or_404(db, workspace, team_id)
    try:
        updated = await agent_team_service.update_team(
            db, team, body.model_dump(exclude_unset=True),
        )
    except TeamValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return agent_team_service.public_team(updated)


@router.delete("/{team_id}")
async def delete_team(
    team_id: UUID,
    workspace: Workspace = Depends(require_workspace_role(MembershipRole.MEMBER)),
    db: FirestoreDB = Depends(get_db),
):
    team = await _get_team_or_404(db, workspace, team_id)
    await agent_team_service.delete_team(db, team)
    return {"deleted": True, "team_id": str(team["id"])}


@router.post("/{team_id}/runs", status_code=status.HTTP_200_OK)
async def run_team_endpoint(
    team_id: UUID,
    body: TeamRunCreate,
    workspace: Workspace = Depends(require_workspace_role(MembershipRole.MEMBER)),
    current_user: dict = Depends(get_current_user),
    db: FirestoreDB = Depends(get_db),
):
    """Run the team: the supervisor delegates to members, then synthesizes.

    Sync only: the caller blocks until the supervisor finishes or fails.
    Each delegation is a first-class sub-run; the response links every
    child run id with its own tokens and cost.
    """
    team = await _get_team_or_404(db, workspace, team_id)
    try:
        return await supervisor_service.run_team(
            db, team, body.input,
            session_id=body.session_id,
            user_id=str(current_user.get("id") or ""),
            budget_overrides=_budget_overrides(body),
            max_handoffs=body.max_handoffs,
        )
    except supervisor_service.TeamRunError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/{team_id}/runs")
async def list_team_runs(
    team_id: UUID,
    workspace: Workspace = Depends(get_workspace_for_guest_read),
    status_filter: str | None = Query(None, alias="status"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    db: FirestoreDB = Depends(get_db),
):
    """List parent runs for the team, newest first."""
    team = await _get_team_or_404(db, workspace, team_id)
    runs, total = await run_store.list_runs(
        db, workspace_id=str(workspace.id), team_id=str(team["id"]),
        status=status_filter, page=page, page_size=page_size,
        parent_only=True,
    )
    return {
        "runs": [run_store.public_run(r) for r in runs],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/{team_id}/runs/{run_id}")
async def get_team_run(
    team_id: UUID,
    run_id: UUID,
    workspace: Workspace = Depends(get_workspace_for_guest_read),
    db: FirestoreDB = Depends(get_db),
):
    """Parent trace for a team run, with each child run expanded."""
    team = await _get_team_or_404(db, workspace, team_id)
    run = await run_store.get_run(db, str(run_id))
    if (
        run is None
        or str(run.get("team_id") or "") != str(team["id"])
        or run.get("parent_run_id")
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team run not found")
    return await supervisor_service.team_run_trace(db, run)
