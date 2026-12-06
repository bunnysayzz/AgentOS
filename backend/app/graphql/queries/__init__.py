"""GraphQL query resolvers, one module per domain (PR 4)."""

from app.graphql.queries.agents import resolve_agent, resolve_agents
from app.graphql.queries.dashboard import (
    resolve_dashboard_stats,
    resolve_workspace_stats,
)
from app.graphql.queries.workspaces import resolve_workspace, resolve_workspaces

__all__ = [
    "resolve_agent",
    "resolve_agents",
    "resolve_dashboard_stats",
    "resolve_workspace",
    "resolve_workspace_stats",
    "resolve_workspaces",
]
