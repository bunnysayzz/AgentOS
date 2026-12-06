"""Gallery, provider and MCP gateway GraphQL types (PR 6).

Gallery mirrors ``api/gallery.py`` ``GalleryAgentResponse``.
ProviderConfig mirrors the ``ProviderConfigResponse`` mapping in
``api/provider_configs.py``: no secret values, only the masked key
hint. ModelInfo mirrors ``schemas/mcp.py`` ``ModelInfo``. The MCP
gateway types mirror ``schemas/mcp.py`` ``CostDashboardResponse``
and the recent-calls mapping in ``api/mcp.py``. McpServer mirrors
``CustomMCPServerResponse`` as built by
``custom_mcp_service._public_server``: header and env values never
come back, only their names, plus a flag for a stored auth token.
"""

from datetime import datetime, timezone

import strawberry
from strawberry.scalars import JSON

from app.graphql.pagination import CountedConnection
from app.graphql.types.common import parse_datetime
from app.services import provider_service


@strawberry.type
class GalleryAgent:
    """One published agent in the public gallery."""

    id: strawberry.ID
    name: str
    description: str | None
    system_prompt: str | None
    model_provider: str
    model_name: str
    temperature: float
    max_tokens: int
    status: str
    author_username: str
    workspace_name: str
    tool_count: int
    published_at: datetime | None
    created_at: datetime

    @staticmethod
    def from_row(row: dict) -> "GalleryAgent":
        return GalleryAgent(
            id=strawberry.ID(str(row.get("id") or "")),
            name=str(row.get("name") or ""),
            description=row.get("description"),
            system_prompt=row.get("system_prompt"),
            model_provider=str(row.get("model_provider") or ""),
            model_name=str(row.get("model_name") or ""),
            temperature=float(row.get("temperature") or 0.0),
            max_tokens=int(row.get("max_tokens") or 0),
            status=str(row.get("status") or ""),
            author_username=str(row.get("author_username") or ""),
            workspace_name=str(row.get("workspace_name") or ""),
            tool_count=int(row.get("tool_count") or 0),
            published_at=parse_datetime(row.get("published_at")),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
        )


GalleryAgentConnection = CountedConnection[GalleryAgent]


@strawberry.type
class ProviderConfig:
    """One configured LLM provider, without secret values."""

    provider: str
    default_model: str | None
    display_name: str | None
    key_hint: str | None
    is_configured: bool
    base_url: str | None
    created_at: datetime

    @staticmethod
    def from_row(row: dict) -> "ProviderConfig":
        return ProviderConfig(
            provider=str(row.get("provider") or ""),
            default_model=row.get("default_model"),
            display_name=row.get("display_name"),
            key_hint=provider_service.masked_key_hint(
                row.get("encrypted_api_key")
            ),
            is_configured=bool(row.get("is_active", False)),
            base_url=row.get("base_url"),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
        )


ProviderConfigConnection = CountedConnection[ProviderConfig]


@strawberry.type
class WorkspaceProviderOverride:
    """One workspace provider override, without the key."""

    workspace_id: strawberry.ID
    provider: str
    base_url: str | None
    default_model: str | None
    display_name: str | None
    key_hint: str | None
    is_active: bool
    last_tested_at: datetime | None
    last_error: str | None
    created_at: datetime | None
    updated_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "WorkspaceProviderOverride":
        return WorkspaceProviderOverride(
            workspace_id=strawberry.ID(str(row.get("workspace_id") or "")),
            provider=str(row.get("provider") or ""),
            base_url=row.get("base_url"),
            default_model=row.get("default_model"),
            display_name=row.get("display_name"),
            key_hint=row.get("key_hint"),
            is_active=bool(row.get("is_active", True)),
            last_tested_at=parse_datetime(row.get("last_tested_at")),
            last_error=row.get("last_error"),
            created_at=parse_datetime(row.get("created_at")),
            updated_at=parse_datetime(row.get("updated_at")),
        )


WorkspaceProviderOverrideConnection = CountedConnection[WorkspaceProviderOverride]


@strawberry.type
class DetectedProvider:
    """What ``detectProvider`` found for a key prefix."""

    detected: bool
    provider: str | None
    label: str
    base_url: str | None
    default_model: str | None


@strawberry.type
class ProviderModels:
    """Live model list fetched from a provider (PR 8)."""

    provider: str
    models: list[str]

    @staticmethod
    def from_row(provider: str, models: list[str]) -> "ProviderModels":
        return ProviderModels(
            provider=str(provider), models=[str(m) for m in (models or [])]
        )


