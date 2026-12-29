"""Tool schemas."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from app.core.enums import ToolAuthType, ToolType


class ToolBase(BaseModel):
    name: str = Field(..., max_length=256)
    slug: str | None = Field(None, max_length=128, pattern=r"^[a-z0-9-]+$")
    description: str | None = Field(None, max_length=4096)
    tool_type: ToolType = ToolType.CUSTOM
    schema_definition: dict | None = None
    parameters: dict | None = None
    # Per-tool retry policy for the run loop: {max_retries (0-5),
    # backoff_seconds, max_backoff_seconds}. Absent means the
    # defaults (1 retry, 1s backoff, 30s cap).
    retry_config: dict | None = None
    auth_type: ToolAuthType = ToolAuthType.NONE
    auth_config: dict | None = None
    is_public: bool = False
    tags: list[str] | None = None


class ToolCreate(ToolBase):
    source: str | None = Field(None, max_length=512)


class ToolUpdate(BaseModel):
    name: str | None = Field(None, max_length=256)
    tool_type: ToolType | None = None
    description: str | None = Field(None, max_length=4096)
    source: str | None = Field(None, max_length=512)
    schema_definition: dict | None = None
    parameters: dict | None = None
    retry_config: dict | None = None
    auth_type: ToolAuthType | None = None
    auth_config: dict | None = None
    is_active: bool | None = None
    tags: list[str] | None = None


class ToolResponse(ToolBase):
    # Write-only: decrypted auth_config never leaves the server.
    # Clients see only whether one is set, so an edit form can say
    # "leave blank to keep the saved auth" instead of prefilling it.
    auth_config: dict | None = Field(default=None, exclude=True)
    has_auth_config: bool = False
    id: UUID
    workspace_id: UUID | None
    source: str | None
    is_active: bool
    version: int
    # Circuit breaker state for this tool (closed/open/half-open),
    # populated by the workspace tools list; None elsewhere.
    circuit_breaker: dict | None = None
    # "configured" or "not_configured" (#495): a tool missing its
    # webhook/key/endpoint is labelled in the list instead of only
    # erroring on run. Derived from the row, never secret values.
    config_status: str = "configured"
    config_hint: str | None = None
    # Function design report (score, issues, safety metadata, retry
    # policy), derived from the stored definition on every read so
    # REST, GraphQL and the Tools page never disagree.
    design: dict | None = None
    created_at: datetime
    updated_at: datetime | None

    model_config = {"from_attributes": True}

    @model_validator(mode="before")
    @classmethod
    def _derive_has_auth_config(cls, data):
        if isinstance(data, dict):
            data = dict(data)
            if "has_auth_config" not in data:
                data["has_auth_config"] = bool(
                    data.get("auth_config") or data.get("encrypted_auth_config")
                )
            if "config_status" not in data:
                try:
                    from app.services.tool_service import tool_config_status

                    status, hint = tool_config_status(data)
                    data["config_status"] = status
                    data["config_hint"] = hint
                except Exception:
                    data["config_status"] = "configured"
            data.pop("auth_config", None)
            data.pop("encrypted_auth_config", None)
            if not data.get("design"):
                try:
                    from app.services import function_design

                    data["design"] = function_design.lint_tool_design(data)
                except Exception:
                    data["design"] = None
            return data
        return data


class MCPToolSummary(BaseModel):
    """One tool from an enabled custom MCP server, as the agent tool
    picker and the Tools page see it.

    These rows are synthetic: the id is ``mcp:{server}:{name}``, not a
    UUID, so they cannot ride in ToolResponse. The picker and the Tools
    page merge them with the registered tools; the execute endpoint and
    the run loop resolve the id back to the server.
    """

    id: str
    slug: str
    name: str
    description: str = ""
    tool_type: str = "mcp"
    server_id: str
    server_name: str
    schema_definition: dict = Field(default_factory=dict)
    design: dict | None = None


class ToolExecuteRequest(BaseModel):
    """Body for the direct tool execute endpoint: just the arguments."""
    args: dict = Field(default_factory=dict)


class ToolExecuteResponse(BaseModel):
    """One direct tool execution: the result plus how it ran.

    cost_usd is always 0: tools carry no price, only model calls do.
    """
    tool_id: str
    ok: bool
    result: dict | None = None
    duration_ms: int
    attempts: int
    cost_usd: float = 0.0
    execution_id: str | None = None


class ToolExecutionResponse(BaseModel):
    id: UUID
    tool_id: UUID
    execution_id: UUID | None
    status: str
    input_params: dict | None
    output_data: dict | None
    error_message: str | None
    duration_ms: int | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}
