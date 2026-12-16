"""Team management service - invites, RBAC, activity feed."""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from app.core.collections import (
    ACTIVITY_LOG,
    TEAM_INVITES,
    USERS,
    WORKSPACE_MEMBERS,
    WORKSPACES,
)
from app.core.db import AnyDB, new_id, now_iso

# An invite link works for 7 days, then it is dead. The row comment used to
# promise this while expires_at stayed None.
INVITE_TTL_DAYS = 7
# Abuse caps: pending invites per workspace, and invite sends
# (create + resend) per inviter per day, counted from invite rows.
INVITE_PENDING_CAP = 50
INVITE_SENDS_PER_DAY = 20
INVITE_ROLES = ("admin", "member", "viewer")


def _hash_token(token: str) -> str:
    """One-way hash of an invite token. The raw token is never stored."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _expiry_iso() -> str:
    return (datetime.now(timezone.utc) + timedelta(days=INVITE_TTL_DAYS)).isoformat()


def _is_expired(invite: dict) -> bool:
    expires_at = invite.get("expires_at")
    if not expires_at:
        return False
    return str(expires_at) <= now_iso()


def _public_invite(invite: dict) -> dict:
    """Invite row safe to return: the token hash never leaves the server."""
    return {k: v for k, v in invite.items() if k != "token_hash"}


def _actor_role(db: AnyDB, workspace_id: str, actor_id) -> str | None:
    if actor_id is None:
        return None
    for row in db.query(WORKSPACE_MEMBERS, "workspace_id", str(workspace_id)):
        if str(row.get("user_id")) == str(actor_id):
            return row.get("role")
    return None


def _blocked(db, workspace_id, actor_id, details: str) -> None:
    log_activity(db, workspace_id, "escalation_blocked", actor_id, details)


def _check_invite_grant(db, workspace, actor_id, role: str, reauth_token) -> None:
    """Only the owner invites an admin, and only with fresh reauth.
    Admins invite viewers and members. Nobody else invites."""
    from app.services.workspace_service import WorkspaceError

    if actor_id is None:
        return
    actor_role = _actor_role(db, workspace["id"], actor_id)
    if actor_role not in ("owner", "admin"):
        _blocked(db, workspace["id"], actor_id,
                 "Blocked invite by non-admin")
        raise WorkspaceError(
            "Only workspace owners and admins can invite members",
            status_code=403,
        )
    if role == "admin" and actor_role != "owner":
        _blocked(db, workspace["id"], actor_id,
                 "Blocked admin inviting an admin")
        raise WorkspaceError(
            "Only the workspace owner can invite an admin", status_code=403
        )
    if role == "admin":
        from app.services import account_security_service

        try:
            account_security_service.require_purpose_reauth(
                db, actor_id, "admin_grant", reauth_token
            )
        except account_security_service.AccountSecurityError:
            _blocked(db, workspace["id"], actor_id,
                     "Blocked admin invite without fresh reauthentication")
            raise WorkspaceError(
                "Confirm it is you again before inviting an admin. "
                "A signed-in session alone is not enough.",
                status_code=403,
            )


def _check_invite_caps(db, workspace_id: str, actor_id, *, new_row: bool) -> None:
    from app.services.workspace_service import WorkspaceError

    rows = db.query(TEAM_INVITES, "workspace_id", str(workspace_id))
    pending = 0
    for row in rows:
        _expire_if_stale(db, row)
        if row.get("status") == "pending":
            pending += 1
    if new_row and pending >= INVITE_PENDING_CAP:
        raise WorkspaceError(
            f"This workspace already has {INVITE_PENDING_CAP} pending "
            "invites. Revoke some before inviting more.",
            status_code=429,
        )
    if actor_id is not None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        sends = sum(
            int(r.get("send_count") or 1)
            for r in db.query(TEAM_INVITES, "invited_by", str(actor_id))
            if str(r.get("last_sent_at") or r.get("created_at") or "") >= cutoff
        )
        if sends >= INVITE_SENDS_PER_DAY:
            _blocked(db, workspace_id, actor_id,
                     "Blocked invite send: daily cap reached")
            raise WorkspaceError(
                "Too many invites sent today. Wait a day and try again.",
                status_code=429,
            )


def _workspace_name(db: AnyDB, workspace_id: str) -> str | None:
    """Sync workspace name lookup (team_service is sync; the async helper
    in workspace_service does the same db.get plus a member count)."""
    workspace = db.get(WORKSPACES, str(workspace_id))
    if workspace is None or workspace.get("deleted_at"):
        return None
    return workspace.get("name")


def _inviter_name(db: AnyDB, invite: dict) -> str | None:
    if invite.get("invited_by"):
        inviter = db.get(USERS, str(invite["invited_by"]))
        if inviter:
            return inviter.get("full_name") or inviter.get("username") or inviter.get("email")
    return invite.get("invited_by_email")


def _expire_if_stale(db: AnyDB, invite: dict) -> dict:
    """Mark a pending invite expired once its deadline passes, in place."""
    if invite.get("status") == "pending" and _is_expired(invite):
        invite["status"] = "expired"
        db.set(TEAM_INVITES, invite["id"], invite)
    return invite


# ─── Invite Management ───────────────────────────────

def create_invite(
    db: AnyDB,
    workspace_id: str,
    email: str,
    role: str = "member",
    invited_by: str | None = None,
    invited_by_email: str | None = None,
    reauth_token: str | None = None,
) -> dict:
    """Create a team invitation.

    Returns the invite plus the one-time ``invite_token`` (raw, shown once).
    The raw token is never stored: only its SHA-256 hash is kept, so a
    leaked row cannot be used to join. There is no mail transport in this
    app, so the token link the caller copies is the delivery mechanism.
    """
    email = (email or "").strip().lower()
    role = (role or "").strip().lower()
    if role not in INVITE_ROLES:
        from app.services.workspace_service import WorkspaceError

        _blocked(db, workspace_id, invited_by,
                 f"Blocked invite with role {role!r}")
        raise WorkspaceError(
            "Invites cannot grant the owner role", status_code=400
        )
    workspace = db.get(WORKSPACES, str(workspace_id))
    if workspace is None or workspace.get("deleted_at"):
        from app.services.workspace_service import WorkspaceError

        raise WorkspaceError("Workspace not found", status_code=404)
    if workspace.get("is_personal") or workspace.get("is_demo"):
        from app.services.workspace_service import WorkspaceError

        _blocked(db, workspace_id, invited_by,
                 "Blocked invite to a personal or demo workspace")
        raise WorkspaceError(
            "Members cannot be invited to a personal or demo workspace",
            status_code=400,
        )
    _check_invite_grant(db, workspace, invited_by, role, reauth_token)
    # Inviting an existing member is a role-change in disguise; refuse
    # it so admin can only be granted through the reauth role path.
    from app.services import auth_service

    existing_user = auth_service.get_user_by_email(db, email)
    if existing_user and _actor_role(db, workspace_id, existing_user["id"]):
        from app.services.workspace_service import WorkspaceError

        raise WorkspaceError(
            "That person is already a member. Change their role instead.",
            status_code=409,
        )

    # A live pending invite for the same email gets a fresh token and a
    # fresh 7 day window instead of a second row.
    for row in db.query(TEAM_INVITES, "email", email):
        if row.get("workspace_id") == workspace_id and row.get("status") == "pending":
            if _is_expired(row):
                row["status"] = "expired"
                db.set(TEAM_INVITES, row["id"], row)
                break
            _check_invite_caps(db, workspace_id, invited_by, new_row=False)
            token = secrets.token_urlsafe(32)
            row["token_hash"] = _hash_token(token)
            row["expires_at"] = _expiry_iso()
            row["role"] = role
            row["invited_by"] = invited_by
            row["invited_by_email"] = invited_by_email
            row["send_count"] = int(row.get("send_count") or 1) + 1
            row["last_sent_at"] = now_iso()
            db.set(TEAM_INVITES, row["id"], row)
            log_activity(db, workspace_id, "invite_resent", invited_by,
                         f"Resent invite for {email} as {role}")
            out = _public_invite(row)
            out["invite_token"] = token
            return out

    _check_invite_caps(db, workspace_id, invited_by, new_row=True)
    token = secrets.token_urlsafe(32)
    invite = {
        "id": new_id(),
        "workspace_id": workspace_id,
        "email": email,
        "role": role,
        "invited_by": invited_by,
        "invited_by_email": invited_by_email,
        "status": "pending",
        "token_hash": _hash_token(token),
        "created_at": now_iso(),
        "expires_at": _expiry_iso(),
        "send_count": 1,
        "last_sent_at": now_iso(),
    }
    db.add(TEAM_INVITES, invite)

    # Log activity
    log_activity(db, workspace_id, "invite_sent", invited_by, f"Invited {email} as {role}")

    out = _public_invite(invite)
    out["invite_token"] = token
    return out


def list_invites(db: AnyDB, workspace_id: str) -> list[dict]:
    """List all pending invitations for a workspace."""
    rows = db.query(TEAM_INVITES, "workspace_id", workspace_id)
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    out = []
    for r in rows:
        _expire_if_stale(db, r)
        if r.get("status") == "pending":
            out.append(_public_invite(r))
    return out


def get_invite_by_token(db: AnyDB, token: str) -> dict:
    """Preview an invite from its link token: workspace, inviter, role."""
    from app.services.workspace_service import WorkspaceError

    rows = db.query(TEAM_INVITES, "token_hash", _hash_token(token))
    invite = rows[0] if rows else None
    if not invite:
        raise WorkspaceError("Invite link not found", status_code=404)
    _expire_if_stale(db, invite)
    if invite.get("status") == "expired":
        raise WorkspaceError("This invite link has expired", status_code=410)
    if invite.get("status") != "pending":
        raise WorkspaceError("This invite was already used", status_code=410)

    if _workspace_name(db, invite["workspace_id"]) is None:
        raise WorkspaceError("This workspace no longer exists", status_code=410)
    out = _public_invite(invite)
    out["workspace_name"] = _workspace_name(db, invite["workspace_id"])
    out["invited_by_name"] = _inviter_name(db, invite)
    return out


def _resolve_invite_for_action(db: AnyDB, token: str, user: dict) -> dict:
    """Shared accept/decline checks: live token, email binding, expiry."""
    from app.services.workspace_service import WorkspaceError

    rows = db.query(TEAM_INVITES, "token_hash", _hash_token(token))
    invite = rows[0] if rows else None
    if not invite:
        raise WorkspaceError("Invite link not found", status_code=404)
    _expire_if_stale(db, invite)
    if invite.get("status") == "expired":
        raise WorkspaceError("This invite link has expired", status_code=410)
    if invite.get("status") != "pending":
        raise WorkspaceError("This invite was already used", status_code=410)
    user_email = (user.get("email") or "").strip().lower()
    if (invite.get("email") or "").strip().lower() != user_email:
        raise WorkspaceError(
            "This invite was sent to a different email address", status_code=403
        )
    return invite


def accept_invite_by_token(db: AnyDB, token: str, user: dict) -> dict:
    """Accept an invite via its link token. Bound to the invited email.

    The invite goes to a verified email only. One exception: a local
    password account has no mail verification, so presenting the
    invite link token (delivered to the invitee out of band) plus the
    matching account email is its verification proof, and the account
    is marked verified. An unverified external account must verify at
    its provider first; the token alone does not verify it.
    """
    from app.services.workspace_service import WorkspaceError

    invite = _resolve_invite_for_action(db, token, user)
    if not user.get("is_verified"):
        raw = db.get(USERS, str(user["id"])) or {}
        is_local_only = bool(raw.get("password_hash")) and not (
            raw.get("firebase_uid") or raw.get("oidc_sub")
        )
        if not is_local_only:
            raise WorkspaceError(
                "Verify your email address first, then accept the invite. "
                "Invites need a verified email.",
                status_code=403,
            )
        raw["is_verified"] = True
        db.set(USERS, str(user["id"]), raw)
        user["is_verified"] = True
    return _accept_invite_row(db, invite, user["id"])


def decline_invite_by_token(db: AnyDB, token: str, user: dict) -> dict:
    """Decline an invite via its link token. Bound to the invited email."""
    invite = _resolve_invite_for_action(db, token, user)
    invite["status"] = "declined"
    db.set(TEAM_INVITES, invite["id"], invite)
    log_activity(db, invite["workspace_id"], "invite_declined", user["id"],
                 f"Declined invite for {invite.get('email')}")
    return _public_invite(invite)


def decline_invite_by_id(db: AnyDB, invite_id: str, user: dict) -> dict:
    """Decline an invite by row id (the /invites/mine list has no token).

    Same checks as the token path: live invite, invited email matches.
    """
    from app.services.workspace_service import WorkspaceError

    invite = db.get(TEAM_INVITES, invite_id)
    if not invite:
        raise WorkspaceError("Invite not found", status_code=404)
    _expire_if_stale(db, invite)
    if invite.get("status") == "expired":
        raise WorkspaceError("This invite has expired", status_code=410)
    if invite.get("status") != "pending":
        raise WorkspaceError("This invite was already used", status_code=410)
    user_email = (user.get("email") or "").strip().lower()
    if (invite.get("email") or "").strip().lower() != user_email:
        raise WorkspaceError(
            "This invite was sent to a different email address", status_code=403
        )
    invite["status"] = "declined"
    db.set(TEAM_INVITES, invite["id"], invite)
    log_activity(db, invite["workspace_id"], "invite_declined", user["id"],
                 f"Declined invite for {invite.get('email')}")
    return _public_invite(invite)


def _accept_invite_row(db: AnyDB, invite: dict, user_id: str) -> dict:
    """Create the membership for a checked invite row (single use)."""
    from app.services.workspace_service import WorkspaceError

    workspace = db.get(WORKSPACES, str(invite["workspace_id"]))
    if workspace is None or workspace.get("deleted_at"):
        raise WorkspaceError("This workspace no longer exists", status_code=410)
    if workspace.get("is_personal") or workspace.get("is_demo"):
        raise WorkspaceError(
            "Members cannot join a personal or demo workspace", status_code=400
        )
    if invite.get("role") not in INVITE_ROLES:
        _blocked(db, invite["workspace_id"], user_id,
                 f"Blocked invite accept with role {invite.get('role')!r}")
        raise WorkspaceError("Invites cannot grant the owner role", status_code=400)
    # Already a member: the invite is spent, no duplicate row.
    for row in db.query(WORKSPACE_MEMBERS, "workspace_id", invite["workspace_id"]):
        if str(row.get("user_id")) == str(user_id):
            invite["status"] = "accepted"
            db.set(TEAM_INVITES, invite["id"], invite)
            return row

    membership = {
        "id": new_id(),
        "workspace_id": invite["workspace_id"],
        "user_id": user_id,
        "role": invite.get("role", "member"),
        "created_at": now_iso(),
    }
    db.add(WORKSPACE_MEMBERS, membership)

    invite["status"] = "accepted"
    db.set(TEAM_INVITES, invite["id"], invite)

    log_activity(db, invite["workspace_id"], "member_joined", user_id,
                 f"Accepted invite as {invite.get('role', 'member')}")
    return membership


def list_invites_for_user(db: AnyDB, email: str) -> list[dict]:
    """Pending invites addressed to one email, with the workspace name."""
    email = (email or "").strip().lower()
    rows = db.query(TEAM_INVITES, "email", email)
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    out = []
    for r in rows:
        _expire_if_stale(db, r)
        if r.get("status") != "pending":
            continue
        item = _public_invite(r)
        item["workspace_name"] = _workspace_name(db, r["workspace_id"])
        item["invited_by_name"] = _inviter_name(db, r)
        out.append(item)
    return out


def accept_invite(db: AnyDB, invite_id: str, user: dict) -> dict:
    """Accept a team invitation by row id (legacy endpoint).

    Same checks as the token path: the invite must be live and the
    accepting account email must match the invited email.
    """
    from app.services.workspace_service import WorkspaceError

    invite = db.get(TEAM_INVITES, invite_id)
    if not invite:
        raise WorkspaceError("Invite not found or already used", status_code=404)
    _expire_if_stale(db, invite)
    if invite.get("status") == "expired":
        raise WorkspaceError("This invite has expired", status_code=410)
    if invite.get("status") != "pending":
        raise WorkspaceError("Invite not found or already used", status_code=404)
    user_email = (user.get("email") or "").strip().lower()
    if (invite.get("email") or "").strip().lower() != user_email:
        raise WorkspaceError(
            "This invite was sent to a different email address", status_code=403
        )
    # Accepting by id needs no token, so the email itself must be
    # verified. Otherwise anyone who registered the invited address
    # unverified could take the seat. Local accounts verify through
    # the invite link token instead (accept_invite_by_token).
    if not user.get("is_verified"):
        raise WorkspaceError(
            "Verify your email address first, then accept the invite. "
            "Invites need a verified email.",
            status_code=403,
        )
    return _accept_invite_row(db, invite, user["id"])


def _check_invite_manage(db, workspace_id, invite, actor_id, reauth_token=None,
                         *, resend: bool = False) -> None:
    """Admin invites are owner-managed: an admin cannot resend one
    (that hands them a fresh admin link) or revoke one. Resending an
    admin invite also needs fresh reauth, like creating it."""
    from app.services.workspace_service import WorkspaceError

    if actor_id is None:
        return
    actor_role = _actor_role(db, workspace_id, actor_id)
    if actor_role not in ("owner", "admin"):
        _blocked(db, workspace_id, actor_id, "Blocked invite management by non-admin")
        raise WorkspaceError(
            "Only workspace owners and admins can manage invites", status_code=403
        )
    if invite.get("role") == "admin" and actor_role != "owner":
        _blocked(db, workspace_id, actor_id,
                 "Blocked admin managing an admin invite")
        raise WorkspaceError(
            "Only the workspace owner can manage an admin invite",
            status_code=403,
        )
    if resend and invite.get("role") == "admin":
        workspace = db.get(WORKSPACES, str(workspace_id)) or {"id": workspace_id}
        _check_invite_grant(db, workspace, actor_id, "admin", reauth_token)


def cancel_invite(db: AnyDB, workspace_id: str, invite_id: str, actor_id=None) -> None:
    """Revoke a pending invitation. The invite must belong to the
    workspace. The token hash is dropped too, so the copied link is
    dead even if a status check is ever missed. Revoking twice is a
    no-op; an accepted invite cannot be revoked (remove the member)."""
    from app.services.workspace_service import WorkspaceError

    invite = db.get(TEAM_INVITES, invite_id)
    if not invite or str(invite.get("workspace_id")) != str(workspace_id):
        raise WorkspaceError("Invite not found", status_code=404)
    _check_invite_manage(db, workspace_id, invite, actor_id)
    if invite.get("status") == "cancelled":
        return
    _expire_if_stale(db, invite)
    if invite.get("status") != "pending":
        raise WorkspaceError(
            f"This invite is {invite.get('status')} and cannot be revoked",
            status_code=400,
        )
    invite["status"] = "cancelled"
    invite["token_hash"] = None
    db.set(TEAM_INVITES, invite_id, invite)
    log_activity(db, workspace_id, "invite_revoked", actor_id,
                 f"Revoked invite for {invite.get('email')}")


def resend_invite(db: AnyDB, workspace_id: str, invite_id: str, actor_id=None,
                  reauth_token: str | None = None) -> dict:
    """Issue a fresh link for a pending (or just-expired) invite.

    Only the newest link works: the old token hash is replaced, the
    7 day window restarts, and the raw token is returned once, same
    as create. A revoked, declined or accepted invite stays dead;
    invite the person again instead."""
    from app.services.workspace_service import WorkspaceError

    invite = db.get(TEAM_INVITES, invite_id)
    if not invite or str(invite.get("workspace_id")) != str(workspace_id):
        raise WorkspaceError("Invite not found", status_code=404)
    _check_invite_manage(db, workspace_id, invite, actor_id, reauth_token,
                         resend=True)
    _check_invite_caps(db, workspace_id, actor_id, new_row=False)
    _expire_if_stale(db, invite)
    if invite.get("status") not in ("pending", "expired"):
        raise WorkspaceError(
            f"This invite is {invite.get('status')} and cannot be resent. "
            "Send a new invite instead.",
            status_code=400,
        )
    token = secrets.token_urlsafe(32)
    invite["token_hash"] = _hash_token(token)
    invite["expires_at"] = _expiry_iso()
    invite["status"] = "pending"
    invite["send_count"] = int(invite.get("send_count") or 1) + 1
    invite["last_sent_at"] = now_iso()
    if actor_id is not None:
        invite["invited_by"] = actor_id
    db.set(TEAM_INVITES, invite_id, invite)
    log_activity(db, workspace_id, "invite_resent", actor_id,
                 f"Resent invite for {invite.get('email')}")
    out = _public_invite(invite)
    out["invite_token"] = token
    return out


# ─── Role Management ─────────────────────────────────

async def update_member_role(
    db: AnyDB,
    workspace_id: str,
    user_id: str,
    new_role: str,
    updated_by: str | None = None,
    reauth_token: str | None = None,
) -> dict:
    """Update a member's role. Delegates to workspace_service so the
    team path and the workspace path can never drift: owner-only
    admin grant with reauth, no self-change, no peer-admin changes."""
    from app.core.enums import MembershipRole
    from app.services import workspace_service
    from app.services.workspace_service import WorkspaceError

    role = (new_role or "").strip().lower()
    if role not in INVITE_ROLES:
        _blocked(db, workspace_id, updated_by,
                 f"Blocked setting role to {role!r}")
        raise WorkspaceError(
            "Role cannot be set to owner here; transfer ownership instead",
            status_code=400,
        )
    workspace = db.get(WORKSPACES, str(workspace_id))
    if workspace is None or workspace.get("deleted_at"):
        raise WorkspaceError("Workspace not found", status_code=404)
    return await workspace_service.update_member_role(
        db, workspace, user_id, MembershipRole(role),
        actor_id=updated_by, reauth_token=reauth_token,
    )

def get_member_permissions(role: str) -> dict:
    """Get permissions for a role."""
    permissions = {
        "owner": {
            "manage_workspace": True,
            "manage_members": True,
            "manage_billing": True,
            "create_agents": True,
            "delete_agents": True,
            "run_workflows": True,
            "manage_providers": True,
            "view_telemetry": True,
            "manage_api_keys": True,
        },
        "admin": {
            "manage_workspace": False,
            "manage_members": True,
            "manage_billing": False,
            "create_agents": True,
            "delete_agents": True,
            "run_workflows": True,
            "manage_providers": True,
            "view_telemetry": True,
            "manage_api_keys": True,
        },
        "member": {
            "manage_workspace": False,
            "manage_members": False,
            "manage_billing": False,
            "create_agents": True,
            "delete_agents": False,
            "run_workflows": True,
            "manage_providers": False,
            "view_telemetry": True,
            "manage_api_keys": False,
        },
        "viewer": {
            "manage_workspace": False,
            "manage_members": False,
            "manage_billing": False,
            "create_agents": False,
            "delete_agents": False,
            "run_workflows": False,
            "manage_providers": False,
            "view_telemetry": True,
            "manage_api_keys": False,
        },
    }
    return permissions.get(role, permissions["viewer"])


# ─── Activity Feed ───────────────────────────────────

def log_activity(
    db: AnyDB,
    workspace_id: str,
    action: str,
    user_id: str | None = None,
    details: str | None = None,
) -> dict:
    """Log an activity event."""
    entry = {
        "id": new_id(),
        "workspace_id": workspace_id,
        "action": action,
        "user_id": user_id,
        "details": details,
        "created_at": now_iso(),
    }
    db.add(ACTIVITY_LOG, entry)
    from app.services import audit_service

    audit_service.record_security_event(
        db, f"member.{action}",
        user_id=str(user_id) if user_id else None,
        workspace_id=str(workspace_id),
        resource_type="workspace_member",
        details={"summary": details},
    )
    return entry


def get_activity_feed(
    db: AnyDB,
    workspace_id: str,
    limit: int = 50,
) -> list[dict]:
    """Get recent activity for a workspace."""
    rows = db.query(ACTIVITY_LOG, "workspace_id", workspace_id)
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows[:limit]


def get_activity_stats(db: AnyDB, workspace_id: str) -> dict:
    """Get activity statistics for a workspace."""
    rows = db.query(ACTIVITY_LOG, "workspace_id", workspace_id)
    
    actions = {}
    for row in rows:
        action = row.get("action", "unknown")
        actions[action] = actions.get(action, 0) + 1
    
    return {
        "total_events": len(rows),
        "by_action": actions,
    }
