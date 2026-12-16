"""Workspace service - CRUD, membership management, slug generation (Firestore)."""

import asyncio
import re

from app.core.collections import (
    ACTIVITY_LOG,
    AGENTS,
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


def _member_label(db: AnyDB, user_id) -> str:
    user = auth_service.get_user_by_id(db, str(user_id)) or {}
    return user.get("email") or user.get("username") or str(user_id)


async def _check_actor_can_manage(db, workspace, actor_id, target) -> None:
    """Who may remove or re-role whom (Slack/Linear shape): the owner
    manages everyone, an admin manages members and viewers only, and
    nobody manages themselves here (leaving is its own action, so an
    admin cannot quietly demote or remove themselves mid-incident).
    actor_id None is the trusted internal caller (account deletion)."""
    if actor_id is None:
        return
    if str(actor_id) == str(target.get("user_id")):
        raise WorkspaceError(
            "You cannot change your own role or remove yourself. "
            "Use Leave workspace instead.",
            status_code=400,
        )
    actor = await get_workspace_membership(db, str(actor_id), workspace["id"])
    if actor is None:
        # Instance superusers bypass membership everywhere else; keep
        # that here so support can still revoke a member.
        actor_user = auth_service.get_user_by_id(db, str(actor_id)) or {}
        if actor_user.get("is_superuser"):
            return
    if actor is None or _ROLE_RANK.get(actor.get("role"), -1) < 2:
        raise WorkspaceError(
            "Only workspace owners and admins can manage members",
            status_code=403,
        )
    if actor.get("role") != "owner" and _ROLE_RANK.get(target.get("role"), -1) >= 2:
        raise WorkspaceError(
            "Only the workspace owner can remove or change the role of an admin",
            status_code=403,
        )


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
    db: AnyDB, workspace: dict, member_in: WorkspaceMemberAdd, actor_id=None
) -> dict:
    """Add a member to a workspace."""
    if member_in.role == MembershipRole.OWNER:
        raise WorkspaceError(
            "Members cannot be added as owner; transfer ownership instead",
            status_code=400,
        )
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
) -> dict:
    """Update a member's role in a workspace."""
    if new_role == MembershipRole.OWNER:
        raise WorkspaceError(
            "Role cannot be set to owner here; transfer ownership instead",
            status_code=400,
        )
    membership = await get_workspace_membership(db, user_id, workspace["id"])
    if membership is None:
        raise MembershipNotFoundError()

    if membership.get("role") == MembershipRole.OWNER.value:
        raise WorkspaceError("Cannot change the owner's role", status_code=400)
    await _check_actor_can_manage(db, workspace, actor_id, membership)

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
        raise WorkspaceError("Cannot remove the workspace owner", status_code=400)
    await _check_actor_can_manage(db, workspace, actor_id, membership)

    label = _member_label(db, user_id)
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
    db.delete(MEMBERS, membership["id"])
    _cancel_pending_invites_for(db, workspace["id"], user_id)
    _log(db, workspace["id"], "member_left", user_id, f"{label} left the workspace")


async def transfer_ownership(
    db: AnyDB, workspace: dict, new_owner_id: str, actor_id=None
) -> dict:
    """Transfer ownership to an existing member (owner-only caller).

    The old owner becomes admin, the workspace owner_id follows, and
    exactly one owner exists at every step. Personal workspaces
    cannot be transferred.
    """
    if workspace.get("is_personal"):
        raise WorkspaceError(
            "Personal workspace cannot be transferred", status_code=400
        )
    target = await get_workspace_membership(db, str(new_owner_id), workspace["id"])
    if target is None:
        raise WorkspaceError(
            "New owner must already be a member of this workspace",
            status_code=400,
        )
    if target.get("role") == MembershipRole.OWNER.value:
        raise WorkspaceError("That member is already the owner", status_code=400)
    for row in db.query(MEMBERS, "workspace_id", str(workspace["id"])):
        if row.get("role") == MembershipRole.OWNER.value:
            row["role"] = MembershipRole.ADMIN.value
            db.set(MEMBERS, row["id"], row)
    target["role"] = MembershipRole.OWNER.value
    db.set(MEMBERS, target["id"], target)
    workspace["owner_id"] = str(new_owner_id)
    workspace["updated_at"] = now_iso()
    db.set(WORKSPACES, workspace["id"], workspace)
    _log(db, workspace["id"], "ownership_transferred", actor_id,
         f"Transferred ownership to {_member_label(db, new_owner_id)}")
    return workspace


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
