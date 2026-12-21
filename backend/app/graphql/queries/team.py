"""Invite, member and activity queries (PR 6).

Strict membership check, never the guest-readable path. Each
resolver calls the same service function its REST twin calls. No
business logic lives in resolvers. ``myInvites`` needs a signed-in
user: a guest gets UNAUTHENTICATED.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection
from app.graphql.types.ops import (
    Invite,
    InviteConnection,
    MemberPermissions,
    MemberRole,
    TeamActivityEntry,
    TeamActivityEntryConnection,
    TeamActivityStats,
)
from app.services import team_service, workspace_service


def _not_found(detail: str = "Member not found") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


async def resolve_invites(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> InviteConnection:
    """Pending invitations for a workspace. REST twin: GET .../team/invites."""
    ctx = info.context
    # Invite rows carry emails and roles: admin-only, not any member.
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    rows = team_service.list_invites(ctx.db, str(workspace["id"]))
    return build_connection(
        InviteConnection,
        [Invite.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_my_invites(
    info: Info[GraphQLContext, None],
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> InviteConnection:
    """Pending invites addressed to the signed-in user. REST twin: GET /invites/mine."""
    ctx = info.context
    if ctx.is_guest:
        raise GraphQLError(
            "Authentication required", extensions={"code": "UNAUTHENTICATED"}
        )
    rows = team_service.list_invites_for_user(
        ctx.db, str(ctx.user.get("email") or "")
    )
    return build_connection(
        InviteConnection,
        [Invite.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_member_role(
    info: Info[GraphQLContext, None], workspace_id: str, user_id: str
) -> MemberRole:
    """One member's role and permissions. REST twin: GET .../team/members/{uid}/role."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    membership = await workspace_service.get_workspace_membership(
        ctx.db, str(user_id), str(workspace["id"])
    )
    if membership is None:
        raise _not_found()
    role = membership.get("role") or "viewer"
    return MemberRole(
        user_id=str(user_id),
        role=str(role),
        permissions=MemberPermissions.from_row(
            team_service.get_member_permissions(str(role))
        ),
    )


async def resolve_team_activity(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> TeamActivityEntryConnection:
    """Recent activity for a workspace. REST twin: GET .../team/activity."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    rows = team_service.get_activity_feed(ctx.db, str(workspace["id"]), 200)
    return build_connection(
        TeamActivityEntryConnection,
        [TeamActivityEntry.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_team_activity_stats(
    info: Info[GraphQLContext, None], workspace_id: str
) -> TeamActivityStats:
    """Activity statistics. REST twin: GET .../team/activity/stats."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    row = team_service.get_activity_stats(ctx.db, str(workspace["id"]))
    return TeamActivityStats.from_row(row)