@strawberry.type
class ProviderTestResult:
    """Result of testing a provider connection (PR 8)."""

    provider: str
    success: bool
    message: str

    @staticmethod
    def from_row(provider: str, success: bool, message: str) -> "ProviderTestResult":
        return ProviderTestResult(
            provider=str(provider), success=bool(success), message=str(message)
        )


@strawberry.type
class McpServerTestResult:
    """Result of verifying or testing an MCP server (PR 8).

    Mirrors ``schemas/mcp.py`` ``CustomMCPServerTestResult``: the
    discovered tools ride along as JSON, same as REST.
    """

    server_id: str
    success: bool
    message: str
    tools: JSON | None

    @staticmethod
    def from_row(row: dict) -> "McpServerTestResult":
        return McpServerTestResult(
            server_id=str(row.get("server_id") or ""),
            success=bool(row.get("success", False)),
            message=str(row.get("message") or ""),
            tools=row.get("tools"),
        )


@strawberry.type
class McpServerRefreshResult:
    """Result of re-listing an MCP server's tools (PR 8)."""

    server_id: str
    added: list[str]
    removed: list[str]
    changed: list[str]
    tools: JSON | None
    error: str | None
    refreshed: bool

    @staticmethod
    def from_row(row: dict) -> "McpServerRefreshResult":
        def _names(value) -> list[str]:
            names = []
            for item in value or []:
                if isinstance(item, dict):
                    names.append(str(item.get("name") or ""))
                else:
                    names.append(str(item))
            return [n for n in names if n]

        return McpServerRefreshResult(
            server_id=str(row.get("server_id") or ""),
            added=_names(row.get("added")),
            removed=_names(row.get("removed")),
            changed=_names(row.get("changed")),
            tools=row.get("tools"),
            error=row.get("error"),
            refreshed=bool(row.get("refreshed", False)),
        )


@strawberry.type
class ModelInfo:
    """One LLM model in the registry, with pricing and capabilities."""

    id: str
    provider: str
    model_name: str
    capabilities: list[str]
    input_price_per_1k: float
    output_price_per_1k: float
    context_window: int
    max_output_tokens: int
    is_active: bool
    description: str | None

    @staticmethod
    def from_row(row: dict) -> "ModelInfo":
        provider = row.get("provider")
        provider = getattr(provider, "value", provider)
        return ModelInfo(
            id=str(row.get("id") or f"{provider}/{row.get('model_name') or ''}"),
            provider=str(provider or ""),
            model_name=str(row.get("model_name") or ""),
            capabilities=list(row.get("capabilities") or []),
            input_price_per_1k=float(row.get("input_price_per_1k") or 0.0),
            output_price_per_1k=float(row.get("output_price_per_1k") or 0.0),
            context_window=int(row.get("context_window") or 0),
            max_output_tokens=int(row.get("max_output_tokens") or 0),
            is_active=bool(row.get("is_active", True)),
            description=row.get("description"),
        )


ModelInfoConnection = CountedConnection[ModelInfo]


@strawberry.type
class McpMarketplaceItem:
    """One curated MCP server listing."""

    id: str
    name: str
    description: str
    command: str
    args: list[str]
    env_vars: list[str]
    homepage: str
    category: str
    url: str | None
    transport: str
    auth_type: str
    tools: list[str]

    @staticmethod
    def from_row(row: dict) -> "McpMarketplaceItem":
        return McpMarketplaceItem(
            id=str(row.get("id") or ""),
            name=str(row.get("name") or ""),
            description=str(row.get("description") or ""),
            command=str(row.get("command") or ""),
            args=list(row.get("args") or []),
            env_vars=list(row.get("env_vars") or []),
            homepage=str(row.get("homepage") or ""),
            category=str(row.get("category") or ""),
            url=row.get("url"),
            transport=str(row.get("transport") or "stdio"),
            auth_type=str(row.get("auth_type") or "none"),
            tools=list(row.get("tools") or []),
        )


McpMarketplaceItemConnection = CountedConnection[McpMarketplaceItem]


@strawberry.type
class McpToolInfo:
    """One tool the AgentOS MCP server exposes, read live."""

    name: str
    description: str

    @staticmethod
    def from_row(row: dict) -> "McpToolInfo":
        return McpToolInfo(
            name=str(row.get("name") or ""),
            description=str(row.get("description") or ""),
        )


McpToolInfoConnection = CountedConnection[McpToolInfo]


