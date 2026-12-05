"""Agent team models (Phase 5 supervisor).

A Team is a first-class object: a supervisor agent plus member agents
with roles, and a routing mode. Only ``supervisor`` routing exists so
far; sequential and parallel are P1 and are refused at the service
layer, not stored as if they worked.

The live runtime stores teams as plain dicts in the ``agent_teams``
collection through ``agent_team_service`` (same as agents and runs);
this SQLAlchemy model mirrors the shape for the SQL-backed stores.
"""

import uuid
from sqlalchemy import String, Text, ForeignKey, JSON, Integer
from sqlalchemy import Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel


class AgentTeam(BaseModel):
    __tablename__ = "agent_teams"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    # The supervisor: an agent whose tools are delegate_to_<member>
    # calls, one per member. It does no real work itself.
    supervisor_agent_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("agents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # Members: [{"agent_id": ..., "role": "researcher",
    # "description": "...", "tool_name": "delegate_to_researcher"}]
    members: Mapped[list | None] = mapped_column(JSON, nullable=True)

    # Routing mode. Only "supervisor" is implemented; the service
    # refuses anything else instead of storing a mode that does nothing.
    routing_mode: Mapped[str] = mapped_column(String(32), default="supervisor", nullable=False)

    # Caps. max_handoffs bounds delegations per run (default 10);
    # max_retries_per_member bounds retries of one failed member (default 1).
    max_handoffs: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    max_retries_per_member: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    created_by: Mapped[str | None] = mapped_column(String(128), nullable=True)

    workspace = relationship("Workspace", back_populates="agent_teams")

    def __repr__(self):
        return f"<AgentTeam {self.name} ({self.routing_mode})>"
