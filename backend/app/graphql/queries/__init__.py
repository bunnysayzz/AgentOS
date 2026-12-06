"""GraphQL query resolvers, one module per domain (PR 3)."""

from app.graphql.queries.agents import resolve_agent, resolve_agents
from app.graphql.queries.workspaces import resolve_workspace, resolve_workspaces

__all__ = [
    "resolve_agent",
    "resolve_agents",
    "resolve_workspace",
    "resolve_workspaces",
]
