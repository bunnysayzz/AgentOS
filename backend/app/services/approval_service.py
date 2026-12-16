"""Four-eyes approval rule: nobody approves their own parked action.

The person who started a run (or a workflow execution, or a direct
connector write) cannot be the person who approves it when the
workspace has another eligible approver. Eligible means a workspace
member with role member, admin or owner, other than the requester.

Solo fallback, documented on purpose: a one-person workspace has
nobody else to ask, so the sole eligible member may approve their
own action. That decision is recorded with ``solo_fallback: true``
in the audit log so it stays visible instead of looking like a
normal second-person approval. Add a second member and the
fallback stops applying at once.
"""

from app.core.collections import MEMBERS
from app.core.db import AnyDB

ELIGIBLE_ROLES = ("member", "admin", "owner")


def eligible_approvers(db: AnyDB, workspace_id: str | None) -> list[str]:
    """User ids in the workspace who may decide an approval."""
    if not workspace_id:
        return []
    rows = db.query(MEMBERS, "workspace_id", str(workspace_id))
    return [
        str(row["user_id"])
        for row in rows
        if row.get("user_id") and (row.get("role") or "") in ELIGIBLE_ROLES
    ]


def check_decider(
    db: AnyDB,
    workspace_id: str | None,
    requester_id: str | None,
    decider_id: str | None,
) -> tuple[bool, bool, str]:
    """May ``decider_id`` decide an action ``requester_id`` started?

    Returns (allowed, solo_fallback, reason). A different decider is
    always allowed here (role gates live on the routes). The same
    person is allowed only when no other eligible approver exists.
    An unknown requester (webhook, scheduler, form) has no self to
    approve, so any decider passes.
    """
    requester = str(requester_id or "")
    decider = str(decider_id or "")
    if not requester or not decider or requester != decider:
        return True, False, ""
    others = [uid for uid in eligible_approvers(db, workspace_id) if uid != requester]
    if others:
        return False, False, (
            "You started this action, so someone else in the workspace "
            "has to approve it. Ask another member, admin or owner to "
            "review it."
        )
    return True, True, ""
