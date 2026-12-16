"""Workspace API routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel

from app.api.deps import (
    get_current_active_user,
    get_current_user_or_guest,
    is_guest_user,
)
from app.core.config import settings
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import MembershipRole
from app.core.rows import UserRow, WorkspaceRow
from app.schemas.workspace import (
    WorkspaceCreate,
    WorkspaceMemberAdd,
    WorkspaceMemberResponse,
    WorkspaceMemberUpdate,
    WorkspaceResponse,
    WorkspaceStatsResponse,
    WorkspaceUpdate,
)
from app.services import workspace_service
from app.services.auth_service import get_user_by_id
from app.services.dashboard_service import get_workspace_resource_counts

router = APIRouter(prefix="/workspaces", tags=["Workspaces"])


# ─── One access check ──────────────────────────────────────
# Every surface (REST routers, GraphQL resolvers, MCP tools) goes
# through ``require_workspace_access`` below. Demo and guest
# exceptions live here and nowhere else. The three old dependencies
# (get_workspace_or_404, get_workspace_for_guest_read,
# get_workspace_for_run, require_workspace_role) were thin wrappers
# over the same three checks and are gone: routers use the
# ``workspace_access`` adapter, direct callers use the helper.

ROLE_HIERARCHY = {
    MembershipRole.VIEWER: 0,
    MembershipRole.MEMBER: 1,
    MembershipRole.ADMIN: 2,
    MembershipRole.OWNER: 3,
}


def _user_id(user) -> str:
    """User id from a dict, AttrDict, or model - all three shapes occur."""
    if isinstance(user, dict):
        return str(user.get("id") or "")
    return str(getattr(user, "id", "") or "")


def _user_flag(user, name: str) -> bool:
    if isinstance(user, dict):
        return bool(user.get(name))
    return bool(getattr(user, name, False))


def _role_level(role) -> int:
    """Numeric level for a stored membership role, -1 when unknown."""
    if isinstance(role, MembershipRole):
        return ROLE_HIERARCHY[role]
    try:
        return ROLE_HIERARCHY[MembershipRole(str(role))]
    except ValueError:
        return -1


async def require_workspace_access(
    db,
    user,
    workspace_id,
    *,
    allow_demo_read: bool = False,
    minimum_role: MembershipRole | None = None,
    required_scope: str | None = None,
):
    """The one workspace access check.

    ``db`` is the store, ``user`` is the caller (dict, AttrDict, or
    model), ``workspace_id`` is the requested workspace. Returns the
    workspace row, or raises 404 / 403. Rules, in order:

    - The workspace must exist. Local mode keeps its old rule: any
      lookup resolves to the auto-created default workspace instead
      of 404ing. Shared mode 404s.
    - The public demo workspace (``is_demo``) is guest-only: when
      ``allow_demo_read`` is set, a guest may read it; a signed-in
      caller gets 404 on every path (read, run, mutate), as if it did
      not exist. Demo is never shown to a signed-in user, not as a
      readable workspace, not as a runnable one, not in any list.
      Guests never run: they have no token and the runs API never
      lets them in.
    - Otherwise the caller must be a member or a superuser. A guest
      (``is_guest``) is never a member: on a non-demo workspace a
      guest gets 403, with the sign-in hint on the read path.
    - ``minimum_role`` enforces the role hierarchy (VIEWER 0, MEMBER
      1, ADMIN 2, OWNER 3). Superusers bypass the role check.
    - ``required_scope`` caps API key callers: when this request
      authed via an ``agos_`` key, the key must grant the scope
      (``admin`` implies ``write`` implies ``read``). JWT, Firebase,
      and local-mode callers are not scope-checked, and a key owned
      by a superuser is capped exactly the same way.
    """
    workspace = await workspace_service.get_workspace_by_id(db, str(workspace_id))
    if workspace is None:
        # Local mode has exactly one workspace: any lookup resolves to
        # the auto-created default (slug "local") instead of 404ing -
        # the client may not know its generated UUID yet. Shared mode
        # keeps the strict 404.
        if settings.is_local_mode:
            return await workspace_service.get_or_create_default_workspace(db, user)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found")

    is_guest = _user_flag(user, "is_guest")
    is_superuser = _user_flag(user, "is_superuser")
    user_id = _user_id(user)

    # Scopes are checked before any carve-out returns: the demo
    # workspace is public, but a scope-less API key still gets nothing
    # from it. Guests and JWT callers hold no key record, so this is a
    # no-op for them. A key owned by a superuser is capped here too,
    # before the superuser bypass below.
    if required_scope is not None:
        from app.api.deps import check_api_key_scope

        check_api_key_scope(required_scope)

    if workspace.get("is_demo"):
        if is_guest:
            if allow_demo_read:
                # The public demo workspace is readable by guests only.
                # Nobody is a member of it, so a membership check would
                # deny exactly the people it is meant for.
                return workspace
            # Guests on a non-read path fall through to the guest 403
            # below: they never run or mutate.
        else:
            # Demo is invisible to signed-in callers: 404, as if it
            # did not exist, on every path (read, run, mutate), so no
            # signed-in surface can ever show or select it (and
            # WorkspaceDetail's heal redirects a stale demo id to the
            # user's own default).
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found")

    if is_guest:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "This workspace is not public. Sign in to access your workspaces."
                if allow_demo_read
                else "Access denied"
            ),
        )

    # Superusers bypass membership and role checks, but not scopes:
    # the scope check above already capped an API key owned by one.
    if not is_superuser:
        membership = await workspace_service.get_workspace_membership(
            db, user_id, str(workspace_id)
        )
        if membership is None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

        if minimum_role is not None:
            if _role_level(membership.get("role")) < ROLE_HIERARCHY[minimum_role]:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Requires at least {minimum_role.value} role",
                )

    return workspace


def workspace_access(
    *,
    allow_demo_read: bool = False,
    minimum_role: MembershipRole | None = None,
):
    """FastAPI adapter over :func:`require_workspace_access`.

    Returns a dependency that resolves ``workspace_id`` from the path
    and the caller from the auth layer, then runs the one check. The
    scope the operation needs follows from the call itself: admin and
    owner role endpoints need the ``admin`` scope, runs need ``write``,
    reads need ``read``, and any other mutation needs ``write``. The
    scope only bites when auth came via an ``agos_`` key.

    - ``allow_demo_read=True``: the guest-readable read path (agents,
      workflows, tools, prompts, memory, artifacts, telemetry,
      graphs, workspace detail). Guests only: a signed-in caller
      gets 404 on the public demo.
    - ``minimum_role``: mutations that need a real membership role.
    - no flags: strict membership, for sensitive surfaces (secrets,
      budgets, evaluations, A/B, IaC).
    """
    user_dep = get_current_user_or_guest if allow_demo_read else get_current_active_user

    async def _check(
        workspace_id: UUID,
        request: Request,
        db: AnyDB = Depends(get_db),
        current_user: UserRow = Depends(user_dep),
    ) -> WorkspaceRow:
        if minimum_role in (MembershipRole.ADMIN, MembershipRole.OWNER):
            required_scope = "admin"
        elif request.method in ("GET", "HEAD"):
            required_scope = "read"
        else:
            required_scope = "write"
        return await require_workspace_access(
            db,
            current_user,
            workspace_id,
            allow_demo_read=allow_demo_read,
            minimum_role=minimum_role,
            required_scope=required_scope,
        )

    return _check


# ─── Workspace CRUD ───────────────────────────────────────


@router.get("", response_model=list[WorkspaceResponse])
@router.get("/", response_model=list[WorkspaceResponse])
async def list_workspaces(
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """List all workspaces the current user has access to."""
    workspaces, total = await workspace_service.list_user_workspaces(
        db, current_user, page=page, page_size=page_size
    )

    # Build responses (member_count already populated by service via subquery)
    responses = []
    for ws in workspaces:
        resp = WorkspaceResponse.model_validate(ws)
        resp.member_count = getattr(ws, 'member_count', 0)
        responses.append(resp)

    return responses


@router.post("", response_model=WorkspaceResponse, status_code=status.HTTP_201_CREATED)
@router.post("/", response_model=WorkspaceResponse, status_code=status.HTTP_201_CREATED)
async def create_workspace(
    workspace_in: WorkspaceCreate,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Create a new workspace."""
    try:
        workspace = await workspace_service.create_workspace(db, workspace_in, current_user)
        return WorkspaceResponse(
            id=workspace.id,
            name=workspace.name,
            slug=workspace.slug,
            description=workspace.description,
            owner_id=workspace.owner_id,
            created_at=workspace.created_at,
            updated_at=workspace.updated_at,
            member_count=1,
        )
    except workspace_service.WorkspaceSlugTakenError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=e.message)


