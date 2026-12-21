"""Workspace service - CRUD, membership management, slug generation (Firestore)."""

import asyncio
import re
from datetime import datetime, timedelta, timezone

from app.core.collections import (
    ACTIVITY_LOG,
    AGENTS,
    API_KEYS,
    AGENT_TEAMS,
    ARTIFACTS,
    CONNECTOR_CONNECTIONS,
    CUSTOM_MCP_SERVERS,
    EVAL_RUNS,
    EVAL_SUITES,
    LLM_CALLS,
    MEMBERS,
    MEMORY,
    ORCHESTRATORS,
    PROMPTS,
    RUN_QUEUE,
    RUN_SCHEDULES,
    RUNS,
    SECRETS,
    SUBSCRIPTIONS,
    TEAM_INVITES,
    TOKENS,
    TOOLS,
    WORKFLOW_EXECUTIONS,
    WORKFLOWS,
    WORKSPACE_PROVIDER_CONFIGS,
    WORKSPACES,
)
from app.core.config import settings
from app.core.db import AnyDB, new_id, now_iso, stamp
from app.core.enums import MembershipRole
from app.schemas.workspace import WorkspaceCreate, WorkspaceMemberAdd, WorkspaceUpdate
from app.services import auth_service

# Local mode's single workspace slug. Multi-tenancy is preserved in shared
# mode; local mode just collapses to this one auto-created workspace.
LOCAL_WORKSPACE_SLUG = "local"

# Every signed-in user owns exactly one Personal workspace: it is the
# landing/default workspace, created on first access if missing. The
# is_personal flag marks it so a rename does not lose it; workspaces
# created before the flag existed are recognised by name + owner.
PERSONAL_WORKSPACE_NAME = "Personal"

# Ownership transfer is never instant: the new owner must accept
# within 7 days, then a 24 hour cooling period runs during which the
# current owner (or the new owner) can cancel. Only after accept plus
# cooling does ownership move, completed lazily on next workspace
# access. Until then the current owner stays owner and the new owner
# gets no owner powers.
TRANSFER_ACCEPT_DAYS = 7
TRANSFER_COOLING_HOURS = 24
TRANSFER_MAX_ATTEMPTS_PER_DAY = 5


class WorkspaceError(Exception):
    """Base workspace error."""

    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


class WorkspaceNotFoundError(WorkspaceError):
    def __init__(self):
        super().__init__("Workspace not found", status_code=404)


class WorkspaceAccessDeniedError(WorkspaceError):
    def __init__(self):
        super().__init__("Access denied to this workspace", status_code=403)


class WorkspaceSlugTakenError(WorkspaceError):
    def __init__(self):
        super().__init__("This workspace slug is already taken", status_code=409)


class MembershipNotFoundError(WorkspaceError):
    def __init__(self):
        super().__init__("User is not a member of this workspace", status_code=404)


# ─── Helpers ──────────────────────────────────────────


def generate_slug(name: str) -> str:
    """Generate a URL-safe slug from a workspace name."""
    slug = name.lower().strip()
    slug = re.sub(r"[^a-z0-9-]", "-", slug)
    slug = re.sub(r"-+", "-", slug)
    slug = slug.strip("-")
    return slug[:128] or "workspace"


def ensure_unique_slug(db: AnyDB, slug: str, exclude_id: str | None = None) -> str:
    """Ensure a slug is unique by appending a suffix if needed."""
    original_slug = slug
    counter = 0
    while True:
        existing = None
        for row in db.query(WORKSPACES, "slug", slug):
            if not row.get("deleted_at"):
                existing = row
                break
        if existing is None:
            return slug
        if exclude_id and existing["id"] == exclude_id:
            return slug
        counter += 1
        slug = f"{original_slug}-{counter}"


async def get_workspace_membership(
    db: AnyDB, user_id: str, workspace_id: str
) -> dict | None:
    """Get a user's membership in a workspace."""
    for row in db.query(MEMBERS, "workspace_id", str(workspace_id)):
        if str(row.get("user_id") or "") == str(user_id):
            return row
    return None


async def get_user_workspace_ids(db: AnyDB, user_id: str) -> list[str]:
    """Workspace ids the user is a member of.

    The public demo workspace is never a membership, so it is not in
    this list: its costs stay out of every user's own-workspace totals.
    Used to scope cost reads to the caller (T1).
    """
    rows = db.query(MEMBERS, "user_id", str(user_id))
    return [str(r["workspace_id"]) for r in rows if r.get("workspace_id")]


_ROLE_RANK = {"viewer": 0, "member": 1, "admin": 2, "owner": 3}


def _log(db: AnyDB, workspace_id, action: str, actor_id, details: str) -> None:
    """Audit entry for a membership change. Same activity_log rows the
    team feed reads, so remove/role/transfer/leave show up next to
    invite events instead of vanishing."""
    db.add(ACTIVITY_LOG, {
        "id": new_id(),
        "workspace_id": str(workspace_id),
        "action": action,
        "user_id": str(actor_id) if actor_id else None,
        "details": details,
        "created_at": now_iso(),
    })
    from app.services import audit_service

    audit_service.record_security_event(
        db, f"member.{action}",
        user_id=str(actor_id) if actor_id else None,
        workspace_id=str(workspace_id),
        resource_type="workspace_member",
        details={"summary": details},
    )


