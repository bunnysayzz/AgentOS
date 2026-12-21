"""Team management API endpoints."""

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, EmailStr, Field, field_validator

from app.api.deps import current_api_key, get_current_active_user
from app.core.rate_limit import check_scoped_limit
from app.api.workspaces import require_workspace_access
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.rows import UserRow
from app.services import team_service
from app.services.workspace_service import WorkspaceError

router = APIRouter(prefix="/workspaces/{workspace_id}/team", tags=["team"])

# Token routes live outside the workspace prefix: the invitee is not a
# member yet, so the workspace membership check in require_workspace_access
# would 403 every accept. These only need a signed-in user.
invites_router = APIRouter(prefix="/invites", tags=["invites"])


def _as_http_error(e: WorkspaceError) -> HTTPException:
    return HTTPException(status_code=e.status_code, detail=e.message)


async def _require_admin_async(db: AnyDB, workspace_id: str, current_user: dict) -> None:
    from app.services.workspace_service import get_workspace_membership

    membership = await get_workspace_membership(db, current_user["id"], workspace_id)
    if not membership or membership.get("role") not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only admins can invite members")


# ─── Schemas ─────────────────────────────────────────

def _clean_role(value):
    return value.strip().lower() if isinstance(value, str) else value


class InviteCreate(BaseModel):
    model_config = {"extra": "forbid"}

    email: EmailStr
    # Invites never grant owner: ownership moves by transfer only.
    role: str = Field("member", pattern="^(admin|member|viewer)$")
    reauth_token: str | None = Field(None, max_length=4096)

    @field_validator("role", mode="before")
    @classmethod
    def _role_case(cls, value):
        return _clean_role(value)


class RoleUpdate(BaseModel):
    model_config = {"extra": "forbid"}

    role: str = Field(..., pattern="^(admin|member|viewer)$")
    reauth_token: str | None = Field(None, max_length=4096)

    @field_validator("role", mode="before")
    @classmethod
    def _role_case(cls, value):
        return _clean_role(value)


class InviteAccept(BaseModel):
    model_config = {"extra": "forbid"}

    invite_id: str


class InviteResend(BaseModel):
    model_config = {"extra": "forbid"}

    reauth_token: str | None = Field(None, max_length=4096)


def _rate_limit_invites(user) -> None:
    if not check_scoped_limit(f"invite-send:{user['id']}", 10):
        raise HTTPException(
            status_code=429,
            detail="Too many invites. Wait a minute and try again.",
            headers={"Retry-After": "60"},
        )


def _block_api_key_admin_grant(role: str) -> None:
    if role == "admin" and current_api_key.get() is not None:
        raise HTTPException(
            status_code=403,
            detail="API keys cannot grant admin. Sign in instead.",
        )


# ─── Invitations ─────────────────────────────────────

@router.get("/invites")
async def list_invites(
    workspace_id: str,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """List pending invitations for a workspace."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="read")
    await _require_admin_async(db, workspace["id"], current_user)
    return team_service.list_invites(db, workspace["id"])


@router.post("/invites")
async def create_invite(
    workspace_id: str,
    invite_in: InviteCreate,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Create a team invitation (Admin+ only).

    Returns the invite plus a one-time ``invite_token``. This app has no
    mail transport, so nothing is emailed: the caller copies the invite
    link and sends it themselves. The token is shown once, never stored.
    """
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="write")
    await _require_admin_async(db, workspace["id"], current_user)
    _rate_limit_invites(current_user)
    _block_api_key_admin_grant(invite_in.role)
    try:
        return team_service.create_invite(
            db, workspace["id"],
            email=invite_in.email,
            role=invite_in.role,
            invited_by=current_user["id"],
            invited_by_email=current_user.get("email"),
            reauth_token=invite_in.reauth_token,
        )
    except WorkspaceError as e:
        raise _as_http_error(e)


