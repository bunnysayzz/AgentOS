"""GraphQL types: Workspace and Agent (PR 3)."""

from app.graphql.types.agent import Agent, AgentStatus
from app.graphql.types.workspace import (
    AgentConnection,
    Workspace,
    WorkspaceConnection,
)

__all__ = [
    "Agent",
    "AgentConnection",
    "AgentStatus",
    "Workspace",
    "WorkspaceConnection",
]