def _blocked(db: AnyDB, workspace_id, actor_id, details: str) -> None:
    """Audit a blocked escalation attempt. Blocked tries are part of
    the security story, not just successful changes."""
    _log(db, workspace_id, "escalation_blocked", actor_id, details)


def _require_reauth(db, workspace, actor_id, purpose: str, token) -> None:
    from app.services import account_security_service

    try:
        account_security_service.require_purpose_reauth(db, actor_id, purpose, token)
    except account_security_service.AccountSecurityError:
        _blocked(
            db, workspace["id"], actor_id,
            f"Blocked {purpose} without fresh reauthentication",
        )
        raise WorkspaceError(
            "Confirm it is you again before this change. "
            "A signed-in session alone is not enough.",
            status_code=403,
        )


def _member_label(db: AnyDB, user_id) -> str:
    user = auth_service.get_user_by_id(db, str(user_id)) or {}
    return user.get("email") or user.get("username") or str(user_id)


async def _check_actor_can_manage(
    db, workspace, actor_id, target, new_role: str | None = None
) -> dict | None:
    """Who may remove or re-role whom: the owner manages everyone, an
    admin manages members and viewers only, and nobody manages
    themselves here (leaving is its own action). Only the owner can
    grant admin (or owner, which only transfer does): an admin cannot
    promote anyone to admin, demote or remove a peer admin or the
    owner, or promote themselves. actor_id None is the trusted
    internal caller (account deletion). Instance superusers keep
    their support bypass; every blocked attempt is audit logged.
    Returns the actor membership row (None for internal/superuser)."""
    if actor_id is None:
        return None
    if target is not None and str(actor_id) == str(target.get("user_id")):
        _blocked(db, workspace["id"], actor_id,
                 "Blocked changing own role or removing self")
        raise WorkspaceError(
            "You cannot change your own role or remove yourself. "
            "Use Leave workspace instead.",
            status_code=400,
        )
    actor = await get_workspace_membership(db, str(actor_id), workspace["id"])
    if actor is None:
        actor_user = auth_service.get_user_by_id(db, str(actor_id)) or {}
        if actor_user.get("is_superuser"):
            return None
    if actor is None or _ROLE_RANK.get(actor.get("role"), -1) < 2:
        _blocked(db, workspace["id"], actor_id,
                 "Blocked member management by non-admin")
        raise WorkspaceError(
            "Only workspace owners and admins can manage members",
            status_code=403,
        )
    if actor.get("role") != "owner":
        if new_role in ("admin", "owner"):
            _blocked(
                db, workspace["id"], actor_id,
                f"Blocked admin granting {new_role} "
                f"to {_member_label(db, target.get('user_id')) if target else 'a new member'}",
            )
            raise WorkspaceError(
                "Only the workspace owner can grant admin access",
                status_code=403,
            )
        if target is not None and _ROLE_RANK.get(target.get("role"), -1) >= 2:
            _blocked(db, workspace["id"], actor_id,
                     "Blocked admin removing or re-roling a peer admin or the owner")
            raise WorkspaceError(
                "Only the workspace owner can remove or change the role of an admin",
                status_code=403,
            )
    return actor


def _cancel_pending_invites_for(db: AnyDB, workspace_id, user_id) -> None:
    """A removed or departed member must not walk back in on an old
    pending invite addressed to their email."""
    user = auth_service.get_user_by_id(db, str(user_id)) or {}
    email = (user.get("email") or "").strip().lower()
    if not email:
        return
    for row in db.query(TEAM_INVITES, "email", email):
        if str(row.get("workspace_id")) == str(workspace_id) and row.get("status") == "pending":
            row["status"] = "cancelled"
            row["token_hash"] = None
            db.set(TEAM_INVITES, row["id"], row)


# ─── CRUD Operations ─────────────────────────────────


async def create_workspace(
    db: AnyDB, workspace_in: WorkspaceCreate, owner: dict
) -> dict:
    """Create a new workspace and add the owner as an OWNER member.

    The workspace is stamped with the capped default budget ($10/month,
    hard limit) so a new workspace can never spend without limit on the
    instance-wide provider key. The owner can change it from the Budget
    page. Workspaces created before the cap keep the legacy unlimited
    default (see budget_service.get_budget_settings).
    """
    from app.services.budget_service import DEFAULT_BUDGET

    slug = ensure_unique_slug(db, workspace_in.slug or generate_slug(workspace_in.name))

    workspace = stamp({
        "name": workspace_in.name,
        "slug": slug,
        "description": workspace_in.description,
        "owner_id": owner["id"],
        "settings": {"budget": DEFAULT_BUDGET.copy()},
        "member_count": 1,
    })
    db.add(WORKSPACES, workspace)

    membership = stamp({
        "workspace_id": workspace["id"],
        "user_id": owner["id"],
        "role": MembershipRole.OWNER.value,
    })
    db.add(MEMBERS, membership)

    return workspace


async def get_or_create_default_workspace(
    db: AnyDB, owner: dict
) -> dict:
    """Return local mode's single workspace, creating it on first use.

    The workspace has slug ``"local"`` and the caller as OWNER (with a
    membership row, so normal list/member flows see it). The id is a
    generated UUID; only the slug is fixed. Shared mode never calls this.
    """
    existing = await get_workspace_by_slug(db, LOCAL_WORKSPACE_SLUG)
    if existing is not None:
        return existing
    return await create_workspace(
        db,
        WorkspaceCreate(
            name="Local Workspace",
            slug=LOCAL_WORKSPACE_SLUG,
            description="Default workspace for local mode",
        ),
        owner,
    )


