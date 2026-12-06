"""Agent queries (PR 3).

Each resolver calls the same service function its REST twin calls,
with the same workspace check through ``require_workspace`` from
``context.py``. No business logic lives in resolvers. Agent rows
sort by ``(updated_at, created_at)`` descending, which is the order
``agent_service.list_workspace_agents`` already uses for REST.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection, fetch_all
from app.graphql.types.agent import Agent
from app.graphql.types.workspace import AgentConnection
from app.services import agent_service


def _not_found(detail: str = "Agent not found") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


async def resolve_agents(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> AgentConnection:
    """Agents in a workspace. REST twin: GET /api/v1/workspaces/{id}/agents."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    rows, total = await fetch_all(
        lambda page, page_size: agent_service.list_workspace_agents(
            ctx.db, str(workspace["id"]), page=page, page_size=page_size
        )
    )
    return build_connection(
        AgentConnection,
        [Agent.from_row(row) for row in rows],
        total,
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_agent(
    info: Info[GraphQLContext, None], workspace_id: str, agent_id: str
) -> Agent:
    """One agent. REST twin: GET /api/v1/workspaces/{id}/agents/{aid}.

    An agent that lives in another workspace 404s here, exactly as
    REST's ``get_agent_or_404`` answers when the workspace ids do
    not match.
    """
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    row = await agent_service.get_agent_by_id(ctx.db, str(agent_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found()
    return Agent.from_row(row)
