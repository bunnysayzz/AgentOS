"""Public agent gallery - browse and clone published community agents.

The gallery is the one public, unauthenticated surface of the API: anyone
(including guests) can browse published agents, and a signed-in user can
clone one into their workspace with a single call.
"""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel

from app.api.deps import (
    get_current_active_user,
    get_current_user_or_guest,
    is_guest_user,
)
from app.core.database import get_db
from app.core.rows import UserRow
from app.schemas.agent import AgentResponse
from app.schemas.workspace import WorkspaceCreate
from app.services import agent_service, workspace_service

router = APIRouter(prefix="/gallery", tags=["Gallery"])


class GalleryAgentResponse(BaseModel):
    """Public view of a published agent (never includes secrets)."""

    id: UUID
    name: str
    description: str | None
    system_prompt: str | None
    model_provider: str
    model_name: str
    temperature: float
    max_tokens: int
    status: str
    author_username: str
    workspace_name: str
    tool_count: int = 0
    published_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


@router.get("", response_model=list[GalleryAgentResponse])
@router.get("/", response_model=list[GalleryAgentResponse])
async def list_gallery(
    page: int = Query(1, ge=1),
    page_size: int = Query(24, ge=1, le=48),
    db=Depends(get_db),
    current_user: UserRow = Depends(get_current_user_or_guest),
):
    """Public: list published agents, newest first.

    When the operator made the gallery private (AGENTOS_GALLERY_PUBLIC /
    config file / Admin UI), guests get a 401 here; signed-in users are
    unaffected.
    """
    from app.core import deployment

    if is_guest_user(current_user) and not deployment.is_gallery_public(db):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="The gallery is private on this deployment. Sign in to browse it.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if is_guest_user(current_user) and deployment.is_demo_enabled(db):
        # The demo workspace seeds lazily, and its published agents are
        # the guest gallery. A guest landing straight on /gallery (or
        # racing the app shell's demo-workspace fetch after a restart
        # wiped the ephemeral demo DB) used to get an empty list even
        # though the seed publishes three agents. Ensure the seed
        # before listing, same as GET /demo/workspace does.
        from app.services import demo_service

        await demo_service.ensure_demo_workspace(db)
    agents, total = await agent_service.list_published_agents(
        db, page=page, page_size=page_size,
        # Signed-in callers never see the demo workspace, on any page.
        # Guests still get the demo gallery.
        include_demo=is_guest_user(current_user),
    )
    return [GalleryAgentResponse.model_validate(a) for a in agents]


@router.get("/{agent_id}", response_model=GalleryAgentResponse)
async def get_gallery_agent(
    agent_id: UUID,
    db=Depends(get_db),
    current_user: UserRow = Depends(get_current_user_or_guest),
):
    """Public: get a single published agent."""
    from app.core import deployment

    if is_guest_user(current_user) and not deployment.is_gallery_public(db):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="The gallery is private on this deployment. Sign in to browse it.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    agent = await agent_service.get_published_agent_by_id(
        db, str(agent_id), include_demo=is_guest_user(current_user)
    )
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent not found or not published",
        )
    return GalleryAgentResponse.model_validate(agent)


class GalleryCloneRequest(BaseModel):
    workspace_id: UUID | None = None


@router.post("/{agent_id}/clone", response_model=AgentResponse, status_code=status.HTTP_201_CREATED)
async def clone_gallery_agent(
    agent_id: UUID,
    response: Response,
    body: GalleryCloneRequest | None = Body(default=None),
    db=Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Clone a published agent into the caller's workspace (auth required).

    The target is the selected workspace when the caller names one
    (member or above there), else the stable default. Demo agents
    are guest-only: a signed-in caller gets 404, same as the list.
    Idempotent per source agent and workspace.
    """
    source = await agent_service.get_published_agent_by_id(
        db, str(agent_id), include_demo=False
    )
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent not found or not published",
        )

    if body is not None and body.workspace_id is not None:
        from app.api.workspaces import require_workspace_access
        from app.core.enums import MembershipRole

        target = await require_workspace_access(
            db, current_user, body.workspace_id,
            minimum_role=MembershipRole.MEMBER, required_scope="write",
        )
    else:
        workspaces, _ = await workspace_service.list_user_workspaces(
            db, current_user, page_size=1000
        )
        target = workspace_service.pick_default_workspace(workspaces)
        if target is None:
            target = await workspace_service.create_workspace(
                db, WorkspaceCreate(name="Personal"), current_user
            )

    agent, created = await agent_service.clone_agent_idempotent(
        db, source, target["id"]
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return AgentResponse.model_validate(agent)