async def get_workspace_by_id(db: AnyDB, workspace_id: str) -> dict | None:
    """Get a workspace by ID."""
    workspace = db.get(WORKSPACES, str(workspace_id))
    if workspace is None or workspace.get("deleted_at"):
        return None
    # A transfer whose cooling period has run completes on next
    # access; there is no background job to depend on.
    maybe_complete_transfer(db, workspace)
    workspace["member_count"] = _member_count(db, workspace["id"])
    return workspace


async def get_workspace_by_slug(db: AnyDB, slug: str) -> dict | None:
    """Get a workspace by slug."""
    for row in db.query(WORKSPACES, "slug", slug):
        if not row.get("deleted_at"):
            row["member_count"] = _member_count(db, row["id"])
            return row
    return None


def _member_count(db: AnyDB, workspace_id: str) -> int:
    return len(db.query(MEMBERS, "workspace_id", workspace_id))


def _is_personal_workspace(row: dict, user: dict) -> bool:
    """True when row is this user's own Personal workspace.

    The is_personal flag is the durable mark. Rows created before the
    flag existed carry no flag, so an owned workspace named "Personal"
    also counts (and gets the flag backfilled by
    ensure_personal_workspace). A workspace someone else owns never
    counts, even if it is named Personal.
    """
    if row.get("is_demo"):
        return False
    if str(row.get("owner_id") or "") != str(user.get("id") or ""):
        return False
    return bool(row.get("is_personal")) or row.get("name") == PERSONAL_WORKSPACE_NAME


_personal_locks: dict[str, asyncio.Lock] = {}


async def ensure_personal_workspace(
    db: AnyDB, user: dict, rows: list[dict] | None = None
) -> dict:
    """Return the user's Personal workspace, creating it once if missing.

    Idempotent: repeat calls find the existing Personal workspace (by
    flag, or by name + owner for pre-flag rows) and create nothing.
    A per-user lock stops two concurrent first calls creating two
    Personals; the loser re-reads inside the lock and finds the
    winner's row. Single-process app, same pattern as gallery clone.
    """
    lock = _personal_locks.setdefault(str(user.get("id") or ""), asyncio.Lock())
    async with lock:
        return await _ensure_personal_workspace_locked(db, user, rows)


async def _ensure_personal_workspace_locked(
    db: AnyDB, user: dict, rows: list[dict] | None = None
) -> dict:
    # Re-read directly (never via list_user_workspaces, which calls
    # back into ensure and would deadlock on the lock): the caller's
    # rows may predate a concurrent create, and the lock only
    # deduplicates if the loser sees the winner's row.
    member_ws = {
        str(r["workspace_id"])
        for r in db.query(MEMBERS, "user_id", user["id"])
        if r.get("workspace_id")
    }
    fresh = [
        r for r in db.query(WORKSPACES)
        if not r.get("deleted_at") and r["id"] in member_ws
    ]
    for row in fresh:
        if _is_personal_workspace(row, user):
            rows = [row]
            break
    else:
        if rows is None:
            rows = fresh
    for row in rows:
        if _is_personal_workspace(row, user):
            if not row.get("is_personal"):
                row["is_personal"] = True
                # member_count/role are list-only fields load_rows
                # stamps on; do not persist them on the workspace row.
                stored = {
                    k: v for k, v in row.items()
                    if k not in ("member_count", "role")
                }
                db.set(WORKSPACES, row["id"], stored)
            return row
    workspace = await create_workspace(
        db, WorkspaceCreate(name=PERSONAL_WORKSPACE_NAME), owner=user
    )
    workspace["is_personal"] = True
    db.set(WORKSPACES, workspace["id"], workspace)
    return workspace


async def list_user_workspaces(
    db: AnyDB, user: dict, page: int = 1, page_size: int = 50
) -> tuple[list[dict], int]:
    """List all workspaces the user has access to.

    A signed-in user with no Personal workspace yet gets one created
    on first access, the same lazy pattern local mode already uses
    for its default workspace. That covers fresh accounts and older
    accounts that only have a seeded or team workspace. A signed-in
    user always lands on Personal, never on the public demo, and the
    demo never appears in this list.
    """
    if settings.is_local_mode:
        # First access creates the default workspace (with OWNER membership),
        # so the list below always contains exactly it.
        await get_or_create_default_workspace(db, user)

    def load_rows() -> list[dict]:
        member_rows = db.query(MEMBERS, "user_id", user["id"])
        role_by_ws = {str(r["workspace_id"]): r.get("role") for r in member_rows}
        ws_ids = set(role_by_ws)

        # The public demo workspace is never a membership: guests reach
        # it only through GET /demo/workspace. A stale membership row
        # (left behind by an old seed or a reset) used to surface it
        # here too, so /workspaces listed "Demo Workspace" twice.
        # Filter it out unless the user owns it (their own seeded copy
        # has no is_demo flag).
        user_id = str(user.get("id") or "")
        rows = [
            r
            for r in db.query(WORKSPACES)
            if not r.get("deleted_at")
            and r["id"] in ws_ids
            and not (r.get("is_demo") and str(r.get("owner_id") or "") != user_id)
        ]
        rows.sort(key=lambda r: (r.get("updated_at") or "", r.get("created_at") or ""), reverse=True)
        # Personal is pinned first: sorted by updated_at alone, an old
        # Personal fell off the first page once the user had more
        # workspaces than the page size, and the switcher lost it.
        rows.sort(key=lambda r: 0 if _is_personal_workspace(r, user) else 1)
        for r in rows:
            r["member_count"] = _member_count(db, r["id"])
            r["role"] = role_by_ws.get(r["id"])
        return rows

    rows = load_rows()
    if not settings.is_local_mode and not any(
        _is_personal_workspace(r, user) for r in rows
    ):
        # No Personal workspace yet. That covers a fresh account (no
        # memberships at all) and an older account that only has a
        # seeded or team workspace: both must land on Personal, never
        # on whatever workspace happened to exist first. Other
        # workspaces stay untouched and switchable.
        await ensure_personal_workspace(db, user, rows)
        rows = load_rows()

    total = len(rows)
    start = (page - 1) * page_size
    return rows[start : start + page_size], total


