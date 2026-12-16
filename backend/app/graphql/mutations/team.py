"""Invite and member mutations (PR 8).

Same service functions, same checks, same roles as the REST
twins: admin creates and cancels invites and changes roles;
any signed-in user accepts or declines their own invite, which
is why accept and decline do not need a workspace membership
(the invitee is not a member yet, that is the point of the
call). Create returns the invite plus its one-time token, shown
once and never stored, exactly as REST does. Accept returns the
membership it creates, as a MemberRole.
"""

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    _not_found,
    build_input,
    map_service_error,
    require_signed_in,
    set_fields,
)
from app.graphql.mutations.inputs import InviteCreateInput
from app.graphql.types.ops import Invite, MemberPermissions, MemberRole
from app.api.team import InviteCreate, RoleUpdate
from app.services import team_service, workspace_service


@strawberry.type
class CreateInvitePayload:
    """Create result: the invite plus its one-time token, once.

    There is no mail transport in this app, so the caller copies
    the invite link and sends it themselves. The raw token is
    never stored, only its hash, and it is never readable again.
    """

    success: bool
    invite: Invite
    invite_token: str


@strawberry.type
class CancelInvitePayload:
    """Cancel result: the cancelled invite, plus a success flag."""

    success: bool
    invite: Invite


def _member_role_from_row(row: dict) -> MemberRole:
    """Build a MemberRole from a membership row, as REST reports it."""
    role = str(row.get("role") or "viewer")
    return MemberRole(
        user_id=str(row.get("user_id") or ""),
        role=role,
        permissions=MemberPermissions.from_row(
            team_service.get_member_permissions(role)
        ),
    )


async def resolve_create_invite(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: InviteCreateInput,
) -> CreateInvitePayload:
    """Create a team invitation. REST twin: POST .../team/invites (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    body = build_input(InviteCreate, set_fields(input))
    try:
        row = team_service.create_invite(
            ctx.db,
            str(workspace["id"]),
            email=body.email,
            role=body.role,
            invited_by=str(ctx.user.get("id") or ""),
            invited_by_email=ctx.user.get("email"),
            reauth_token=body.reauth_token,
        )
    except workspace_service.WorkspaceError as exc:
        raise map_service_error(exc)
    return CreateInvitePayload(
        success=True,
        invite=Invite.from_row(row),
        invite_token=str(row.get("invite_token") or ""),
    )


async def resolve_cancel_invite(
    info: Info[GraphQLContext, None], workspace_id: str, invite_id: str
) -> CancelInvitePayload:
    """Cancel a pending invitation. REST twin: POST .../invites/{id}/cancel (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    try:
        team_service.cancel_invite(
            ctx.db, str(workspace["id"]), str(invite_id),
            actor_id=str(ctx.user.get("id") or ""),
        )
    except workspace_service.WorkspaceError as exc:
        raise map_service_error(exc)
    row = ctx.db.get(team_service.TEAM_INVITES, str(invite_id))
    if row is None:
        raise _not_found("Invite not found")
    return CancelInvitePayload(success=True, invite=Invite.from_row(row))


async def resolve_accept_invite(
    info: Info[GraphQLContext, None], workspace_id: str, invite_id: str
) -> MemberRole:
    """Accept a team invitation by id. REST twin: POST .../team/invites/accept.

    No membership check here: the invitee is not a member yet.
    The invite must belong to this workspace and the accepting
    account email must match the invited email, exactly as REST.
    """
    ctx = info.context
    require_signed_in(ctx)
    workspace = await workspace_service.get_workspace_by_id(
        ctx.db, str(workspace_id)
    )
    if workspace is None:
        raise _not_found("Workspace not found")
    invite = ctx.db.get(team_service.TEAM_INVITES, str(invite_id))
    if invite is None or str(invite.get("workspace_id") or "") != str(
        workspace["id"]
    ):
        raise _not_found("Invite not found")
    try:
        row = team_service.accept_invite(ctx.db, str(invite_id), ctx.user)
    except workspace_service.WorkspaceError as exc:
        raise map_service_error(exc)
    return _member_role_from_row(row)


async def resolve_decline_invite(
    info: Info[GraphQLContext, None], invite_id: str
) -> Invite:
    """Decline an invite by row id. REST twin: POST /invites/by-id/{id}/decline.

    Same email binding as the token path: the invite must be
    addressed to the signed-in user's email.
    """
    ctx = info.context
    require_signed_in(ctx)
    try:
        row = team_service.decline_invite_by_id(
            ctx.db, str(invite_id), ctx.user
        )
    except workspace_service.WorkspaceError as exc:
        raise map_service_error(exc)
    return Invite.from_row(row)


async def resolve_update_member_role(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    user_id: str,
    role: str,
    reauth_token: str | None = None,
) -> MemberRole:
    """Update a member's role. REST twin: PATCH .../team/members/{uid}/role (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    body = build_input(RoleUpdate, {"role": role, "reauth_token": reauth_token})
    try:
        row = await team_service.update_member_role(
            ctx.db,
            str(workspace["id"]),
            str(user_id),
            body.role,
            str(ctx.user.get("id") or ""),
            reauth_token=body.reauth_token,
        )
    except workspace_service.WorkspaceError as exc:
        raise map_service_error(exc)
    return _member_role_from_row(row)
