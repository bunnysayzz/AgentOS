"""Team mutations (PR 8).

Same service functions, same workspace checks, same roles as the
REST twins: member or above for create, update and delete. The
service raises ``TeamValidationError`` (a plain ``ValueError``)
for a bad supervisor, routing mode or member list, and REST maps
that to 400, so the resolvers do the same. Delete returns a
payload with the team plus a success flag, because REST answers
204 there.
"""

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    _bad_input,
    _not_found,
    build_input,
    require_signed_in,
    set_fields,
)
from app.graphql.mutations.inputs import TeamCreateInput, TeamUpdateInput
from app.graphql.mutations.orchestrators import _members_as_dicts
from app.graphql.types.orchestrator import Team
from app.api.teams import TeamCreate, TeamUpdate
from app.services import agent_team_service


@strawberry.type
class DeleteTeamPayload:
    """Delete result: the team as it was, plus a success flag."""

    success: bool
    team: Team


async def _team_in_workspace(
    ctx: GraphQLContext, workspace: dict, team_id: str
) -> dict:
    """Load a team that belongs to this workspace, or 404."""
    row = await agent_team_service.get_team_by_id(ctx.db, str(team_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Team not found")
    return row


async def resolve_create_team(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: TeamCreateInput,
) -> Team:
    """Create a team. REST twin: POST /workspaces/{id}/teams."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    data = _members_as_dicts(set_fields(input))
    body = build_input(TeamCreate, data)
    try:
        row = await agent_team_service.create_team(
            ctx.db,
            str(workspace["id"]),
            body.name,
            body.supervisor_agent_id,
            [m.model_dump() for m in body.members],
            description=body.description,
            routing_mode=body.routing_mode,
            max_handoffs=body.max_handoffs,
            max_retries_per_member=body.max_retries_per_member,
            created_by=str(ctx.user.get("id") or ""),
        )
    except agent_team_service.TeamValidationError as exc:
        raise _bad_input(str(exc))
    return Team.from_row(row)


async def resolve_update_team(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    id: str,
    input: TeamUpdateInput,
) -> Team:
    """Update a team. REST twin: PATCH .../teams/{tid}."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _team_in_workspace(ctx, workspace, id)
    data = _members_as_dicts(set_fields(input))
    body = build_input(TeamUpdate, data)
    try:
        row = await agent_team_service.update_team(
            ctx.db, row, body.model_dump(exclude_unset=True)
        )
    except agent_team_service.TeamValidationError as exc:
        raise _bad_input(str(exc))
    return Team.from_row(row)


async def resolve_delete_team(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> DeleteTeamPayload:
    """Delete a team. REST twin: DELETE .../teams/{tid}."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    row = await _team_in_workspace(ctx, workspace, id)
    await agent_team_service.delete_team(ctx.db, row)
    return DeleteTeamPayload(success=True, team=Team.from_row(row))