def pick_default_workspace(workspaces: list[dict]) -> dict | None:
    """The stable default workspace: Personal, else the oldest own non-demo one.

    The list arrives sorted by updated_at DESC, so taking the first row
    made the default flip whenever any workspace was touched - the
    dashboard showed a different workspace's numbers from one load to
    the next. The oldest own workspace (usually "Personal", created at
    registration) never moves, so it is the default. A demo workspace is
    never the default: the public demo carries is_demo, and a user-seeded
    copy has no flag but is always named "Demo Workspace" by the seeder.
    If every workspace is a demo, there is no default for a signed-in
    user: returns None, and callers land on Personal instead
    (list_user_workspaces creates it on first access).
    """
    if not workspaces:
        return None
    own = [
        w for w in workspaces
        if not w.get("is_demo") and w.get("name") != "Demo Workspace"
    ]
    if not own:
        return None
    # Personal always wins, even when an older seeded or team
    # workspace exists: the default is Personal by rule, not by age.
    personal = [
        w for w in own
        if (w.get("is_personal") or w.get("name") == PERSONAL_WORKSPACE_NAME)
        and w.get("role") in (None, "owner")
    ]
    if personal:
        return min(personal, key=lambda w: (w.get("created_at") or "", w.get("id") or ""))
    return min(own, key=lambda w: (w.get("created_at") or "", w.get("id") or ""))


async def update_workspace(
    db: AnyDB, workspace: dict, workspace_in: WorkspaceUpdate
) -> dict:
    """Update a workspace."""
    update_data = workspace_in.model_dump(exclude_unset=True)

    if "slug" in update_data and update_data["slug"] != workspace["slug"]:
        update_data["slug"] = ensure_unique_slug(db, update_data["slug"], exclude_id=workspace["id"])

    for field, value in update_data.items():
        workspace[field] = value

    db.set(WORKSPACES, workspace["id"], workspace)
    return workspace


async def delete_workspace(db: AnyDB, workspace: dict) -> None:
    """Soft-delete a workspace.

    Child run schedules are retired with it: without this, a schedule
    keeps firing runs (and spending) into a workspace the user can no
    longer see or disable. The scheduler tick also skips schedules on
    deleted workspaces, so a schedule created before this cascade
    existed still cannot fire.

    Every other child row goes with it too (agents, tools, prompts,
    runs, the cost ledger, memories, secrets, artifacts, teams,
    orchestrators, workflows, evals, webhook subscriptions): they used
    to stay live and listable after the workspace was gone.
    """
    if workspace.get("is_personal"):
        raise WorkspaceError(
            "Personal workspace cannot be deleted. It is your default "
            "workspace; delete or leave your other workspaces instead.",
            status_code=400,
        )
    deleted_at = now_iso()
    workspace["deleted_at"] = deleted_at
    db.set(WORKSPACES, workspace["id"], workspace)
    # Secrets-bearing rows are hard-deleted, not soft-deleted: a
    # connector credential or MCP secret must not sit in the store
    # after its workspace is gone.
    for collection in (CONNECTOR_CONNECTIONS, CUSTOM_MCP_SERVERS, SECRETS):
        for row in db.query(collection, "workspace_id", str(workspace["id"])):
            db.delete(collection, row["id"])
    # Invites and memberships die with the workspace: a pending invite
    # must never create a membership in a deleted workspace.
    for collection in (TEAM_INVITES, MEMBERS):
        for row in db.query(collection, "workspace_id", str(workspace["id"])):
            db.delete(collection, row["id"])
    for schedule in db.query(RUN_SCHEDULES, "workspace_id", str(workspace["id"])):
        if schedule.get("deleted_at"):
            continue
        schedule["enabled"] = False
        schedule["deleted_at"] = deleted_at
        schedule["last_error"] = "workspace is deleted"
        schedule["updated_at"] = deleted_at
        db.set(RUN_SCHEDULES, schedule["id"], schedule)
    # Queued durable jobs die with the workspace too: recovery must
    # never dispatch work into a deleted workspace. A running job's
    # worker keeps its lease row fenced by owner, so marking it
    # cancelled here cannot be overwritten by its finish write.
    for job in db.query(RUN_QUEUE, "workspace_id", str(workspace["id"])):
        if job.get("status") in ("queued", "running"):
            job["status"] = "cancelled"
            job["lease_owner"] = None
            job["lease_expires_at"] = None
            job["last_error"] = "workspace is deleted"
            db.set(RUN_QUEUE, job["id"], job)
    for collection in _CHILD_COLLECTIONS:
        for row in db.query(collection, "workspace_id", str(workspace["id"])):
            if row.get("deleted_at"):
                continue
            row["deleted_at"] = deleted_at
            row["updated_at"] = deleted_at
            db.set(collection, row["id"], row)