@router.get("/{workspace_id}", response_model=WorkspaceResponse)
@router.get("/{workspace_id}/", response_model=WorkspaceResponse)
async def get_workspace(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_user_or_guest),
):
    """Get workspace details (guests: demo workspace only)."""
    count = await workspace_service.get_member_count(db, workspace.id)
    resp = WorkspaceResponse.model_validate(workspace)
    resp.member_count = count
    user_id = current_user.get("id") if isinstance(current_user, dict) else current_user.id
    membership = await workspace_service.get_workspace_membership(
        db, user_id, workspace.id
    )
    resp.role = membership.get("role") if membership else None
    return resp


@router.get("/{workspace_id}/stats", response_model=WorkspaceStatsResponse)
@router.get("/{workspace_id}/stats/", response_model=WorkspaceStatsResponse)
async def get_workspace_stats(
    workspace: WorkspaceRow = Depends(workspace_access(allow_demo_read=True)),
    db: AnyDB = Depends(get_db),
):
    """Resource counts for the workspace overview cards (guests: demo only).

    The overview used to hardcode "-" for agents/workflows/secrets because
    no endpoint served the numbers; members showed 0 for guests because the
    members list is auth-only. Counts come from the same helpers as the
    dashboard stats, so the cards agree with the list pages.
    """
    counts = await get_workspace_resource_counts(db, str(workspace.id))
    counts["member_count"] = await workspace_service.get_member_count(db, workspace.id)
    return WorkspaceStatsResponse(**counts)


