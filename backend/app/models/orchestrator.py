"""Orchestrator models.

An Orchestrator is a first-class object: a strategy (supervisor,
sequential, or parallel) plus member agents with roles and an explicit
order. It is NOT a renamed Team: a Team has one routing mode
(supervisor only) and refuses the other two, while an Orchestrator
runs all three for real. The supervisor agent is required for the
supervisor strategy and optional for the other two, where it is used
for synthesis.

The live runtime stores orchestrators as plain dicts in the
``orchestrators`` collection through ``orchestrator_service`` (same as
agents, teams and runs); this SQLAlchemy model mirrors the shape for
the SQL-backed stores.
"""

import uuid
from sqlalchemy import String, Text, ForeignKey, JSON, Integer
from sqlalchemy import Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel


class Orchestrator(BaseModel):
    __tablename__ = "orchestrators"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    # The supervisor: required for the supervisor strategy (it does
    # no real work itself, it delegates), optional for sequential and
    # parallel (it synthesizes the member outputs there).
    supervisor_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("agents.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )

    # Members: [{"agent_id": ..., "role": "researcher",
    # "description": "...", "tool_name": "delegate_to_researcher",
    # "order": 0}]. Order is the sequential run order.
    members: Mapped[list | None] = mapped_column(JSON, nullable=True)

    # Strategy. All three are real: supervisor delegates with tool
    # calls, sequential runs members in order, parallel runs them all
    # at once and combines. Anything else is refused at the service
    # layer instead of stored as if it worked.
    strategy: Mapped[str] = mapped_column(String(32), default="supervisor", nullable=False)

    # Caps. max_handoffs bounds delegations per run (default 10);
    # max_retries_per_member bounds retries of one failed member (default 1).
    max_handoffs: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    max_retries_per_member: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    created_by: Mapped[str | None] = mapped_column(String(128), nullable=True)

    workspace = relationship("Workspace", back_populates="orchestrators")

    def __repr__(self):
        return f"<Orchestrator {self.name} ({self.strategy})>"