# Child rows that belong to a workspace and die with it. Schedules are
# retired separately above (they also get disabled and an error note).
_CHILD_COLLECTIONS = (
    AGENTS,
    TOOLS,
    PROMPTS,
    RUNS,
    LLM_CALLS,
    MEMORY,
    ARTIFACTS,
    AGENT_TEAMS,
    ORCHESTRATORS,
    WORKFLOWS,
    WORKFLOW_EXECUTIONS,
    WORKSPACE_PROVIDER_CONFIGS,
    TOKENS,
    EVAL_SUITES,
    EVAL_RUNS,
    SUBSCRIPTIONS,
)


# ─── Membership Operations ───────────────────────────


async def add_member(
    db: AnyDB, workspace: dict, member_in: WorkspaceMemberAdd, actor_id=None,
    reauth_token: str | None = None,
) -> dict:
    """Add a member to a workspace. Admins add viewers/members only;
    adding an admin is owner-only and needs fresh reauthentication.
    Personal and demo workspaces take no added members."""
    if member_in.role == MembershipRole.OWNER:
        _blocked(db, workspace["id"], actor_id, "Blocked adding a member as owner")
        raise WorkspaceError(
            "Members cannot be added as owner; transfer ownership instead",
            status_code=400,
        )
    if workspace.get("is_personal") or workspace.get("is_demo"):
        raise WorkspaceError(
            "Members cannot be added to a personal or demo workspace",
            status_code=400,
        )
    await _check_actor_can_manage(
        db, workspace, actor_id,
        {"user_id": str(member_in.user_id), "role": "viewer"},
        new_role=member_in.role.value,
    )
    if member_in.role == MembershipRole.ADMIN and actor_id is not None:
        _require_reauth(db, workspace, actor_id, "admin_grant", reauth_token)
    user = auth_service.get_user_by_id(db, member_in.user_id)
    if user is None:
        raise WorkspaceError("User not found", status_code=404)

    existing = await get_workspace_membership(db, member_in.user_id, workspace["id"])
    if existing:
        raise WorkspaceError("User is already a member of this workspace", status_code=409)

    membership = stamp({
        "workspace_id": workspace["id"],
        "user_id": str(member_in.user_id),
        "role": member_in.role.value,
    })
    db.add(MEMBERS, membership)
    _log(db, workspace["id"], "member_added", actor_id,
         f"Added {_member_label(db, member_in.user_id)} as {member_in.role.value}")
    return membership


async def update_member_role(
    db: AnyDB,
    workspace: dict,
    user_id: str,
    new_role: MembershipRole,
    actor_id=None,
    reauth_token: str | None = None,
) -> dict:
    """Update a member's role. Granting admin is owner-only and needs
    fresh reauthentication; demotion needs neither. The last owner
    can never be demoted here, ownership moves by transfer only."""
    if new_role == MembershipRole.OWNER:
        _blocked(db, workspace["id"], actor_id, "Blocked setting role to owner directly")
        raise WorkspaceError(
            "Role cannot be set to owner here; transfer ownership instead",
            status_code=400,
        )
    membership = await get_workspace_membership(db, user_id, workspace["id"])
    if membership is None:
        raise MembershipNotFoundError()

    if membership.get("role") == MembershipRole.OWNER.value:
        _blocked(db, workspace["id"], actor_id, "Blocked changing the owner role")
        raise WorkspaceError("Cannot change the owner's role", status_code=400)
    await _check_actor_can_manage(
        db, workspace, actor_id, membership, new_role=new_role.value
    )
    if (
        new_role == MembershipRole.ADMIN
        and membership.get("role") != MembershipRole.ADMIN.value
        and actor_id is not None
    ):
        _require_reauth(db, workspace, actor_id, "admin_grant", reauth_token)

    old_role = membership.get("role")
    membership["role"] = new_role.value
    db.set(MEMBERS, membership["id"], membership)
    _log(db, workspace["id"], "role_changed", actor_id,
         f"Changed {_member_label(db, user_id)} from {old_role} to {new_role.value}")
    return membership


