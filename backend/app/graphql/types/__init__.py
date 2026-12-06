"""GraphQL types: Workspace, Agent, and DashboardStats (PR 4)."""

from app.graphql.types.agent import Agent, AgentStatus
from app.graphql.types.dashboard import (
    DashboardDemoWorkspace,
    DashboardStats,
    DashboardWorkspaceSummary,
    RecentRun,
    WorkspaceDashboardStats,
    WorkspaceStats,
)
from app.graphql.types.workspace import (
    AgentConnection,
    Workspace,
    WorkspaceConnection,
)

__all__ = [
    "Agent",
    "AgentConnection",
    "AgentStatus",
    "DashboardDemoWorkspace",
    "DashboardStats",
    "DashboardWorkspaceSummary",
    "RecentRun",
    "Workspace",
    "WorkspaceConnection",
    "WorkspaceDashboardStats",
    "WorkspaceStats",
]
