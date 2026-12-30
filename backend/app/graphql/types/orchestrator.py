"""Orchestrator and Team GraphQL types (PR 6).

Mirror ``models/orchestrator.py`` and ``models/team.py`` plus the
``public_orchestrator`` / ``public_team`` shapes REST returns. A
Team is the same shape as an Orchestrator minus ``strategy``, with
``routing_mode`` in its place. Members are a typed list: each
member carries ``agentId`` / ``role`` / ``order`` (the stored rows
carry no order, so order is the position in the stored list) and a
nested ``agent`` resolved to the Agent object through the
``agent_by_id`` loader, not just the id.
"""

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Annotated

if TYPE_CHECKING:
    from app.graphql.types.agent import Agent

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext
from app.graphql.pagination import CountedConnection
from app.graphql.types.common import parse_datetime


@strawberry.type
class OrchestratorMember:
    """One member agent of an orchestrator or a team."""

    agent_id: strawberry.ID
    role: str
    order: int
    description: str | None
    agent_name: str | None
    tool_name: str | None
    deleted: bool = False

    @strawberry.field
    async def agent(
        self, info: Info[GraphQLContext, None]
    ) -> Annotated["Agent", strawberry.lazy("app.graphql.types.agent")] | None:
        """The member agent, via the loader."""
        from app.graphql.types.agent import Agent

        ctx = info.context
        row = await ctx.loaders.agent_by_id.load(str(self.agent_id))
        if row is None:
            return None
        return Agent.from_row(row)

    @staticmethod
    def from_row(row: dict, order: int = 0) -> "OrchestratorMember":
        return OrchestratorMember(
            agent_id=strawberry.ID(str(row.get("agent_id") or "")),
            role=str(row.get("role") or ""),
            order=int(order),
            description=row.get("description"),
            agent_name=row.get("agent_name"),
            tool_name=row.get("tool_name"),
            deleted=bool(row.get("deleted")),
        )


def _members(rows) -> list[OrchestratorMember]:
    return [
        OrchestratorMember.from_row(row, order=index)
        for index, row in enumerate(rows or [])
    ]


@strawberry.type
class Orchestrator:
    """One orchestrator: strategy plus member agents with roles."""

    id: strawberry.ID
    workspace_id: strawberry.ID
    name: str
    description: str | None
    supervisor_agent_id: strawberry.ID | None
    supervisor_agent_name: str | None
    members: list[OrchestratorMember]
    strategy: str
    max_handoffs: int
    max_retries_per_member: int
    created_by: str | None
    created_at: datetime
    updated_at: datetime | None
    supervisor_deleted: bool = False

    @staticmethod
    def from_row(row: dict) -> "Orchestrator":
        return Orchestrator(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id") or "")),
            name=str(row.get("name") or ""),
            description=row.get("description"),
            supervisor_agent_id=strawberry.ID(str(row.get("supervisor_agent_id")))
            if row.get("supervisor_agent_id")
            else None,
            supervisor_agent_name=row.get("supervisor_agent_name"),
            supervisor_deleted=bool(row.get("supervisor_deleted")),
            members=_members(row.get("members")),
            strategy=str(row.get("strategy") or "supervisor"),
            max_handoffs=int(row.get("max_handoffs") or 10),
            max_retries_per_member=int(
                row.get("max_retries_per_member")
                if row.get("max_retries_per_member") is not None
                else 1
            ),
            created_by=row.get("created_by"),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
            updated_at=parse_datetime(row.get("updated_at")),
        )


@strawberry.type
class Team:
    """One supervisor team: same shape as an orchestrator minus strategy."""

    id: strawberry.ID
    workspace_id: strawberry.ID
    name: str
    description: str | None
    supervisor_agent_id: strawberry.ID
    members: list[OrchestratorMember]
    routing_mode: str
    max_handoffs: int
    max_retries_per_member: int
    created_by: str | None
    created_at: datetime
    updated_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "Team":
        return Team(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id") or "")),
            name=str(row.get("name") or ""),
            description=row.get("description"),
            supervisor_agent_id=strawberry.ID(
                str(row.get("supervisor_agent_id") or "")
            ),
            members=_members(row.get("members")),
            routing_mode=str(row.get("routing_mode") or "supervisor"),
            max_handoffs=int(row.get("max_handoffs") or 10),
            max_retries_per_member=int(
                row.get("max_retries_per_member")
                if row.get("max_retries_per_member") is not None
                else 1
            ),
            created_by=row.get("created_by"),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
            updated_at=parse_datetime(row.get("updated_at")),
        )


OrchestratorConnection = CountedConnection[Orchestrator]
TeamConnection = CountedConnection[Team]
