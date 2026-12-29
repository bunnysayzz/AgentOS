"""Tool, McpTool and ToolExecution GraphQL types (PR 6).

``Tool`` mirrors ``schemas/tool.py`` ``ToolResponse`` field for
field, with ``schemaDefinition`` and ``parameters`` as JSON scalars
and the circuit breaker state as a JSON scalar. ``McpTool`` is a
separate type: its id is ``mcp:{server}:{name}``, not a UUID, so it
cannot share the Tool type (``schemas/tool.py:59``).
``ToolExecution`` mirrors ``ToolExecutionResponse``.
"""

from datetime import datetime, timezone

import strawberry
from strawberry.scalars import JSON

from app.graphql.pagination import CountedConnection
from app.graphql.types.common import parse_datetime


def _config_status(row: dict) -> tuple[str, str | None]:
    """Same derivation as REST ToolResponse (#495)."""
    try:
        from app.services.tool_service import tool_config_status

        return tool_config_status(row)
    except Exception:
        return "configured", None


def _design(row: dict) -> dict | None:
    """Function design report, same derivation as REST ToolResponse."""
    try:
        from app.services import function_design

        return function_design.lint_tool_design(row)
    except Exception:
        return None


@strawberry.type
class Tool:
    """One registered tool."""

    id: strawberry.ID
    workspace_id: strawberry.ID | None
    name: str
    slug: str | None
    description: str | None
    tool_type: str
    schema_definition: JSON | None
    parameters: JSON | None
    retry_config: JSON | None
    auth_type: str
    has_auth_config: bool
    is_public: bool
    tags: list[str] | None
    source: str | None
    is_active: bool
    version: int
    circuit_breaker: JSON | None
    config_status: str = "configured"
    config_hint: str | None = None
    design: JSON | None = None
    created_at: datetime
    updated_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "Tool":
        return Tool(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id")))
            if row.get("workspace_id")
            else None,
            name=str(row.get("name") or ""),
            slug=row.get("slug"),
            description=row.get("description"),
            tool_type=str(row.get("tool_type") or "custom"),
            schema_definition=row.get("schema_definition"),
            parameters=row.get("parameters"),
            retry_config=row.get("retry_config"),
            auth_type=str(row.get("auth_type") or "none"),
            has_auth_config=bool(row.get("auth_config") or row.get("encrypted_auth_config")),
            is_public=bool(row.get("is_public", False)),
            tags=row.get("tags"),
            source=row.get("source"),
            is_active=bool(row.get("is_active", True)),
            version=int(row.get("version") or 1),
            circuit_breaker=row.get("circuit_breaker"),
            config_status=_config_status(row)[0],
            config_hint=_config_status(row)[1],
            design=_design(row),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
            updated_at=parse_datetime(row.get("updated_at")),
        )


ToolConnection = CountedConnection[Tool]


@strawberry.type
class McpTool:
    """One tool from an enabled custom MCP server.

    Synthetic id ``mcp:{server}:{name}``, not a UUID. The schema
    definition here is the parameters object the tool picker shows,
    exactly as REST's ``MCPToolSummary`` carries it.
    """

    id: strawberry.ID
    slug: str
    name: str
    description: str
    tool_type: str
    server_id: str
    server_name: str
    schema_definition: JSON | None
    design: JSON | None = None

    @staticmethod
    def from_row(row: dict) -> "McpTool":
        schema = row.get("schema_definition") or {}
        return McpTool(
            id=strawberry.ID(str(row.get("id") or "")),
            slug=str(row.get("slug") or ""),
            name=str(row.get("name") or ""),
            description=str(row.get("description") or ""),
            tool_type=str(row.get("tool_type") or "mcp"),
            server_id=str(row.get("server_id") or ""),
            server_name=str(row.get("server_name") or ""),
            schema_definition=schema.get("parameters") or schema,
            design=_design(row),
        )


McpToolConnection = CountedConnection[McpTool]


@strawberry.type
class ToolExecution:
    """One recorded execution of a tool."""

    id: strawberry.ID
    tool_id: strawberry.ID
    execution_id: strawberry.ID | None
    status: str
    input_params: JSON | None
    output_data: JSON | None
    error_message: str | None
    duration_ms: int | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime

    @staticmethod
    def from_row(row: dict, redact_content: bool = False) -> "ToolExecution":
        return ToolExecution(
            id=strawberry.ID(str(row.get("id") or "")),
            tool_id=strawberry.ID(str(row.get("tool_id") or "")),
            execution_id=strawberry.ID(str(row.get("execution_id")))
            if row.get("execution_id")
            else None,
            status=str(row.get("status") or ""),
            input_params=None if redact_content else row.get("input_params"),
            output_data=None if redact_content else row.get("output_data"),
            error_message=None if redact_content else row.get("error_message"),
            duration_ms=row.get("duration_ms"),
            started_at=parse_datetime(row.get("started_at")),
            completed_at=parse_datetime(row.get("completed_at")),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
        )


ToolExecutionConnection = CountedConnection[ToolExecution]


@strawberry.type
class ToolExecuteResult:
    """One direct tool execution: the result plus how it ran.

    Mirrors ``schemas/tool.py`` ``ToolExecuteResponse``. cost_usd is
    always 0: tools carry no price, only model calls do.
    """

    tool_id: strawberry.ID
    ok: bool
    result: JSON | None
    duration_ms: int
    attempts: int
    cost_usd: float
    execution_id: strawberry.ID | None