@strawberry.type
class McpServer:
    """One custom MCP server, with auth material stripped.

    Header and env values never come back, only their names. The
    auth token never comes back, only whether one is stored.
    """

    id: str
    workspace_id: str | None
    name: str
    url: str | None
    transport: str
    auth_type: str
    has_auth_token: bool
    header_names: list[str]
    env_names: list[str]
    command: str | None
    args: list[str] | None
    timeout_seconds: int
    enabled: bool
    tool_count: int | None
    tools: JSON | None
    last_tested_at: datetime | None
    last_error: str | None
    created_at: datetime | None
    updated_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "McpServer":
        return McpServer(
            id=str(row.get("id") or ""),
            workspace_id=row.get("workspace_id"),
            name=str(row.get("name") or ""),
            url=row.get("url"),
            transport=str(row.get("transport") or "streamable-http"),
            auth_type=str(row.get("auth_type") or "none"),
            has_auth_token=bool(row.get("has_auth_token", False)),
            header_names=list(row.get("header_names") or []),
            env_names=list(row.get("env_names") or []),
            command=row.get("command"),
            args=row.get("args"),
            timeout_seconds=int(row.get("timeout_seconds") or 15),
            enabled=bool(row.get("enabled", True)),
            tool_count=row.get("tool_count"),
            tools=row.get("tools"),
            last_tested_at=parse_datetime(row.get("last_tested_at")),
            last_error=row.get("last_error"),
            created_at=parse_datetime(row.get("created_at")),
            updated_at=parse_datetime(row.get("updated_at")),
        )


McpServerConnection = CountedConnection[McpServer]


@strawberry.type
class McpCostSummary:
    """LLM cost totals for a scope and period."""

    total_cost_usd: float
    total_prompt_tokens: int
    total_completion_tokens: int
    total_tokens: int
    total_calls: int
    avg_cost_per_call: float
    period_days: int

    @staticmethod
    def from_row(row: dict) -> "McpCostSummary":
        return McpCostSummary(
            total_cost_usd=float(row.get("total_cost_usd") or 0.0),
            total_prompt_tokens=int(row.get("total_prompt_tokens") or 0),
            total_completion_tokens=int(row.get("total_completion_tokens") or 0),
            total_tokens=int(row.get("total_tokens") or 0),
            total_calls=int(row.get("total_calls") or 0),
            avg_cost_per_call=float(row.get("avg_cost_per_call") or 0.0),
            period_days=int(row.get("period_days") or 30),
        )


@strawberry.type
class McpCostByProvider:
    """Cost for one provider."""

    provider: str
    cost_usd: float
    calls: int
    tokens: int

    @staticmethod
    def from_row(row: dict) -> "McpCostByProvider":
        provider = row.get("provider")
        provider = getattr(provider, "value", provider)
        return McpCostByProvider(
            provider=str(provider or ""),
            cost_usd=float(row.get("cost_usd") or 0.0),
            calls=int(row.get("calls") or 0),
            tokens=int(row.get("tokens") or 0),
        )


@strawberry.type
class McpCostByModel:
    """Cost for one model."""

    model: str
    provider: str
    cost_usd: float
    calls: int
    tokens: int

    @staticmethod
    def from_row(row: dict) -> "McpCostByModel":
        provider = row.get("provider")
        provider = getattr(provider, "value", provider)
        return McpCostByModel(
            model=str(row.get("model") or ""),
            provider=str(provider or ""),
            cost_usd=float(row.get("cost_usd") or 0.0),
            calls=int(row.get("calls") or 0),
            tokens=int(row.get("tokens") or 0),
        )


@strawberry.type
class McpCostDashboard:
    """The LLM cost dashboard: totals plus provider and model splits."""

    summary: McpCostSummary
    by_provider: list[McpCostByProvider]
    by_model: list[McpCostByModel]


@strawberry.type
class McpCall:
    """One recent LLM call from the ledger."""

    id: str
    provider: str
    model_name: str
    execution_id: str | None
    agent_id: str | None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float
    cost_known: bool
    cost_source: str
    duration_ms: int
    is_error: bool
    status: str
    created_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "McpCall":
        return McpCall(
            id=str(row.get("id") or ""),
            provider=str(row.get("provider") or ""),
            model_name=str(row.get("model_name") or ""),
            execution_id=row.get("execution_id"),
            agent_id=row.get("agent_id"),
            prompt_tokens=int(row.get("prompt_tokens") or 0),
            completion_tokens=int(row.get("completion_tokens") or 0),
            total_tokens=int(row.get("total_tokens") or 0),
            cost_usd=float(row.get("cost_usd") or 0.0),
            cost_known=bool(row.get("cost_known", True)),
            cost_source=str(row.get("cost_source") or "table"),
            duration_ms=int(row.get("duration_ms") or 0),
            is_error=bool(row.get("is_error", False)),
            status="error" if row.get("is_error") else "success",
            created_at=parse_datetime(row.get("created_at")),
        )


McpCallConnection = CountedConnection[McpCall]