@router.patch("/{workspace_id}", response_model=WorkspaceResponse)
@router.patch("/{workspace_id}/", response_model=WorkspaceResponse)
async def update_workspace(
    workspace_in: WorkspaceUpdate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
):
    """Update a workspace (Admin+ required)."""
    workspace = await workspace_service.update_workspace(db, workspace, workspace_in)
    count = await workspace_service.get_member_count(db, workspace.id)
    resp = WorkspaceResponse.model_validate(workspace)
    resp.member_count = count
    return resp


@router.delete("/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT)
@router.delete("/{workspace_id}/", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workspace(
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.OWNER)),
    db: AnyDB = Depends(get_db),
):
    """Delete a workspace (Owner only)."""
    try:
        await workspace_service.delete_workspace(db, workspace)
    except workspace_service.WorkspaceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return None


class WorkspaceTransfer(BaseModel):
    user_id: UUID


@router.post("/{workspace_id}/transfer", response_model=WorkspaceResponse)
async def transfer_workspace(
    body: WorkspaceTransfer,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.OWNER)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Transfer ownership to an existing member (Owner only).

    The old owner becomes admin. Personal cannot be transferred.
    """
    try:
        workspace = await workspace_service.transfer_ownership(
            db, workspace, str(body.user_id), actor_id=current_user["id"]
        )
    except workspace_service.WorkspaceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    resp = WorkspaceResponse.model_validate(workspace)
    resp.member_count = await workspace_service.get_member_count(db, workspace.id)
    resp.role = MembershipRole.ADMIN.value
    return resp


# ─── Membership Management ────────────────────────────────


@router.get("/{workspace_id}/members", response_model=list[WorkspaceMemberResponse])
@router.get("/{workspace_id}/members/", response_model=list[WorkspaceMemberResponse])
async def list_members(
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
):
    """List all members of a workspace."""
    members = await workspace_service.list_members(db, workspace)
    return [WorkspaceMemberResponse(**m) for m in members]


@router.post(
    "/{workspace_id}/members",
    response_model=WorkspaceMemberResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_member(
    member_in: WorkspaceMemberAdd,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Add a member to a workspace (Admin+)."""
    try:
        membership = await workspace_service.add_member(
            db, workspace, member_in, actor_id=current_user["id"]
        )
        # Get user details for response
        user = get_user_by_id(db, member_in.user_id)
        return WorkspaceMemberResponse(
            id=membership.id,
            user_id=membership.user_id,
            role=membership.role,
            username=user.username if user else "",
            email=user.email if user else "",
            created_at=membership.created_at,
        )
    except workspace_service.WorkspaceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@router.patch("/{workspace_id}/members/{user_id}", response_model=WorkspaceMemberResponse)
async def update_member_role(
    user_id: UUID,
    member_in: WorkspaceMemberUpdate,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Update a member's role (Admin+). Cannot change the owner's
    role, your own role, or (as an admin) another admin's role."""
    try:
        membership = await workspace_service.update_member_role(
            db, workspace, user_id, member_in.role, actor_id=current_user["id"]
        )
        user = get_user_by_id(db, user_id)
        return WorkspaceMemberResponse(
            id=membership.id,
            user_id=membership.user_id,
            role=membership.role,
            username=user.username if user else "",
            email=user.email if user else "",
            created_at=membership.created_at,
        )
    except workspace_service.MembershipNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Member not found")
    except workspace_service.WorkspaceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@router.delete("/{workspace_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    user_id: UUID,
    workspace: WorkspaceRow = Depends(workspace_access(minimum_role=MembershipRole.ADMIN)),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Remove a member from a workspace (Admin+). Cannot remove the
    owner, yourself (use leave), or, as an admin, another admin.
    Access ends immediately: membership is re-checked per request."""
    try:
        await workspace_service.remove_member(
            db, workspace, user_id, actor_id=current_user["id"]
        )
        return None
    except workspace_service.MembershipNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Member not found")
    except workspace_service.WorkspaceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@router.post("/{workspace_id}/leave", status_code=status.HTTP_204_NO_CONTENT)
async def leave_workspace(
    workspace: WorkspaceRow = Depends(workspace_access()),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Leave a workspace you belong to. The owner cannot leave:
    transfer ownership first (Personal can never be left)."""
    try:
        await workspace_service.leave_workspace(db, workspace, current_user["id"])
        return None
    except workspace_service.MembershipNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Member not found")
    except workspace_service.WorkspaceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