async def remove_member(db: AnyDB, workspace: dict, user_id: str, actor_id=None) -> None:
    """Remove a member from a workspace. Access ends on their next
    request: every surface re-checks membership per call, so their
    session and their (user-scoped) API keys stop reaching this
    workspace at once while their own Personal workspace is untouched.
    Pending invites to their email are cancelled so they cannot
    rejoin on an old link."""
    membership = await get_workspace_membership(db, user_id, workspace["id"])
    if membership is None:
        raise MembershipNotFoundError()

    if membership.get("role") == MembershipRole.OWNER.value:
        _blocked(db, workspace["id"], actor_id, "Blocked removing the workspace owner")
        raise WorkspaceError("Cannot remove the workspace owner", status_code=400)
    await _check_actor_can_manage(db, workspace, actor_id, membership)

    label = _member_label(db, user_id)
    _cancel_transfer_for_departing(db, workspace, user_id, actor_id)
    db.delete(MEMBERS, membership["id"])
    _cancel_pending_invites_for(db, workspace["id"], user_id)
    _log(db, workspace["id"], "member_removed", actor_id,
         f"Removed {label} (was {membership.get('role')})")


async def leave_workspace(db: AnyDB, workspace: dict, user_id: str) -> None:
    """Leave a workspace you belong to. The owner cannot leave: a
    workspace with no owner is unmanageable, so transfer ownership
    (or delete the workspace) first. Personal is owner-only by
    construction, so this also keeps Personal un-leavable."""
    membership = await get_workspace_membership(db, user_id, workspace["id"])
    if membership is None:
        raise MembershipNotFoundError()
    if membership.get("role") == MembershipRole.OWNER.value:
        raise WorkspaceError(
            "The owner cannot leave. Transfer ownership to another "
            "member first, or delete the workspace.",
            status_code=400,
        )
    label = _member_label(db, user_id)
    _cancel_transfer_for_departing(db, workspace, user_id, user_id)
    db.delete(MEMBERS, membership["id"])
    _cancel_pending_invites_for(db, workspace["id"], user_id)
    _log(db, workspace["id"], "member_left", user_id, f"{label} left the workspace")


# ─── Ownership transfer (multi-step, never instant) ──────────
# Initiate (owner, reauth, typed workspace name + new owner email)
# -> new owner accepts within 7 days (or declines)
# -> 24 hour cooling, cancellable by the current owner or new owner
# -> completes lazily on next workspace access after cooling.
# The old owner becomes admin only at completion. One pending
# transfer per workspace, stored on the workspace row so it cannot
# be duplicated or lost; it carries no secrets.

def _transfer_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(value) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _save_workspace(db: AnyDB, workspace: dict) -> None:
    stored = {k: v for k, v in workspace.items() if k not in ("member_count", "role")}
    stored["updated_at"] = now_iso()
    workspace["updated_at"] = stored["updated_at"]
    db.set(WORKSPACES, workspace["id"], stored)


def _public_transfer(transfer: dict | None) -> dict | None:
    if not transfer:
        return None
    return {
        "id": transfer.get("id"),
        "status": transfer.get("status"),
        "from_user_id": transfer.get("from_user_id"),
        "to_user_id": transfer.get("to_user_id"),
        "to_email": transfer.get("to_email"),
        "created_at": transfer.get("created_at"),
        "expires_at": transfer.get("expires_at"),
        "accepted_at": transfer.get("accepted_at"),
        "completes_at": transfer.get("completes_at"),
        "revoke_old_owner_keys": bool(transfer.get("revoke_old_owner_keys")),
        "cooling_hours": TRANSFER_COOLING_HOURS,
    }


def _clear_transfer(db: AnyDB, workspace: dict) -> None:
    workspace["ownership_transfer"] = None
    _save_workspace(db, workspace)


def _cancel_transfer_for_departing(db, workspace, user_id, actor_id) -> None:
    transfer = workspace.get("ownership_transfer") or {}
    if transfer and str(transfer.get("to_user_id")) == str(user_id):
        _clear_transfer(db, workspace)
        _log(db, workspace["id"], "ownership_transfer_cancelled", actor_id,
             "Ownership transfer cancelled: new owner left or was removed")


def maybe_complete_transfer(db: AnyDB, workspace: dict) -> dict | None:
    """Expire a stale pending transfer, or complete one whose cooling
    period has run. Returns the live transfer, or None. Called on
    workspace access so completion needs no background job."""
    transfer = workspace.get("ownership_transfer")
    if not transfer or workspace.get("deleted_at"):
        return None
    now = _transfer_now()
    if transfer.get("status") == "pending_accept":
        expires = _parse_iso(transfer.get("expires_at"))
        if expires is not None and expires <= now:
            _clear_transfer(db, workspace)
            _log(db, workspace["id"], "ownership_transfer_expired",
                 transfer.get("from_user_id"),
                 f"Ownership transfer to {transfer.get('to_email')} expired unaccepted")
            return None
        return transfer
    if transfer.get("status") != "cooling":
        return None
    completes = _parse_iso(transfer.get("completes_at"))
    if completes is None or completes > now:
        return transfer
    members = db.query(MEMBERS, "workspace_id", str(workspace["id"]))
    old = next((r for r in members
                if str(r.get("user_id")) == str(transfer.get("from_user_id"))), None)
    new = next((r for r in members
                if str(r.get("user_id")) == str(transfer.get("to_user_id"))), None)
    if old is None or new is None or old.get("role") != "owner" or new.get("role") == "owner":
        _clear_transfer(db, workspace)
        _log(db, workspace["id"], "ownership_transfer_blocked",
             transfer.get("from_user_id"),
             "Ownership transfer blocked at completion: membership changed")
        return None
    old["role"] = MembershipRole.ADMIN.value
    db.set(MEMBERS, old["id"], old)
    new["role"] = MembershipRole.OWNER.value
    db.set(MEMBERS, new["id"], new)
    workspace["owner_id"] = str(transfer["to_user_id"])
    revoke_keys = bool(transfer.get("revoke_old_owner_keys"))
    _clear_transfer(db, workspace)
    revoked = 0
    if revoke_keys:
        for key in db.query(API_KEYS, "user_id", str(transfer["from_user_id"])):
            if key.get("is_active") and not key.get("deleted_at"):
                db.set(API_KEYS, key["id"], {
                    **dict(key), "is_active": False,
                    "disabled_by_transfer": True,
                })
                revoked += 1
    _log(db, workspace["id"], "ownership_transfer_completed",
         transfer.get("from_user_id"),
         f"Ownership transferred to {transfer.get('to_email')} after accept "
         f"and {TRANSFER_COOLING_HOURS}h cooling; old owner is now admin; "
         f"{revoked} old-owner API keys revoked")
    return None


