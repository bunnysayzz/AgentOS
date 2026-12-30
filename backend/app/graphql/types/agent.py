"""Agent GraphQL type (PR 3).

Mirrors ``schemas/agent.py`` ``AgentResponse`` field for field.
UUIDs are GraphQL ID, datetimes use the DateTime scalar, and the
status enum comes from the same ``AgentStatus`` Python enum REST
uses, so a new status value breaks the schema build instead of
passing through silently.
"""

from datetime import datetime, timezone

import strawberry
from strawberry.scalars import JSON
from strawberry.types import Info

from app.core import deployment
from app.core.enums import AgentStatus as AgentStatusModel
from app.core.enums import ExecutionStatus as ExecutionStatusModel
from app.graphql.context import GraphQLContext
from app.graphql.pagination import build_connection
from app.graphql.types.common import parse_datetime
from app.graphql.types.run import Run, RunConnection
from app.services import agent_service

AgentStatus = strawberry.enum(AgentStatusModel)
ExecutionStatus = strawberry.enum(ExecutionStatusModel)


@strawberry.type
class AgentExecution:
    """One legacy agent execution, mirroring ``schemas/agent.py``.

    Added in PR 8: the legacy execution mutations need a return
    type, and the read side never got one in PR 6. Status uses the
    same ``ExecutionStatus`` enum REST uses.
    """

    id: strawberry.ID
    agent_id: strawberry.ID
    session_id: str | None
    status: ExecutionStatus
    input_data: JSON | None
    output_data: JSON | None
    error_message: str | None
    started_at: datetime | None
    completed_at: datetime | None
    duration_ms: int | None
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    cost_usd: float | None
    created_at: datetime

    @staticmethod
    def from_row(row: dict) -> "AgentExecution":
        try:
            status = ExecutionStatusModel(str(row.get("status") or "pending"))
        except ValueError:
            status = ExecutionStatusModel.PENDING
        return AgentExecution(
            id=strawberry.ID(str(row.get("id") or "")),
            agent_id=strawberry.ID(str(row.get("agent_id") or "")),
            session_id=row.get("session_id"),
            status=status,
            input_data=row.get("input_data"),
            output_data=row.get("output_data"),
            error_message=row.get("error_message"),
            started_at=parse_datetime(row.get("started_at")),
            completed_at=parse_datetime(row.get("completed_at")),
            duration_ms=row.get("duration_ms"),
            prompt_tokens=row.get("prompt_tokens"),
            completion_tokens=row.get("completion_tokens"),
            total_tokens=row.get("total_tokens"),
            cost_usd=row.get("cost_usd"),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
        )


@strawberry.type
class Agent:
    """One agent in a workspace."""

    id: strawberry.ID
    workspace_id: strawberry.ID
    name: str
    description: str | None
    system_prompt: str | None
    prompt_id: str | None
    prompt_version: int | None
    prompt_label: str | None
    model_provider: str
    model_name: str
    temperature: float
    max_tokens: int
    config: JSON | None
    tool_ids: list[str] | None
    save_output_as_artifact: bool
    status: AgentStatus
    version: int
    created_at: datetime
    updated_at: datetime | None
    published: bool
    published_at: datetime | None
    warnings: list[str]
    config_history: JSON | None = None

    @staticmethod
    def from_row(row: dict) -> "Agent":
        """Build an Agent from a service row dict, as REST does."""
        raw_status = row.get("status") or "draft"
        if isinstance(raw_status, AgentStatusModel):
            # update_agent stores the raw model_dump enum member, not
            # its value, and str() on a str-mixin enum gives
            # "AgentStatus.ACTIVE", which is not a valid value.
            status = raw_status
        else:
            try:
                status = AgentStatusModel(str(raw_status))
            except ValueError:
                status = AgentStatusModel.DRAFT
        return Agent(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id") or "")),
            name=str(row.get("name") or ""),
            description=row.get("description"),
            system_prompt=row.get("system_prompt"),
            prompt_id=row.get("prompt_id"),
            prompt_version=row.get("prompt_version"),
            prompt_label=row.get("prompt_label"),
            model_provider=str(row.get("model_provider") or "openai"),
            model_name=str(row.get("model_name") or deployment.resolve_default_model()),
            temperature=float(row.get("temperature") or 0.7),
            max_tokens=int(row.get("max_tokens") or 4096),
            config=row.get("config"),
            tool_ids=list(row.get("tool_ids") or [])
            if row.get("tool_ids") is not None
            else None,
            save_output_as_artifact=bool(row.get("save_output_as_artifact", False)),
            status=status,
            version=int(row.get("version") or 1),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
            updated_at=parse_datetime(row.get("updated_at")),
            published=bool(row.get("published", False)),
            published_at=parse_datetime(row.get("published_at")),
            warnings=list(row.get("warnings") or []),
        )

    @strawberry.field
    async def runs(
        self,
        info: Info[GraphQLContext, None],
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> RunConnection:
        """Runs for this agent, newest first, via the loader.

        The parent resolver already ran ``require_workspace`` on
        this agent's workspace, so no second check here. Rows come
        from the same service the top-level ``agentRuns`` query
        calls, batched per agent by ``runs_by_agent_id``.
        """
        ctx = info.context
        rows = await ctx.loaders.runs_by_agent_id.load(str(self.id))
        return build_connection(
            RunConnection,
            [Run.from_row(row, redact_content=ctx.is_guest) for row in rows],
            len(rows),
            info,
            before=before,
            after=after,
            first=first,
            last=last,
        )
