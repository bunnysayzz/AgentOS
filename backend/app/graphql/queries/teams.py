"""Team queries (PR 6).

Each resolver calls the same service function its REST twin calls,
with the same workspace check through ``require_workspace`` from
``context.py``. No business logic lives in resolvers.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection, fetch_all
from app.graphql.types.orchestrator import Team, TeamConnection
from app.services import agent_team_service


def _not_found(detail: str = "Team not found") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


async def resolve_teams(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> TeamConnection:
    """Teams in a workspace. REST twin: GET .../teams."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    rows, total = await fetch_all(
        lambda page, page_size: agent_team_service.list_workspace_teams(
            ctx.db, str(workspace["id"]), page=page, page_size=page_size
        )
    )
    return build_connection(
        TeamConnection,
        [Team.from_row(row) for row in rows],
        total,
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_team(
    info: Info[GraphQLContext, None], workspace_id: str, team_id: str
) -> Team:
    """One team. REST twin: GET .../teams/{tid}.

    A team that lives in another workspace 404s here, exactly as
    REST's ``_get_team_or_404``.
    """
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    row = await agent_team_service.get_team_by_id(ctx.db, str(team_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found()
    return Team.from_row(row)