async def initiate_transfer(
    db: AnyDB, workspace: dict, new_owner_id: str, actor_id=None,
    *, reauth_token: str | None = None, confirm_workspace_name: str = "",
    confirm_email: str = "", revoke_old_owner_keys: bool = False,
) -> dict:
    """Step 1: the owner starts a transfer. Needs fresh reauth plus
    the exact workspace name and new owner email typed back. Nothing
    changes yet: the current owner stays owner."""
    if workspace.get("is_personal") or workspace.get("is_demo"):
        _blocked(db, workspace["id"], actor_id,
                 "Blocked transfer of a personal or demo workspace")
        raise WorkspaceError(
            "Personal workspace cannot be transferred", status_code=400
        )
    actor = await get_workspace_membership(db, str(actor_id), workspace["id"]) \
        if actor_id is not None else None
    if actor is None or actor.get("role") != "owner":
        _blocked(db, workspace["id"], actor_id,
                 "Blocked ownership transfer by non-owner")
        raise WorkspaceError(
            "Only the workspace owner can transfer ownership", status_code=403
        )
    # Rate limit attempts, including mistyped confirmations.
    attempts = [
        a for a in (workspace.get("ownership_transfer_attempts") or [])
        if (_parse_iso(a) or _transfer_now()) > _transfer_now() - timedelta(days=1)
    ]
    attempts.append(now_iso())
    workspace["ownership_transfer_attempts"] = attempts[-20:]
    _save_workspace(db, workspace)
    if len(attempts) > TRANSFER_MAX_ATTEMPTS_PER_DAY:
        _blocked(db, workspace["id"], actor_id,
                 "Blocked ownership transfer: too many attempts today")
        raise WorkspaceError(
            "Too many transfer attempts today. Wait a day and try again.",
            status_code=429,
        )
    if maybe_complete_transfer(db, workspace) is not None:
        raise WorkspaceError(
            "A transfer is already pending for this workspace. "
            "Cancel it before starting another.",
            status_code=409,
        )
    target = await get_workspace_membership(db, str(new_owner_id), workspace["id"])
    if target is None:
        raise WorkspaceError(
            "New owner must already be a member of this workspace",
            status_code=400,
        )
    if target.get("role") == MembershipRole.OWNER.value or \
            str(new_owner_id) == str(actor_id):
        raise WorkspaceError("That member is already the owner", status_code=400)
    target_user = auth_service.get_user_by_id(db, str(new_owner_id)) or {}
    target_email = (target_user.get("email") or "").strip().lower()
    if (confirm_workspace_name or "").strip() != (workspace.get("name") or ""):
        _blocked(db, workspace["id"], actor_id,
                 "Blocked ownership transfer: workspace name did not match")
        raise WorkspaceError(
            "Type the workspace name exactly to confirm the transfer",
            status_code=400,
        )
    if not target_email or (confirm_email or "").strip().lower() != target_email:
        _blocked(db, workspace["id"], actor_id,
                 "Blocked ownership transfer: new owner email did not match")
        raise WorkspaceError(
            "Type the new owner email exactly to confirm the transfer",
            status_code=400,
        )
    _require_reauth(db, workspace, actor_id, "ownership_transfer", reauth_token)
    now = _transfer_now()
    transfer = {
        "id": new_id(),
        "status": "pending_accept",
        "from_user_id": str(actor_id),
        "to_user_id": str(new_owner_id),
        "to_email": target_email,
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(days=TRANSFER_ACCEPT_DAYS)).isoformat(),
        "accepted_at": None,
        "completes_at": None,
        "revoke_old_owner_keys": bool(revoke_old_owner_keys),
    }
    workspace["ownership_transfer"] = transfer
    _save_workspace(db, workspace)
    _log(db, workspace["id"], "ownership_transfer_initiated", actor_id,
         f"Ownership transfer to {target_email} started; waiting for them "
         f"to accept, then {TRANSFER_COOLING_HOURS}h cooling")
    return _public_transfer(transfer)


async def transfer_ownership(db, workspace, new_owner_id, actor_id=None, **kwargs):
    """Old name, new behaviour: this only initiates the multi-step
    transfer. Instant transfer no longer exists anywhere."""
    return await initiate_transfer(db, workspace, new_owner_id, actor_id, **kwargs)


