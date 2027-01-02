"""MCP Gateway schemas - chat, completion, models, cost tracking."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.deployment import DEFAULT_MODEL
from app.core.enums import LLMProvider

# ─── Chat/Completion ────────────────────────────────

class ChatMessage(BaseModel):
    role: str = Field(..., pattern=r"^(system|user|assistant|tool)$")
    content: str
    name: str | None = Field(None, max_length=64)
    tool_calls: list[dict] | None = None
    tool_call_id: str | None = None


class ChatCompletionRequest(BaseModel):
    model: str = Field(default=DEFAULT_MODEL, max_length=128)
    messages: list[ChatMessage]
    temperature: float | None = Field(None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(None, ge=1, le=128000)
    stream: bool = False
    tools: list[dict] | None = None
    tool_choice: str | None = None  # "auto", "required", "none", or specific tool
    # A/B routing: when set (and the workspace has a running test for
    # the prompt, or the named test is running), the gateway picks a
    # variant per the test's traffic_split, uses its content as the
    # system prompt, and records which variant served the request.
    prompt_id: str | None = None
    ab_test_id: str | None = None


class ChatCompletionResponse(BaseModel):
    id: str
    model: str
    provider: LLMProvider
    choices: list[dict]
    usage: dict  # {prompt_tokens, completion_tokens, total_tokens}
    cost_usd: float
    created: datetime
    # A/B routing: the variant that served this request, when the request
    # ran through a running test. None when no test was in play.
    ab_variant_id: str | None = None
    # The gateway run row that owns this call. Bare-model eval cases
    # and judge calls keep it so their results link to a trace; the
    # id is the chatcmpl id's run, not the call id.
    run_id: str | None = None
    # Wall time of the run, for the chat receipt (#560). None when
    # the serving path did not time it.
    duration_ms: int | None = None


# ─── MCP server tools (live, from the server object) ──────────

class MCPToolInfo(BaseModel):
    name: str
    description: str = ""


# ─── Models ─────────────────────────────────────────

class ModelInfo(BaseModel):
    id: str  # e.g. "openai/gpt-4o"
    provider: LLMProvider
    model_name: str
    capabilities: list[str]
    input_price_per_1k: float
    output_price_per_1k: float
    context_window: int
    max_output_tokens: int
    is_active: bool
    description: str | None


class ModelListResponse(BaseModel):
    models: list[ModelInfo]
    total: int


# ─── Cost Dashboard ─────────────────────────────────

class CostSummary(BaseModel):
    total_cost_usd: float = 0
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_tokens: int = 0
    total_calls: int = 0
    avg_cost_per_call: float = 0
    period_days: int = 30


class CostByProvider(BaseModel):
    provider: LLMProvider
    cost_usd: float
    calls: int
    tokens: int


class CostByModel(BaseModel):
    model: str
    provider: LLMProvider
    cost_usd: float
    calls: int
    tokens: int


class CostDashboardResponse(BaseModel):
    summary: CostSummary
    by_provider: list[CostByProvider]
    by_model: list[CostByModel]


# ─── Provider Config ────────────────────────────────

class ProviderConfigCreate(BaseModel):
    provider: LLMProvider
    api_key: str = Field(..., min_length=1)
    base_url: str | None = None
    default_model: str | None = None
    # Human name for a custom provider ("My vLLM box"). Ignored for the
    # hardcoded providers, which already have their own labels.
    display_name: str | None = Field(None, max_length=80)
    config: dict | None = None


class ProviderConfigResponse(BaseModel):
    provider: LLMProvider
    default_model: str | None
    display_name: str | None = None
    # Dify-style masked hint (first 2 + *** + last 2). The full key is
    # never returned; this only lets the user tell keys apart.
    key_hint: str | None = None
    is_configured: bool
    base_url: str | None
    health: str = "unknown"
    last_tested_at: datetime | str | None = None
    last_error: str | None = None
    created_at: datetime


class ProviderModelsResponse(BaseModel):
    provider: LLMProvider
    models: list[str]


class FetchModelsRequest(BaseModel):
    """Fetch a live model list without saving: key + URL ride in the body
    (never in a query string) and are not stored."""

    base_url: str | None = None
    api_key: str | None = None


class DetectProviderRequest(BaseModel):
    """Detect the provider from a pasted key: the key rides in the body,
    never in a query string (a query string lands the key in server
    access logs, proxy logs and browser history)."""

    api_key: str = Field(..., min_length=3)


# ─── MCP Server Marketplace ─────────────────────────

class MCPMarketplaceItem(BaseModel):
    """A curated MCP server listing for one-click discovery.

    Remote servers carry a url + transport + auth_type instead of a
    command; stdio servers carry command + args. tools is the tool
    list the server exposes, verified against the upstream README.
    """

    id: str
    name: str
    description: str
    command: str = ""
    args: list[str] = []
    env_vars: list[str] = []
    homepage: str
    category: str
    url: str | None = None
    transport: str = "stdio"
    auth_type: str = "none"
    tools: list[str] = []


# ─── Custom MCP Servers (user-added) ──────────────────
# Any MCP server by URL. Remote transports are Streamable HTTP first,
# SSE second; stdio is admin-only, disabled by default, and gated by an
# explicit command allowlist (see custom_mcp_service). Header values may
# reference {{secrets.NAME}}; they are resolved server-side at call time
# and stored with the placeholder intact.

class CustomMCPServerCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    url: str | None = None
    transport: str = Field("streamable-http", pattern=r"^(streamable-http|sse|stdio)$")
    auth_type: str = Field("none", pattern=r"^(none|bearer|headers)$")
    auth_token: str | None = None
    headers: dict[str, str] | None = None
    command: str | None = None
    args: list[str] | None = None
    env: dict[str, str] | None = None
    # Per-server timeout (LibreChat timeout/initTimeout pattern): test,
    # handshake and tool calls all give up after this many seconds.
    timeout_seconds: int = Field(15, ge=5, le=120)


class CustomMCPServerUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=80)
    url: str | None = None
    transport: str | None = Field(None, pattern=r"^(streamable-http|sse|stdio)$")
    auth_type: str | None = Field(None, pattern=r"^(none|bearer|headers)$")
    auth_token: str | None = None
    headers: dict[str, str] | None = None
    command: str | None = None
    args: list[str] | None = None
    env: dict[str, str] | None = None
    timeout_seconds: int | None = Field(None, ge=5, le=120)
    enabled: bool | None = None


class CustomMCPServerResponse(BaseModel):
    id: str
    workspace_id: str | None = None
    name: str
    url: str | None = None
    transport: str
    auth_type: str
    has_auth_token: bool = False
    # Names only: header/env values may hold keys, so they are never
    # returned. The edit form shows "saved, leave blank to keep".
    header_names: list[str] = []
    env_names: list[str] = []
    command: str | None = None
    args: list[str] | None = None
    timeout_seconds: int = 15
    enabled: bool = True
    tool_count: int | None = None
    tools: list[dict] | None = None
    tool_pins: dict = {}
    tool_arg_policies: dict = {}
    health: str = "unknown"
    last_tested_at: str | None = None
    last_error: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class CustomMCPServerTestResult(BaseModel):
    server_id: str
    success: bool
    message: str
    tools: list[dict] = []
    changed_tools: list[str] = []