@router.post("/invites/{invite_id}/cancel")
async def cancel_invite(
    workspace_id: str,
    invite_id: str,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Cancel a pending invitation (Admin+ only, scoped to this workspace)."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="write")
    await _require_admin_async(db, workspace["id"], current_user)
    try:
        team_service.cancel_invite(
            db, workspace["id"], invite_id, actor_id=current_user["id"]
        )
    except WorkspaceError as e:
        raise _as_http_error(e)
    return {"status": "cancelled"}


@router.post("/invites/{invite_id}/resend")
async def resend_invite(
    workspace_id: str,
    invite_id: str,
    body: InviteResend | None = None,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Resend a pending invitation (Admin+ only). Issues a fresh
    one-time link and kills the old one; no email is sent, copy the
    returned link and send it yourself, same as create."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="write")
    await _require_admin_async(db, workspace["id"], current_user)
    _rate_limit_invites(current_user)
    if current_api_key.get() is not None:
        raise HTTPException(
            status_code=403,
            detail="API keys cannot resend invites. Sign in instead.",
        )
    try:
        return team_service.resend_invite(
            db, workspace["id"], invite_id, actor_id=current_user["id"],
            reauth_token=body.reauth_token if body else None,
        )
    except WorkspaceError as e:
        raise _as_http_error(e)


@router.post("/invites/accept")
async def accept_invite(
    workspace_id: str,
    accept_in: InviteAccept,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Accept a team invitation by id (legacy path; prefer the token link).

    The invite must belong to this workspace and the accepting account
    email must match the invited email. No membership check here: the
    invitee is not a member yet, that is the point of the call.
    """
    from app.services import workspace_service

    workspace = await workspace_service.get_workspace_by_id(db, workspace_id)
    if workspace is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    invite = db.get(team_service.TEAM_INVITES, accept_in.invite_id)
    if not invite or str(invite.get("workspace_id")) != str(workspace["id"]):
        raise HTTPException(status_code=404, detail="Invite not found")
    try:
        return team_service.accept_invite(db, accept_in.invite_id, current_user)
    except WorkspaceError as e:
        raise _as_http_error(e)


# ─── Token invite routes (invitee is not a member yet) ─

@invites_router.get("/mine")
async def list_my_invites(
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Pending invites addressed to the signed-in user's email."""
    return team_service.list_invites_for_user(db, current_user.get("email") or "")


@invites_router.get("/{token}")
async def get_invite_preview(
    token: str,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Preview an invite link: workspace, inviter, role, expiry."""
    try:
        return team_service.get_invite_by_token(db, token)
    except WorkspaceError as e:
        raise _as_http_error(e)


@invites_router.post("/{token}/accept")
async def accept_invite_by_token(
    token: str,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Accept an invite via its link token. The signed-in account email
    must match the invited email."""
    try:
        return team_service.accept_invite_by_token(db, token, current_user)
    except WorkspaceError as e:
        raise _as_http_error(e)


@invites_router.post("/{token}/decline")
async def decline_invite_by_token(
    token: str,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Decline an invite via its link token."""
    try:
        return team_service.decline_invite_by_token(db, token, current_user)
    except WorkspaceError as e:
        raise _as_http_error(e)


@invites_router.post("/by-id/{invite_id}/decline")
async def decline_invite_by_id(
    invite_id: str,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Decline an invite by row id (used by the /invites/mine list, which
    never carries the raw token). Same email binding as the token path."""
    try:
        return team_service.decline_invite_by_id(db, invite_id, current_user)
    except WorkspaceError as e:
        raise _as_http_error(e)


# ─── Members ─────────────────────────────────────────

@router.get("/members/{user_id}/role")
async def get_member_permissions(
    workspace_id: str,
    user_id: str,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Get permissions for a member."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="read")

    from app.services.workspace_service import get_workspace_membership
    membership = await get_workspace_membership(db, user_id, workspace["id"])
    if not membership:
        raise HTTPException(status_code=404, detail="Member not found")

    return {
        "user_id": user_id,
        "role": membership.get("role"),
        "permissions": team_service.get_member_permissions(membership.get("role", "viewer")),
    }


@router.patch("/members/{user_id}/role")
async def update_member_role(
    workspace_id: str,
    user_id: str,
    role_in: RoleUpdate,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Update a member's role (Admin+ only)."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="write")

    from app.services.workspace_service import get_workspace_membership
    membership = await get_workspace_membership(db, current_user["id"], workspace["id"])
    if not membership or membership.get("role") not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only admins can change roles")

    _block_api_key_admin_grant(role_in.role)
    try:
        return await team_service.update_member_role(
            db, workspace["id"], user_id, role_in.role, current_user["id"],
            reauth_token=role_in.reauth_token,
        )
    except WorkspaceError as e:
        raise _as_http_error(e)


# ─── Activity Feed ───────────────────────────────────

@router.get("/activity")
async def get_activity_feed(
    workspace_id: str,
    limit: int = Query(50, ge=1, le=200),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Get recent activity for a workspace."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="read")
    await _require_admin_async(db, workspace["id"], current_user)
    return team_service.get_activity_feed(db, workspace["id"], limit)


@router.get("/activity/stats")
async def get_activity_stats(
    workspace_id: str,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Get activity statistics for a workspace."""
    workspace = await require_workspace_access(db, current_user, workspace_id, required_scope="read")
    await _require_admin_async(db, workspace["id"], current_user)
    return team_service.get_activity_stats(db, workspace["id"])