def transfer_status(db: AnyDB, workspace: dict, actor_id) -> dict | None:
    """Pending transfer, visible only to the current and new owner."""
    transfer = maybe_complete_transfer(db, workspace)
    if not transfer:
        return None
    if str(actor_id) not in (str(transfer.get("from_user_id")),
                             str(transfer.get("to_user_id"))):
        return None
    return _public_transfer(transfer)


async def accept_transfer(db: AnyDB, workspace: dict, actor_id) -> dict:
    """Step 2: the new owner accepts. Cooling starts; ownership does
    not move yet and no owner powers are granted early."""
    transfer = maybe_complete_transfer(db, workspace)
    if not transfer or transfer.get("status") != "pending_accept":
        raise WorkspaceError("No pending ownership transfer to accept",
                             status_code=404)
    if str(actor_id) != str(transfer.get("to_user_id")):
        _blocked(db, workspace["id"], actor_id,
                 "Blocked accepting an ownership transfer addressed to someone else")
        raise WorkspaceError(
            "Only the named new owner can accept this transfer", status_code=403
        )
    target = await get_workspace_membership(db, str(actor_id), workspace["id"])
    if target is None:
        raise WorkspaceError("New owner must still be a member", status_code=400)
    now = _transfer_now()
    transfer["status"] = "cooling"
    transfer["accepted_at"] = now.isoformat()
    transfer["completes_at"] = (
        now + timedelta(hours=TRANSFER_COOLING_HOURS)
    ).isoformat()
    workspace["ownership_transfer"] = transfer
    _save_workspace(db, workspace)
    _log(db, workspace["id"], "ownership_transfer_accepted", actor_id,
         f"{transfer.get('to_email')} accepted ownership; completes after "
         f"{TRANSFER_COOLING_HOURS}h cooling unless cancelled")
    return _public_transfer(transfer)


async def decline_transfer(db: AnyDB, workspace: dict, actor_id) -> dict:
    transfer = maybe_complete_transfer(db, workspace)
    if not transfer or transfer.get("status") != "pending_accept":
        raise WorkspaceError("No pending ownership transfer to decline",
                             status_code=404)
    if str(actor_id) != str(transfer.get("to_user_id")):
        _blocked(db, workspace["id"], actor_id,
                 "Blocked declining an ownership transfer addressed to someone else")
        raise WorkspaceError(
            "Only the named new owner can decline this transfer", status_code=403
        )
    _clear_transfer(db, workspace)
    _log(db, workspace["id"], "ownership_transfer_declined", actor_id,
         f"{transfer.get('to_email')} declined ownership")
    return {"status": "declined"}


async def cancel_transfer(db: AnyDB, workspace: dict, actor_id) -> dict:
    """Cancel before completion: current owner any time, new owner
    during cooling (withdrawing acceptance)."""
    transfer = maybe_complete_transfer(db, workspace)
    if not transfer:
        raise WorkspaceError("No pending ownership transfer to cancel",
                             status_code=404)
    is_owner = str(actor_id) == str(transfer.get("from_user_id"))
    is_target = str(actor_id) == str(transfer.get("to_user_id"))
    if not is_owner and not (is_target and transfer.get("status") == "cooling"):
        _blocked(db, workspace["id"], actor_id,
                 "Blocked cancelling an ownership transfer by a third party")
        raise WorkspaceError(
            "Only the current owner can cancel this transfer", status_code=403
        )
    _clear_transfer(db, workspace)
    _log(db, workspace["id"], "ownership_transfer_cancelled", actor_id,
         f"Ownership transfer to {transfer.get('to_email')} cancelled "
         f"by {'current owner' if is_owner else 'new owner'}")
    return {"status": "cancelled"}


def transfer_review(db: AnyDB, workspace: dict, actor_id) -> dict:
    """Sessions and API keys review shown before confirming: the
    current owner sees their own active sessions and keys, and
    chooses whether keys are revoked when the transfer completes."""
    from app.services import session_service

    sessions = session_service.active_sessions(db, str(actor_id))
    keys = [
        {
            "id": k["id"], "name": k.get("name"),
            "key_prefix": k.get("key_prefix"), "scopes": k.get("scopes"),
            "last_used_at": k.get("last_used_at"),
        }
        for k in db.query(API_KEYS, "user_id", str(actor_id))
        if k.get("is_active") and not k.get("deleted_at")
    ]
    return {
        "active_sessions": len(sessions),
        "api_keys": keys,
        "cooling_hours": TRANSFER_COOLING_HOURS,
        "accept_days": TRANSFER_ACCEPT_DAYS,
    }


async def list_members(db: AnyDB, workspace: dict) -> list[dict]:
    """List all members of a workspace with user details."""
    rows = db.query(MEMBERS, "workspace_id", workspace["id"])
    rows.sort(key=lambda r: r.get("created_at") or "")

    members = []
    for member in rows:
        user = auth_service.get_user_by_id(db, member["user_id"]) or {}
        members.append({
            "id": member["id"],
            "user_id": member["user_id"],
            "role": member["role"],
            "username": user.get("username", ""),
            "email": user.get("email", ""),
            "created_at": member["created_at"],
            "last_active_at": user.get("last_login_at"),
        })
    return members


async def get_member_count(db: AnyDB, workspace_id: str) -> int:
    """Get the number of members in a workspace."""
    return len(db.query(MEMBERS, "workspace_id", str(workspace_id)))
