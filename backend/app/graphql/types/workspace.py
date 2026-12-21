"""Workspace GraphQL type (PR 3).

Mirrors ``schemas/workspace.py`` ``WorkspaceResponse`` field for
field. ``ownerId`` stays a string: local mode uses the synthetic id
``"local-user"``. The nested ``agents`` connection runs under the
workspace the parent resolver already checked, and loads through
the same ``list_workspace_agents`` service the top-level query
uses, with the same ``(updated_at, created_at)`` descending sort.
"""

from datetime import datetime, timezone

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext
from app.graphql.pagination import CountedConnection, build_connection, fetch_all
from app.graphql.types.agent import Agent
from app.graphql.types.common import parse_datetime
from app.graphql.types.orchestrator import (
    Orchestrator,
    OrchestratorConnection,
    Team,
    TeamConnection,
)
from app.graphql.types.prompt import Prompt, PromptConnection
from app.graphql.types.tool import Tool, ToolConnection
from app.services import agent_service, orchestrator_service, prompt_service
from app.services import agent_team_service, tool_service

AgentConnection = CountedConnection[Agent]


def _role_as_str(role) -> str | None:
    if role is None:
        return None
    return getattr(role, "value", str(role))


@strawberry.type
class Workspace:
    """One workspace the caller can read."""

    id: strawberry.ID
    name: str
    description: str | None
    slug: str
    owner_id: str
    member_count: int
    role: str | None
    is_demo: bool
    is_personal: bool
    created_at: datetime
    updated_at: datetime | None

    @staticmethod
    def from_row(row: dict, role: str | None = None) -> "Workspace":
        """Build a Workspace from a service row dict, as REST does."""
        return Workspace(
            id=strawberry.ID(str(row.get("id") or "")),
            name=str(row.get("name") or ""),
            description=row.get("description"),
            slug=str(row.get("slug") or ""),
            owner_id=str(row.get("owner_id") or ""),
            member_count=int(row.get("member_count") or 0),
            role=_role_as_str(row.get("role")) if role is None else role,
            is_demo=bool(row.get("is_demo", False)),
            is_personal=bool(row.get("is_personal", False))
            or row.get("name") == "Personal",
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
            updated_at=parse_datetime(row.get("updated_at")),
        )

    @strawberry.field
    async def agents(
        self,
        info: Info[GraphQLContext, None],
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> AgentConnection:
        """Agents in this workspace, newest first.

        The parent resolver already ran ``require_workspace`` on
        this workspace, so no second check here. Rows come from the
        same service the top-level ``agents`` query calls.
        """
        ctx = info.context
        rows, total = await fetch_all(
            lambda page, page_size: agent_service.list_workspace_agents(
                ctx.db, str(self.id), page=page, page_size=page_size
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

    @strawberry.field
    async def orchestrators(
        self,
        info: Info[GraphQLContext, None],
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> OrchestratorConnection:
        """Orchestrators in this workspace, newest first.

        The parent resolver already ran ``require_workspace`` on
        this workspace, so no second check here. Rows come from the
        same service the top-level ``orchestrators`` query calls.
        """
        ctx = info.context
        rows, total = await fetch_all(
            lambda page, page_size: orchestrator_service.list_workspace_orchestrators(
                ctx.db, str(self.id), page=page, page_size=page_size
            )
        )
        return build_connection(
            OrchestratorConnection,
            [Orchestrator.from_row(row) for row in rows],
            total,
            info,
            before=before,
            after=after,
            first=first,
            last=last,
        )

    @strawberry.field
    async def teams(
        self,
        info: Info[GraphQLContext, None],
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> TeamConnection:
        """Teams in this workspace, newest first.

        Same pattern as ``orchestrators`` above.
        """
        ctx = info.context
        rows, total = await fetch_all(
            lambda page, page_size: agent_team_service.list_workspace_teams(
                ctx.db, str(self.id), page=page, page_size=page_size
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

    @strawberry.field
    async def prompts(
        self,
        info: Info[GraphQLContext, None],
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> PromptConnection:
        """Prompts in this workspace, newest first.

        Same pattern as ``orchestrators`` above.
        """
        ctx = info.context
        rows, total = await fetch_all(
            lambda page, page_size: prompt_service.list_workspace_prompts(
                ctx.db, str(self.id), page=page, page_size=page_size
            )
        )
        return build_connection(
            PromptConnection,
            [Prompt.from_row(row) for row in rows],
            total,
            info,
            before=before,
            after=after,
            first=first,
            last=last,
        )

    @strawberry.field
    async def tools(
        self,
        info: Info[GraphQLContext, None],
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> ToolConnection:
        """Tools in this workspace (own plus public), as the Tools page lists them.

        Same pattern as ``orchestrators`` above. The circuit
        breaker state is filled in per row, exactly as the REST
        list does it.
        """
        from app.services import circuit_breaker

        ctx = info.context
        rows, total = await fetch_all(
            lambda page, page_size: tool_service.list_workspace_tools(
                ctx.db, str(self.id), page=page, page_size=page_size
            )
        )
        for row in rows:
            row["circuit_breaker"] = circuit_breaker.breaker_state(
                str(row.get("id"))
            )
        return build_connection(
            ToolConnection,
            [Tool.from_row(row) for row in rows],
            total,
            info,
            before=before,
            after=after,
            first=first,
            last=last,
        )


WorkspaceConnection = CountedConnection[Workspace]
