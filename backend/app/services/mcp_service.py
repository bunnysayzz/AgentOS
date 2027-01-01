"""MCP Gateway service - LLM provider abstraction, model routing, cost governance (Firestore)."""

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import httpx

from app.core.collections import LLM_CALLS, MCP_MARKETPLACE_COLLECTION, MODEL_REGISTRY
from app.core.db import AnyDB, stamp
from app.core.enums import LLMProvider
from app.schemas.mcp import ChatCompletionRequest, ChatCompletionResponse, ChatMessage
from app.services.provider_metadata import (
    get_fallback_chain,
    get_provider_metadata,
    is_dead_key_error,
    is_provider_outage_error,
    is_rate_limit_error,
)
from app.services.provider_service import (
    get_api_key_for_provider,
    get_provider_config,
    get_workspace_provider_config,
    list_provider_configs,
)

# ─── Curated MCP server catalog (marketplace) ────────
# Best open-source MCP servers, verified live 2026-12-06: every entry
# exists, is open source, and its command/URL/tools were checked against
# the upstream README. Reference servers come from
# modelcontextprotocol/servers (92.5k stars, pushed 2026-12-05).
# Deliberately NOT listed: the reference postgres, sqlite, brave-search
# and slack servers (their npm packages are archived; the postgres one
# has a read-only bypass finding), the Supabase hosted server (URL
# unverified), and Slack's hosted server (exact path unverified).
# DBHub replaces the archived postgres server; korotovsky's Slack server
# replaces the archived slack one; GitHub's official remote server
# replaces the archived github one.
MCP_MARKETPLACE: list[dict] = [
    {
        "id": "filesystem",
        "name": "Filesystem",
        "description": "Read, write, and organize files on the local machine with sandboxed path access.",
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-filesystem", "/path/to/allowed/dir"],
        "env_vars": [],
        "homepage": "https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem",
        "category": "storage",
        "url": None,
        "transport": "stdio",
        "auth_type": "none",
        "tools": ["read_file", "write_file", "edit_file", "list_directory", "search_files", "move_file", "create_directory", "get_file_info"],
    },
    {
        "id": "fetch",
        "name": "Fetch",
        "description": "Fetch any URL and convert it to markdown for reading by an agent.",
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-fetch"],
        "env_vars": [],
        "homepage": "https://github.com/modelcontextprotocol/servers/tree/main/src/fetch",
        "category": "data",
        "url": None,
        "transport": "stdio",
        "auth_type": "none",
        "tools": ["fetch"],
    },
    {
        "id": "git",
        "name": "Git",
        "description": "Read, search, and manipulate Git repos: status, diffs, log, commits, branches.",
        "command": "uvx",
        "args": ["mcp-server-git", "--repository", "/path/to/repo"],
        "env_vars": [],
        "homepage": "https://github.com/modelcontextprotocol/servers/tree/main/src/git",
        "category": "dev",
        "url": None,
        "transport": "stdio",
        "auth_type": "none",
        "tools": ["git_status", "git_diff_unstaged", "git_diff_staged", "git_log", "git_commit", "git_add"],
    },
    {
        "id": "memory",
        "name": "Memory (Knowledge Graph)",
        "description": "Persistent knowledge-graph memory so agents remember facts across sessions.",
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-memory"],
        "env_vars": [],
        "homepage": "https://github.com/modelcontextprotocol/servers/tree/main/src/memory",
        "category": "data",
        "url": None,
        "transport": "stdio",
        "auth_type": "none",
        "tools": ["create_entities", "create_relations", "add_observations", "read_graph", "search_nodes", "open_nodes"],
    },
    {
        "id": "sequential-thinking",
        "name": "Sequential Thinking",
        "description": "Structured step-by-step reasoning for complex problems - better than one-shot answers.",
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-sequential-thinking"],
        "env_vars": [],
        "homepage": "https://github.com/modelcontextprotocol/servers/tree/main/src/sequentialthinking",
        "category": "dev",
        "url": None,
        "transport": "stdio",
        "auth_type": "none",
        "tools": ["sequentialthinking"],
    },
    {
        "id": "time",
        "name": "Time",
        "description": "Current time and timezone conversion, so agents stop guessing the date.",
        "command": "uvx",
        "args": ["mcp-server-time", "--local-timezone", "UTC"],
        "env_vars": [],
        "homepage": "https://github.com/modelcontextprotocol/servers/tree/main/src/time",
        "category": "dev",
        "url": None,
        "transport": "stdio",
        "auth_type": "none",
        "tools": ["get_current_time", "convert_time"],
    },
    {
        "id": "github",
        "name": "GitHub",
        "description": "GitHub's official MCP server: search repos and code, read issues and PRs, open and merge PRs. Needs a GitHub token.",
        "command": "",
        "args": [],
        "env_vars": ["GITHUB_PERSONAL_ACCESS_TOKEN"],
        "homepage": "https://github.com/github/github-mcp-server",
        "category": "dev",
        "url": "https://api.githubcopilot.com/mcp/",
        "transport": "streamable-http",
        "auth_type": "bearer",
        "tools": ["search_repositories", "search_code", "search_issues", "list_issues", "list_pull_requests", "create_pull_request", "merge_pull_request", "get_file_contents", "create_or_update_file", "add_issue_comment"],
    },
    {
        "id": "slack",
        "name": "Slack",
        "description": "Read channels, search messages, and post to a Slack workspace. Needs a Slack token.",
        "command": "npx",
        "args": ["-y", "slack-mcp-server@latest", "--transport", "stdio"],
        "env_vars": ["SLACK_MCP_XOXB_TOKEN"],
        "homepage": "https://github.com/korotovsky/slack-mcp-server",
        "category": "automation",
        "url": None,
        "transport": "stdio",
        "auth_type": "none",
        "tools": ["channels_list", "conversations_history", "conversations_replies", "conversations_add_message", "conversations_search_messages"],
    },
    {
        "id": "playwright",
        "name": "Playwright",
        "description": "Drive a real browser: navigate pages, click, fill forms, and take screenshots.",
        "command": "npx",
        "args": ["@playwright/mcp@latest"],
        "env_vars": [],
        "homepage": "https://github.com/microsoft/playwright-mcp",
        "category": "browser",
        "url": None,
        "transport": "stdio",
        "auth_type": "none",
        "tools": ["browser_navigate", "browser_snapshot", "browser_click", "browser_evaluate", "browser_fill_form", "browser_take_screenshot"],
    },
    {
        "id": "firecrawl",
        "name": "Firecrawl",
        "description": "Crawl and scrape websites into clean markdown for grounding and research. Needs a Firecrawl API key.",
        "command": "npx",
        "args": ["-y", "firecrawl-mcp"],
        "env_vars": ["FIRECRAWL_API_KEY"],
        "homepage": "https://github.com/firecrawl/firecrawl-mcp-server",
        "category": "data",
        "url": None,
        "transport": "stdio",
        "auth_type": "none",
        "tools": ["firecrawl_search", "firecrawl_scrape", "firecrawl_crawl", "firecrawl_map"],
    },
    {
        "id": "dbhub",
        "name": "DBHub",
        "description": "Query Postgres, MySQL, SQLite and more over one MCP server. Replace the DSN with your own database URL.",
        "command": "npx",
        "args": ["-y", "@bytebase/dbhub@latest", "--dsn", "postgresql://localhost/mydb"],
        "env_vars": [],
        "homepage": "https://github.com/bytebase/dbhub",
        "category": "data",
        "url": None,
        "transport": "stdio",
        "auth_type": "none",
        "tools": ["execute_sql", "explain_sql"],
    },
]




def list_marketplace(db: AnyDB | None = None) -> list[dict]:
    """Return the curated MCP server catalog.

    Data-driven now (T-29): the collection ``mcp_marketplace`` is the
    source, seeded with the curated 11 on first read. The hardcoded
    list below is only the seed source, never the runtime source.
    Without a db (older callers, scripts) the seed list is returned
    as-is. The seed runs on every read so a stale catalog refreshes;
    seed_marketplace only writes rows that actually changed. The
    ``seeded`` marker is storage-only and stripped from the output.
    """
    if db is None:
        return [dict(entry) for entry in MCP_MARKETPLACE]
    seed_marketplace(db)
    rows = db.query(MCP_MARKETPLACE_COLLECTION)
    out = []
    for r in rows:
        row = dict(r)
        row.pop("seeded", None)
        out.append(row)
    out.sort(key=lambda r: (r.get("category") or "", r.get("name") or ""))
    return out


# Ids of reference servers the curated list deliberately excludes
# (archived npm packages, see the comment above MCP_MARKETPLACE).
# Rows with these ids predate the ``seeded`` marker, so they carry no
# marker of their own; the seed still prunes them by id. An admin who
# really wants one back can re-add it under a different id.
EXCLUDED_MARKETPLACE_IDS = frozenset({"postgres", "brave-search", "sqlite"})


def seed_marketplace(db: AnyDB) -> int:
    """Seed the marketplace collection from the curated list.

    Curated rows are refreshed when the seed changes (a stale catalog
    updates on the next read instead of sitting there forever), so a
    curated row's fields are owned by the seed. Rows that left the
    curated list are deleted on the next seed, but only when they are
    known seed rows: either they carry the ``seeded`` marker the seed
    stamps on every row it writes, or their id is one of the
    deliberately excluded reference servers in
    ``EXCLUDED_MARKETPLACE_IDS`` (pre-marker rows). Admin-added rows
    (ids outside the curated list, no marker, not excluded) are never
    touched. Returns the number of rows written or deleted.
    """
    curated_ids = {str(entry["id"]) for entry in MCP_MARKETPLACE}
    existing = {str(r.get("id")): r for r in db.query(MCP_MARKETPLACE_COLLECTION)}
    written = 0
    for entry in MCP_MARKETPLACE:
        row = existing.get(str(entry["id"]))
        if row is None:
            db.set(MCP_MARKETPLACE_COLLECTION, str(entry["id"]), dict(entry, seeded=True))
            written += 1
        elif any(row.get(k) != v for k, v in entry.items()):
            db.set(MCP_MARKETPLACE_COLLECTION, str(entry["id"]), dict(entry, seeded=True))
            written += 1
    for row_id, row in existing.items():
        if row_id in curated_ids:
            continue
        if row.get("seeded") or row_id in EXCLUDED_MARKETPLACE_IDS:
            db.delete(MCP_MARKETPLACE_COLLECTION, row_id)
            written += 1
    return written


def add_marketplace_entry(db: AnyDB, entry: dict) -> dict:
    """Add one marketplace entry (admin only, via the API)."""
    from app.core.db import new_id

    item = dict(entry)
    item.setdefault("id", new_id())
    item.setdefault("args", [])
    item.setdefault("env_vars", [])
    item.setdefault("category", "Community")
    item.setdefault("url", None)
    item.setdefault("transport", "stdio")
    item.setdefault("auth_type", "none")
    item.setdefault("tools", [])
    db.set(MCP_MARKETPLACE_COLLECTION, str(item["id"]), item)
    return item


def delete_marketplace_entry(db: AnyDB, entry_id: str) -> bool:
    """Delete one marketplace entry. Returns False when it did not exist."""
    row = db.get(MCP_MARKETPLACE_COLLECTION, str(entry_id))
    if row is None:
        return False
    db.delete(MCP_MARKETPLACE_COLLECTION, str(entry_id))
    return True


from app.services.model_pricing import (
    CANONICAL_DEFAULT_MODELS,
    MODEL_PRICING,
    calculate_cost,
    calculate_cost_detailed,
    estimate_cost,
    price_call,
)

# ─── Default model pricing (per 1K tokens in USD) ──
# One table lives in model_pricing.py now; every cost surface (budget,
# dashboard, telemetry, trace) reads it through calculate_cost, so the
# numbers cannot drift apart again. Kept here as an alias because the
# models endpoint and the seeder read it from this module. It is built
# from the ONE canonical catalog (CANONICAL_DEFAULT_MODELS), so the seed
# and the empty-registry fallback can never disagree again (bug 15).
DEFAULT_MODEL_PRICING: dict[str, dict] = {
    entry["model_name"]: {
        "input": MODEL_PRICING[entry["model_name"]]["input"],
        "output": MODEL_PRICING[entry["model_name"]]["output"],
        "context": entry["context"],
    }
    for entry in CANONICAL_DEFAULT_MODELS
}


def canonical_fallback_models() -> list[dict]:
    """The canonical catalog as plain rows (provider + pricing + context).

    The single source the /mcp/models and GraphQL fallbacks return when
    the registry is empty - the same set the seeder writes, with the
    provider stated, not guessed from the model name.
    """
    return [
        {
            "provider": entry["provider"],
            "model_name": entry["model_name"],
            "input_price_per_1k": DEFAULT_MODEL_PRICING[entry["model_name"]]["input"],
            "output_price_per_1k": DEFAULT_MODEL_PRICING[entry["model_name"]]["output"],
            "context_window": entry["context"],
        }
        for entry in CANONICAL_DEFAULT_MODELS
    ]


# ─── Errors ──────────────────────────────────────────


class MCPError(Exception):
    def __init__(
        self,
        message: str,
        status_code: int = 400,
        retry_after: float | None = None,
    ):
        self.message = message
        self.status_code = status_code
        # Seconds to wait before retrying, from the provider's
        # Retry-After header (None when the provider sent none).
        self.retry_after = retry_after
        super().__init__(self.message)


class ModelNotFoundError(MCPError):
    def __init__(self, model: str):
        super().__init__(f"Model '{model}' not found or not available", status_code=404)


# ─── Friendly error translation ───────────────────────
# Provider errors are translated to plain-language messages for the user.
# Raw bodies, URLs and API keys NEVER reach the chat UI.


def _provider_label(provider) -> str:
    """Human-readable label for an LLMProvider value."""
    value = provider.value if hasattr(provider, "value") else str(provider)
    names = {
        "openai": "OpenAI",
        "anthropic": "Anthropic",
        "google": "Google Gemini",
        "groq": "Groq",
        "mistral": "Mistral",
        "deepseek": "DeepSeek",
        "openrouter": "OpenRouter",
        "cerebras": "Cerebras",
        "agentrouter": "AgentRouter",
        "ollama": "Ollama",
        "llmapi": "LLM API",
    }
    if value in names:
        return names[value]
    return value.replace("_", " ").title()


def _friendly_http_error(
    status_code: int,
    provider: str,
    model: str = "",
    body_text: str = "",
) -> str:
    """Map a provider HTTP error to a clear, user-safe message.

    Never includes the raw body, the request URL, or the API key - only the
    provider name, the status code, and (for model problems) the model.
    """
    low = (body_text or "").lower()
    model_problem = "model" in low and any(
        token in low for token in ("not exist", "not found", "not available", "unknown", "access")
    )

    if model_problem and status_code in (400, 403, 404):
        name = model or "selected"
        return (
            f"{_provider_label(provider)} doesn't have the model '{name}' "
            f"(HTTP {status_code}). Pick another model from the list."
        )
    if status_code in (401, 403):
        return (
            f"{_provider_label(provider)} rejected the API key (HTTP {status_code}). "
            "Update the key on the Providers page and try again."
        )
    if status_code == 402:
        return (
            f"{_provider_label(provider)} needs billing or credits (HTTP 402). "
            "Top up your account on the provider's site."
        )
    if status_code == 404:
        return (
            f"{_provider_label(provider)} endpoint not found (HTTP 404). "
            "Check the base URL on the Providers page."
        )
    if status_code == 429 or "rate limit" in low or "quota" in low or "resource_exhausted" in low:
        return (
            f"{_provider_label(provider)} hit a rate or quota limit (HTTP {status_code}). "
            "Wait a moment and try again."
        )
    if status_code == 400:
        return f"{_provider_label(provider)} rejected the request (HTTP 400). Try a different prompt."
    if status_code >= 500:
        return f"{_provider_label(provider)} is having server issues (HTTP {status_code}). Try again shortly."
    return f"{_provider_label(provider)} request failed (HTTP {status_code})."


def _check_provider_response(
    resp: httpx.Response,
    provider: str,
    model: str = "",
) -> None:
    """Raise a friendly MCPError for non-2xx provider responses."""
    if resp.status_code < 400:
        return
    try:
        body = resp.text[:500]
    except Exception:
        body = ""
    raise MCPError(
        _friendly_http_error(resp.status_code, provider, model, body),
        status_code=resp.status_code,
        retry_after=_parse_retry_after(resp.headers.get("retry-after")),
    )


def _connect_error_message(provider: str, exc: Exception) -> str:
    """Plain-language transport failure (no URLs, no raw bodies, no keys)."""
    name = _provider_label(provider)
    low = str(exc).lower()
    if "timeout" in low or "timed out" in low:
        return f"{name} timed out. Try again in a moment."
    if "resolve" in low or "dns" in low or "connection" in low:
        return (
            f"Couldn't reach {name}. Check the base URL on the Providers page, "
            "or try again later."
        )
    return f"Couldn't reach {name}. Try again in a moment."


def _raise_connect_error(provider: str, exc: Exception) -> None:
    """Raise a friendly MCPError for transport/connection failures."""
    message = _connect_error_message(provider, exc)
    raise MCPError(message, 504 if "timed out" in message.lower() else 502)


# ─── Transient 429 retry ─────────────────────────────────────
# When a provider answers HTTP 429 (transient rate limit), retry THAT
# provider with exponential backoff before falling back: falling back
# at once turns a brief rate limit into a failure on a different
# provider, and the fallback's error then masks the real cause (live
# case: Mistral 429 -> AgentRouter 502, and the member error showed
# only the 502). A 402 / quota / billing error is NOT retried: it
# will not clear on retry, so it falls through at once.
_429_MAX_RETRIES = 3
_429_BACKOFF_BASE_S = 1.0
_429_BACKOFF_CAP_S = 10.0
_429_RETRY_AFTER_CAP_S = 10.0


def _parse_retry_after(value: str | None) -> float | None:
    """Parse a Retry-After header (seconds, or an HTTP date) to seconds."""
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime

        dt = parsedate_to_datetime(value)
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    except Exception:
        return None


def _is_transient_rate_limit_error(exc: Exception, error_str: str) -> bool:
    """True for a transient HTTP 429 (rate limit, retryable).

    The MCPError status code is authoritative. The message text is the
    fallback for errors raised without one. A 402 / quota / billing
    error is never transient: retrying will not clear it.
    """
    if isinstance(exc, MCPError):
        return exc.status_code == 429
    low = (error_str or "").lower()
    if "402" in low or "payment required" in low or "insufficient balance" in low:
        return False
    return "429" in low or "too many requests" in low


def _rate_limit_backoff(attempt: int, retry_after: float | None) -> float:
    """Exponential backoff for a transient 429 retry (attempt is 1-based).

    Honors the provider's Retry-After when present, capped so one
    sleep never blocks the run for long.
    """
    delay = min(_429_BACKOFF_BASE_S * (2 ** (attempt - 1)), _429_BACKOFF_CAP_S)
    if retry_after is not None:
        delay = max(delay, min(retry_after, _429_RETRY_AFTER_CAP_S))
    return delay


def _provider_from_url(base_url: str) -> str:
    """Best-effort provider id from an OpenAI-compatible base URL.

    Matches against the hostname only. Matching the whole URL mislabels
    providers whose path carries another provider's name: Groq's
    ``https://api.groq.com/openai/v1`` used to come back as ``openai``,
    and Google's ``.../v1beta/openai/`` base URL did the same, so every
    Groq error was reported to the user as an OpenAI error.
    """
    try:
        host = (urlparse(base_url or "").hostname or "").lower()
    except Exception:
        host = (base_url or "").lower()
    for name in (
        "openai", "anthropic", "google", "groq", "mistral", "deepseek",
        "openrouter", "cerebras", "ollama", "agentrouter",
    ):
        if name in host:
            return name
    return "this provider"


# ─── Model Registry ────────────────────────────────


async def get_available_models(
    db: AnyDB, provider: LLMProvider | None = None
) -> list[dict]:
    """List all available models, optionally filtered by provider."""
    rows = [
        r for r in db.query(MODEL_REGISTRY)
        if r.get("is_active") and not r.get("is_deprecated") and not r.get("deleted_at")
        and (provider is None or r.get("provider") == provider.value)
    ]
    rows.sort(key=lambda r: (r.get("provider") or "", r.get("model_name") or ""))
    return rows


# Seeded models a provider shut down. A registry row for one can never
# succeed again, so the seeder marks it deprecated instead of leaving it
# in the catalogue. (Groq retired llama-3.3-70b-versatile on 2026-08-16;
# its recommended replacement, openai/gpt-oss-120b, is in the canonical
# set as bare gpt-oss-120b under groq.)
RETIRED_SEEDED_MODELS: list[tuple[str, str]] = [
    ("groq", "llama-3.3-70b-versatile"),
]


def _bare_model_name(model_name: str) -> str:
    """Model name with any provider/ prefix stripped (openai/gpt-oss-120b
    is the same model as gpt-oss-120b). Seed rows stored with a prefix
    must still match their canonical entry, or the catalogue keeps both
    spellings and two sessions can disagree (bug 15)."""
    return (model_name or "").strip().rsplit("/", 1)[-1]


async def seed_default_models(db: AnyDB) -> int:
    """Upsert the canonical default catalog into the registry.

    Idempotent and convergent, not seed-once-if-empty: a missing canonical
    model is added, a present one gets its provider, name spelling,
    prices and context refreshed, exact duplicates are removed, and
    retired seeded models are marked deprecated. Custom (non-canonical)
    rows are never touched, and an admin's is_active/is_deprecated flags
    on a canonical row are left alone (only prices/context are
    refreshed). Returns the number of canonical models ADDED (0 when
    the catalog was already there), so the second seed is still 0.
    """
    rows = db.query(MODEL_REGISTRY)
    added = 0
    for entry in CANONICAL_DEFAULT_MODELS:
        model_name = entry["model_name"]
        pricing = DEFAULT_MODEL_PRICING[model_name]
        matches = [
            r for r in rows
            if _bare_model_name(r.get("model_name") or "") == model_name
        ]
        if matches:
            row = matches[0]
            row["provider"] = entry["provider"]
            row["model_name"] = model_name
            row["input_price_per_1k"] = pricing["input"]
            row["output_price_per_1k"] = pricing["output"]
            row["context_window"] = pricing["context"]
            db.set(MODEL_REGISTRY, row["id"], dict(row))
            for dup in matches[1:]:
                db.delete(MODEL_REGISTRY, dup["id"])
            continue
        model = stamp({
            "provider": entry["provider"],
            "model_name": model_name,
            "input_price_per_1k": pricing["input"],
            "output_price_per_1k": pricing["output"],
            "context_window": pricing["context"],
            "max_output_tokens": 8192,
            "is_active": True,
            "is_deprecated": False,
            "capabilities": ["chat", "function_calling", "streaming"],
            "description": None,
            "registry_metadata": None,
        })
        db.add(MODEL_REGISTRY, model)
        rows.append(model)
        added += 1
    for provider, model_name in RETIRED_SEEDED_MODELS:
        for row in rows:
            if (
                _bare_model_name(row.get("model_name") or "") == model_name
                and row.get("provider") == provider
                and not row.get("is_deprecated")
            ):
                row["is_deprecated"] = True
                db.set(MODEL_REGISTRY, row["id"], dict(row))
    return added


def _record_call(
    db: AnyDB,
    workspace_id: str | None,
    agent_id: str | None,
    execution_id: str | None,
    provider: LLMProvider,
    model_name: str,
    system_prompt: str | None,
    messages: list[dict],
    temperature: float,
    max_tokens: int | None,
    response_content: str,
    finish_reason: str,
    prompt_tokens: int,
    completion_tokens: int,
    cost_usd: float,
    duration_ms: int,
    is_error: bool,
    error_message: str | None,
    is_streaming: bool,
    cost_known: bool = True,
    cost_source: str = "table",
    eval_run_id: str | None = None,
    trace_id: str | None = None,
    user_id: str | None = None,
    ab_variant_id: str | None = None,
    tool_names: list[str] | None = None,
    cost_breakdown: dict | None = None,
    usage_estimated: bool = False,
    key_source: str | None = None,
) -> dict:
    """Persist an LLM call record to Firestore.

    ``cost_known`` is False when the model has no price anywhere: the
    recorded cost is then 0.0, and every surface that sums this ledger
    can say the cost is unknown instead of showing a made-up number.
    ``eval_run_id`` tags judge and agent calls made by an eval run, so
    eval spend can be separated from user spend (telemetry S7).
    ``user_id`` tags the call with the user who ran it, so per-user
    budgets and the by-user cost breakdown read the same ledger.
    ``ab_variant_id`` tags the call with the A/B variant it served,
    so the ledger records which variant each run's spend belongs to.
    """
    call = stamp({
        "workspace_id": str(workspace_id) if workspace_id else None,
        "agent_id": str(agent_id) if agent_id else None,
        "user_id": str(user_id) if user_id else None,
        "execution_id": str(execution_id) if execution_id else None,
        "provider": provider.value,
        "model_name": model_name,
        "system_prompt": system_prompt,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "response_content": response_content,
        "finish_reason": finish_reason,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "cost_usd": cost_usd,
        "cost_known": bool(cost_known),
        "cost_source": cost_source,
        "eval_run_id": str(eval_run_id) if eval_run_id else None,
        "trace_id": str(trace_id) if trace_id else None,
        "ab_variant_id": str(ab_variant_id) if ab_variant_id else None,
        # Tools this model call invoked, for cost attribution by tool.
        # Empty for a plain answer; the breakdown splits the call cost
        # evenly across the distinct names.
        "tool_names": sorted({str(t) for t in (tool_names or []) if t}),
        "cost_breakdown": cost_breakdown,
        # True when the provider reported no (or zero) usage and the
        # token counts are a chars/4 estimate (#446), so surfaces can
        # label them instead of presenting an estimate as measured.
        "usage_estimated": bool(usage_estimated),
        # Whose key paid: "platform" (instance key, counts against
        # hosted free-credit caps), "byok" (workspace override or a
        # session key, never counts), or None when no key was used.
        "key_source": key_source,
        "duration_ms": duration_ms,
        "is_cached": False,
        "is_error": is_error,
        "error_message": error_message,
        "is_streaming": is_streaming,
    })
    db.add(LLM_CALLS, call)
    return call


# Providers that use native (non-OpenAI) API formats
_NATIVE_PROVIDERS = {LLMProvider.ANTHROPIC, LLMProvider.GOOGLE}


def _is_native_provider(provider: LLMProvider) -> bool:
    """Check if a provider uses a native (non-OpenAI) API format."""
    return provider in _NATIVE_PROVIDERS


def _clean_messages(messages: list[dict]) -> list[dict]:
    """Strip null-only keys (name/tool_calls/tool_call_id) from message dicts.

    Pydantic's model_dump() emits ``name: null``, ``tool_calls: null`` and
    ``tool_call_id: null`` for plain user/system messages. Groq and Cerebras
    reject those with HTTP 400 ("Value is not nullable"), so drop them before
    sending to any OpenAI-compatible endpoint.
    """
    cleaned = []
    for m in messages:
        if not isinstance(m, dict):
            cleaned.append(m)
            continue
        # Drop None and empty-string values (OpenAI tool-calling assistant
        # messages carry ``content: null`` - an empty string can 400 on some
        # providers like Groq).
        cleaned.append({k: v for k, v in m.items() if v is not None and v != ""})
    return cleaned


# ─── Native tool formats (T-22) ────────────────────────────────
# OpenAI function schemas are the registry's native shape; Anthropic
# and Google need their own. The translators return (translated,
# warnings): a tool whose schema cannot be mapped is skipped with a
# warning naming it, and the warning rides the run trace, so the run
# shows why a tool never fired instead of silently dropping it.


def openai_tools_to_anthropic(tools: list[dict] | None) -> tuple[list[dict], list[str]]:
    """OpenAI function schemas -> Anthropic tools ({name, description, input_schema})."""
    out: list[dict] = []
    warnings: list[str] = []
    for tool in tools or []:
        fn = tool.get("function") or {}
        name = fn.get("name")
        params = fn.get("parameters") or {}
        if not name or not isinstance(params, dict) or params.get("type") != "object":
            warnings.append(
                f"tool '{name or tool}' skipped for Anthropic: needs an object parameter schema"
            )
            continue
        out.append({
            "name": name,
            "description": (fn.get("description") or "")[:1024],
            "input_schema": params,
        })
    return out, warnings


def openai_tools_to_gemini(tools: list[dict] | None) -> tuple[list[dict], list[str]]:
    """OpenAI function schemas -> Gemini functionDeclarations."""
    out: list[dict] = []
    warnings: list[str] = []
    for tool in tools or []:
        fn = tool.get("function") or {}
        name = fn.get("name")
        params = fn.get("parameters") or {}
        if not name or not isinstance(params, dict) or params.get("type") != "object":
            warnings.append(
                f"tool '{name or tool}' skipped for Gemini: needs an object parameter schema"
            )
            continue
        out.append({
            "name": name,
            "description": (fn.get("description") or "")[:1024],
            "parameters": params,
        })
    return out, warnings


def _anthropic_messages(messages: list[dict]) -> tuple[str | None, list[dict]]:
    """OpenAI-style messages -> Anthropic messages + system prompt.

    Assistant tool calls become ``tool_use`` blocks, tool results
    become ``tool_result`` blocks on a user turn. The old code passed
    tool messages through as-is, which Anthropic rejects.
    """
    system = None
    out: list[dict] = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            system = m.get("content") or system
            continue
        if role == "assistant":
            content: list[dict] = []
            if m.get("content"):
                content.append({"type": "text", "text": m["content"]})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    args = {}
                if not isinstance(args, dict):
                    args = {"input": args}
                content.append({
                    "type": "tool_use",
                    "id": tc.get("id") or "",
                    "name": fn.get("name") or "",
                    "input": args,
                })
            if not content:
                content.append({"type": "text", "text": ""})
            out.append({"role": "assistant", "content": content})
            continue
        if role == "tool":
            out.append({
                "role": "user",
                "content": [{
                    "type": "tool_result",
                    "tool_use_id": m.get("tool_call_id") or "",
                    "content": m.get("content") or "",
                }],
            })
            continue
        out.append({"role": "user", "content": m.get("content") or ""})
    return system, out


def _gemini_contents(messages: list[dict]) -> tuple[str | None, list[dict]]:
    """OpenAI-style messages -> Gemini contents + system instruction.

    Assistant is the ``model`` role here; assistant tool calls become
    ``functionCall`` parts and tool results become ``functionResponse``
    parts on the ``function`` role. The old code sent the literal
    "assistant" role, which Gemini rejects.
    """
    system = None
    contents: list[dict] = []
    call_names: dict[str, str] = {}
    for m in messages:
        role = m.get("role")
        if role == "system":
            system = m.get("content") or system
            continue
        if role == "assistant":
            parts: list[dict] = []
            if m.get("content"):
                parts.append({"text": m["content"]})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    args = {}
                if not isinstance(args, dict):
                    args = {"input": args}
                call_names[tc.get("id") or ""] = fn.get("name") or ""
                parts.append({"functionCall": {"name": fn.get("name") or "", "args": args}})
            if parts:
                contents.append({"role": "model", "parts": parts})
            continue
        if role == "tool":
            try:
                data = json.loads(m.get("content") or "{}")
            except Exception:
                data = {"result": m.get("content") or ""}
            if not isinstance(data, dict):
                data = {"result": data}
            name = call_names.get(m.get("tool_call_id") or "", "unknown")
            contents.append({
                "role": "function",
                "parts": [{"functionResponse": {"name": name, "response": data}}],
            })
            continue
        contents.append({"role": "user", "parts": [{"text": m.get("content") or ""}]})
    return system, contents


def _anthropic_url(base_url: str | None) -> str:
    base = (base_url or "https://api.anthropic.com").rstrip("/")
    if base.endswith("/v1"):
        return base + "/messages"
    return base + "/v1/messages"


def _google_url(base_url: str | None, model: str) -> str:
    base = (base_url or "https://generativelanguage.googleapis.com").rstrip("/")
    if base.endswith("/v1beta"):
        return f"{base}/models/{model}:generateContent"
    return f"{base}/v1beta/models/{model}:generateContent"


# ─── Real LLM API Calls ────────────────────────────


async def _call_openai_compatible(
    api_key: str,
    messages: list[dict],
    model: str,
    temperature: float,
    max_tokens: int | None,
    base_url: str = "https://api.openai.com/v1",
    tools: list[dict] | None = None,
    tool_choice: str | dict | None = None,
    provider: str = "",
) -> dict:
    """Call an OpenAI-compatible chat completions API."""
    body = {"model": model, "messages": messages, "temperature": temperature}
    if max_tokens:
        body["max_tokens"] = max_tokens
    if tools:
        body["tools"] = tools
    if tool_choice:
        body["tool_choice"] = tool_choice

    url = _pick_stream_url(base_url)
    provider = provider or _provider_from_url(base_url)
    from app.services.ssrf_guard import pin_if_custom
    import asyncio as _asyncio
    target = await _asyncio.to_thread(
        pin_if_custom, url, get_provider_metadata(provider).get("base_url")
    )
    try:
        async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
            r = await client.post(
                target.url,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", **target.headers},
                json=body,
                extensions=target.extensions or None,
            )
    except httpx.HTTPError as exc:
        _raise_connect_error(provider, exc)
    _check_provider_response(r, provider, model)
    return r.json()


async def _call_anthropic(
    api_key: str,
    messages: list[dict],
    model: str,
    temperature: float,
    max_tokens: int | None,
    tools: list[dict] | None = None,
    base_url: str | None = None,
) -> dict:
    """Call Anthropic messages API, with native tool calling.

    ``tools`` are already in Anthropic shape ({name, description,
    input_schema}); ``tool_use`` blocks come back translated into
    OpenAI-style ``tool_calls`` so the run loop sees one shape.
    ``base_url`` honors a custom provider endpoint (default
    api.anthropic.com). Empty content and tool_use-only responses are
    handled: the old code assumed ``content[0]["text"]`` and crashed.
    """
    system, chat_messages = _anthropic_messages(messages)

    body = {
        "model": model,
        "messages": chat_messages,
        "temperature": temperature,
        "max_tokens": max_tokens or 1024,
    }
    if system:
        body["system"] = system
    if tools:
        body["tools"] = tools

    from app.services.ssrf_guard import pin_if_custom
    import asyncio as _asyncio
    target = await _asyncio.to_thread(
        pin_if_custom, _anthropic_url(base_url), "https://api.anthropic.com"
    )
    try:
        async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
            r = await client.post(
                target.url,
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "Content-Type": "application/json",
                    **target.headers,
                },
                json=body,
                extensions=target.extensions or None,
            )
    except httpx.HTTPError as exc:
        _raise_connect_error("anthropic", exc)
    _check_provider_response(r, "anthropic", model)
    data = r.json()
    text_parts: list[str] = []
    tool_calls: list[dict] = []
    for block in data.get("content") or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and block.get("text"):
            text_parts.append(block["text"])
        elif block.get("type") == "tool_use":
            tool_calls.append({
                "id": block.get("id") or "",
                "type": "function",
                "function": {
                    "name": block.get("name") or "",
                    "arguments": json.dumps(block.get("input") or {}),
                },
            })
    finish = data.get("stop_reason") or "stop"
    if tool_calls and finish == "tool_use":
        finish = "tool_calls"
    usage = data.get("usage") or {}
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    cache_write = int(usage.get("cache_creation_input_tokens") or 0)
    return {
        "id": data.get("id"),
        "choices": [{
            "index": 0,
            "message": {
                "role": "assistant",
                "content": "".join(text_parts),
                "tool_calls": tool_calls,
            },
            "finish_reason": finish,
        }],
        "usage": {
            # Anthropic reports cache buckets beside input_tokens;
            # fold them in so buckets are subsets of the total.
            "prompt_tokens": usage.get("input_tokens", 0) + cache_read + cache_write,
            "completion_tokens": usage.get("output_tokens", 0),
            "total_tokens": usage.get("input_tokens", 0) + cache_read + cache_write + usage.get("output_tokens", 0),
            "cache_read_tokens": cache_read,
            "cache_write_tokens": cache_write,
        },
    }


def _mask_key(key: str) -> str:
    """Mask an API key so only the first 6 and last 4 characters are visible."""
    if not key or len(key) <= 12:
        return "****"
    return f"{key[:6]}{'*' * (len(key) - 10)}{key[-4:]}"


async def _call_google(
    api_key: str,
    messages: list[dict],
    model: str,
    temperature: float,
    max_tokens: int | None,
    tools: list[dict] | None = None,
    base_url: str | None = None,
) -> dict:
    """Call Google Gemini API, with native function calling.

    ``tools`` are already Gemini functionDeclarations. ``functionCall``
    parts come back translated into OpenAI-style ``tool_calls``.
    ``base_url`` honors a custom provider endpoint (default
    generativelanguage.googleapis.com). The key travels in the
    ``x-goog-api-key`` header, never in the URL, so transport errors
    and logs can't leak it.
    """
    system, contents = _gemini_contents(messages)

    body = {"contents": contents, "generationConfig": {"temperature": temperature}}
    if max_tokens:
        body["generationConfig"]["maxOutputTokens"] = max_tokens
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if tools:
        body["tools"] = [{"functionDeclarations": tools}]

    url = _google_url(base_url, model)
    from app.services.ssrf_guard import pin_if_custom
    import asyncio as _asyncio
    target = await _asyncio.to_thread(
        pin_if_custom, url, "https://generativelanguage.googleapis.com"
    )
    try:
        async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
            r = await client.post(
                target.url, json=body,
                headers={"x-goog-api-key": api_key, **target.headers},
                extensions=target.extensions or None,
            )
    except httpx.HTTPError as exc:
        _raise_connect_error("google", exc)
    _check_provider_response(r, "google", model)
    data = r.json()
    candidate = data.get("candidates", [{}])[0]
    content = candidate.get("content", {})
    parts = content.get("parts", [])
    text_parts: list[str] = []
    tool_calls: list[dict] = []
    for part in parts or []:
        if not isinstance(part, dict):
            continue
        if part.get("text"):
            text_parts.append(part["text"])
        fc = part.get("functionCall")
        if isinstance(fc, dict):
            tool_calls.append({
                "id": f"call-{len(tool_calls) + 1}",
                "type": "function",
                "function": {
                    "name": fc.get("name") or "",
                    "arguments": json.dumps(fc.get("args") or {}),
                },
            })
    finish = (candidate.get("finishReason") or "STOP").lower()
    if tool_calls and finish in ("tool_calls", "toolcalls"):
        finish = "tool_calls"
    elif finish not in ("stop", "tool_calls", "length"):
        finish = "stop"
    usage = data.get("usageMetadata", {})
    thoughts = int(usage.get("thoughtsTokenCount") or 0)
    return {
        "id": f"gemini-{datetime.now(timezone.utc).timestamp()}",
        "choices": [{
            "index": 0,
            "message": {
                "role": "assistant",
                "content": "".join(text_parts),
                "tool_calls": tool_calls,
            },
            "finish_reason": finish,
        }],
        "usage": {
            "prompt_tokens": usage.get("promptTokenCount", 0),
            "completion_tokens": usage.get("candidatesTokenCount", 0) + thoughts,
            "total_tokens": usage.get("totalTokenCount", 0),
            "cache_read_tokens": int(usage.get("cachedContentTokenCount") or 0),
            "reasoning_tokens": thoughts,
        },
    }


def _base_url_for_provider(provider: LLMProvider, provider_config: dict | None) -> str:
    """Base URL for an OpenAI-compatible call.

    A custom provider has no hardcoded endpoint, so a missing base URL is
    a configuration error, not a cue to fall back to api.openai.com: the
    old default posted the user's gateway key to OpenAI and failed there.
    """
    base_url = (provider_config.get("base_url") if provider_config else None) or ""
    if not base_url:
        base_url = get_provider_metadata(provider).get("base_url") or ""
    if not base_url:
        if provider == LLMProvider.CUSTOM:
            raise MCPError(
                "Custom provider has no base URL configured. "
                "Set a base URL on the Providers page, or choose a different provider.",
                status_code=400,
            )
        base_url = "https://api.openai.com/v1"
    return base_url


# ─── Chat/Completion ───────────────────────────────


def _build_system_message(messages) -> str | None:
    """Extract system message from messages array."""
    for msg in messages:
        if msg.role == "system":
            return msg.content
    return None


def _get_model_for_provider(provider: LLMProvider) -> str | None:
    """Get the default model name for a provider."""
    model_map = {
        LLMProvider.OPENAI: "gpt-4o-mini",
        LLMProvider.CUSTOM: "custom-model",
        LLMProvider.ANTHROPIC: "claude-3-5-haiku-20241022",
        LLMProvider.GOOGLE: "gemini-2.0-flash",
        LLMProvider.GOOGLE_VERTEX: "gemini-2.0-flash",
        # Groq shut down llama-3.3-70b-versatile on 2026-08-16; every call
        # to it now 404s. openai/gpt-oss-120b is Groq's recommended
        # replacement for it.
        LLMProvider.GROQ: "openai/gpt-oss-120b",
        LLMProvider.LLMAPI: "gpt-4o",
        LLMProvider.CEREBRAS: "gpt-oss-120b",
        LLMProvider.OPENROUTER: "meta-llama/llama-3.3-70b-instruct:free",
        LLMProvider.MISTRAL: "open-mistral-nemo",
        LLMProvider.HUGGINGFACE: "meta-llama/Llama-3.3-70B-Instruct",
        LLMProvider.DEEPSEEK: "deepseek-chat",
        LLMProvider.AGENTROUTER: "deepseek/deepseek-v4-flash",
        LLMProvider.OLLAMA: "llama3.2",
        LLMProvider.XAI: "grok-2-1212",
        LLMProvider.COHERE: "command-r-plus",
        LLMProvider.PERPLEXITY: "sonar-pro",
        LLMProvider.TOGETHERAI: "meta-llama/Llama-3.3-70B-Instruct-Turbo",
        LLMProvider.FIREWORKS: "accounts/fireworks/models/llama-v3p3-70b-instruct",
        LLMProvider.DEEPINFRA: "meta-llama/Meta-Llama-3.1-70B-Instruct",
        LLMProvider.NVIDIA_NIM: "meta/llama-3.1-8b-instruct",
        LLMProvider.NOVITA: "meta-llama/llama-3.3-70b-instruct",
        LLMProvider.SAMBANOVA: "Meta-Llama-3.3-70B-Instruct",
        LLMProvider.HYPERBOLIC: "meta-llama/Meta-Llama-3.1-70B-Instruct",
        LLMProvider.DATABRICKS: "databricks-meta-llama-3-1-70b-instruct",
        LLMProvider.DIGITALOCEAN: "llama-3.3-70b",
        LLMProvider.MOONSHOTAI: "moonshot-v1-128k",
        LLMProvider.VENICE: "llama-3.3-70b",
        LLMProvider.POOLSIDE: "poolside-1b",
        LLMProvider.IO_NET: "meta-llama/Meta-Llama-3.1-70B-Instruct",
        LLMProvider.NEBIUS: "meta-llama/Meta-Llama-3.1-70B-Instruct",
        LLMProvider.SCALEWAY: "llama-3.3-70b-instruct",
        LLMProvider.OVHCLOUD: "Meta-Llama-3.1-70B-Instruct",
        LLMProvider.SNOWFLAKE: "claude-3-5-sonnet",
        LLMProvider.HELICONE: "gpt-4o",
        LLMProvider.MODAL: "meta-llama/Meta-Llama-3.1-70B-Instruct",
        LLMProvider.BASETEN: "meta-llama/Meta-Llama-3.1-70B-Instruct",
        LLMProvider.CORTECS: "kimi-k2-instruct",
        LLMProvider.LLAMA: "llama-3.3-70b",
        LLMProvider.UPSTAGE: "solar-pro-2-preview",
        LLMProvider.SILICONFLOW: "meta-llama/Meta-Llama-3.1-70B-Instruct",
        LLMProvider.ALIBABA: "qwen-max",
        LLMProvider.TENCENT: "hunyuan-pro",
        LLMProvider.Z_AI: "glm-4-plus",
        LLMProvider.ZHIPU_ZAI: "glm-4-plus",
        LLMProvider.STEPFUN: "step-2-16k",
        LLMProvider.FRIENDLI: "meta-llama-3.3-70b-instruct",
        LLMProvider.CRUSOE: "meta-llama/Meta-Llama-3.1-70B-Instruct",
        LLMProvider.MEGANOVA: "llama-3.3-70b",
        LLMProvider.CHUTES: "meta-llama/Meta-Llama-3.1-70B-Instruct",
        LLMProvider.KILO: "gpt-4o",
        LLMProvider.AI_302: "gpt-4o",
        LLMProvider.ABACUS: "gpt-4o",
        LLMProvider.ANYAPI: "gpt-4o",
        LLMProvider.REGOLO: "gpt-4o",
        LLMProvider.REQUESTY: "gpt-4o",
        LLMProvider.ZENMUX: "gpt-4o",
        LLMProvider.SARVAM: "sarvam-m",
        LLMProvider.SCX_AI: "gpt-4o",
        LLMProvider.INFERENCE: "meta-llama/Meta-Llama-3.1-70B-Instruct",
        LLMProvider.GITHUB_COPILOT: "gpt-4o",
        LLMProvider.CLOUDFLARE_AI_GATEWAY: "gpt-4o",
        LLMProvider.GITLAB: "duo-chat-sonnet-4-5",
        LLMProvider.WATSONX: "ibm-granite/granite-3-8b-instruct",
        LLMProvider.AZURE: "gpt-4o",
        LLMProvider.AZURE_COGNITIVE: "gpt-4o",
        LLMProvider.OLLAMA_CLOUD: "llama3.3",
        LLMProvider.OPENCODE: "gpt-4o",
        LLMProvider.XIAOMI: "MiMo-7B-RL",
    }
    return model_map.get(provider)


# ─── One gateway ───────────────────────────────────────────────
# Every model call goes through ``route()`` below. The two public
# functions are thin wrappers over it: one returns the OpenAI-shaped
# response (and answers with a simulated reply when every provider
# fails), the other returns the raw first-choice message so a
# tool-calling loop can run. The streaming entry point keeps its own
# transport loop but shares the run and reservation helpers here, so
# a streamed call is a traced run too.
#
# A call that arrives with a run row (the agent runtime, the team
# supervisor) belongs to that run: the caller owns the run record,
# the trace step and telemetry, and the gateway only records the
# ledger row. A call with no run (raw chat, MCP chat, memory
# summaries, eval judge calls) gets a gateway run row here, so every
# model call is a traced run with one ledger row. The budget
# reservation runs in ``route()`` itself, exactly once per call, for
# both kinds (see ``_enforce_reservation``): the run loop used to
# reserve too, which double-checked every agent turn.


def _gateway_input_text(request: ChatCompletionRequest) -> str:
    """First user message, for the gateway run row input field."""
    for m in request.messages or []:
        if m.role == "user" and (m.content or ""):
            return str(m.content)[:500]
    return ""


async def _record_gateway_telemetry(
    db: AnyDB, run: dict, status: str, error_message: str | None
) -> None:
    """One telemetry event per standalone gateway call, best effort.

    Same shape as the agent runtime event (``_record_run_telemetry``):
    run id in the attributes, the run's own tokens and cost, the run
    id as execution id, so the Telemetry page finds the call by its
    run and the cost totals agree with the ledger and the trace.
    """
    try:
        from app.core.enums import EventSeverity
        from app.schemas.telemetry import TelemetryEventCreate
        from app.services import telemetry_service

        name = "agent_run_completed" if status == "completed" else "agent_run_failed"
        await telemetry_service.create_event(
            db,
            run.get("workspace_id") or None,
            TelemetryEventCreate(
                event_name=name,
                event_type="execution",
                severity=EventSeverity.INFO if status == "completed" else EventSeverity.ERROR,
                attributes={
                    "agent_id": None,
                    "agent_name": "gateway chat",
                    "run_id": str(run["id"]),
                    "session_id": run.get("session_id"),
                    "provider": run.get("_provider"),
                    "model": run.get("_model"),
                    "prompt_tokens": run.get("prompt_tokens") or 0,
                    "completion_tokens": run.get("completion_tokens") or 0,
                    "step_count": run.get("step_count") or 0,
                },
                duration_ms=run.get("duration_ms"),
                error_message=(error_message or "")[:500] if error_message else None,
                cost_usd=run.get("cost_usd") or 0.0,
            ),
            execution_id=str(run["id"]),
        )
    except Exception:
        # Telemetry must not fail a call.
        pass


async def _block_gateway_run(db: AnyDB, run: dict, error_message: str) -> None:
    """Record a blocked call on its run row: guardrail step, failed
    run, failed telemetry event. No model spend happened."""
    from app.services import run_store

    await run_store.add_step(db, run, {
        "kind": "guardrail",
        "name": "budget reservation",
        "status": "blocked",
        "input": "next model call",
        "error_message": error_message,
    })
    run_store.finish_run(db, run, "failed", error_message=error_message)
    await _record_gateway_telemetry(db, run, "failed", error_message)


async def _enforce_reservation(
    db: AnyDB,
    run: dict,
    workspace_id: str | None,
    budget: dict | None,
    model: str,
    messages,
    max_tokens: int | None,
    agent_id: str | None = None,
    user_id: str | None = None,
    standalone: bool = False,
    tools: list[dict] | None = None,
    hosted_platform: bool | None = None,
) -> str | None:
    """The one budget enforcement point, inside the gateway.

    Runs exactly once per model call, before any provider is called.
    The run's spend so far is read from the ledger, never from the
    run row's cached totals. A standalone call that fails the check
    is recorded as blocked on its gateway run and refused with 402,
    same as before. An owned run (agent loop, supervisor) raises the
    plain ``BudgetExceededError`` instead: the loop records the
    blocked guardrail step and fails the run, it never sees a 402.
    """
    from app.services import guardrails, run_store

    run_cost = 0.0
    if not standalone:
        # Parent total: the run's own ledger spend plus every child
        # run's, or an orchestrator with N members spends N times its
        # per-run cap while each child stays under. Same rule as the
        # runtime's pre-call budget check.
        run_cost = run_store.ledger_usage(db, str(run["id"]))["cost_usd"]
        for child_id in run.get("child_run_ids") or []:
            run_cost += run_store.ledger_usage(db, str(child_id))["cost_usd"]
    try:
        return guardrails.reserve_budget(
            db, workspace_id, budget or {}, run_cost,
            model, messages, max_tokens,
            agent_id=agent_id, user_id=user_id, tools=tools,
            run_id=str(run["id"]),
            parent_run_id=run.get("parent_run_id"),
            hosted_platform=hosted_platform,
        )
    except guardrails.BudgetExceededError as exc:
        if standalone:
            await _block_gateway_run(db, run, str(exc))
            raise MCPError(str(exc), status_code=402)
        raise


async def _begin_gateway_run(
    db: AnyDB,
    request: ChatCompletionRequest,
    workspace_id: str | None,
    user_id: str | None = None,
    agent_id: str | None = None,
    execution_id: str | None = None,
    budget: dict | None = None,
) -> dict:
    """Create the gateway run row for a standalone call.

    The budget reservation is not done here: ``route()`` (and the
    streaming entry point) call ``_enforce_reservation`` once the run
    row exists, so a call is never reserved twice.
    """
    from app.services import run_store

    run = await run_store.create_gateway_run(
        db, workspace_id, _gateway_input_text(request),
        user_id=user_id, execution_id=execution_id,
    )
    return run


async def _finish_gateway_run(
    db: AnyDB,
    run: dict,
    *,
    provider: str,
    model: str,
    output: str,
    prompt_tokens: int,
    completion_tokens: int,
    cost_usd: float,
    duration_ms: int,
    status: str = "completed",
    error_message: str | None = None,
) -> None:
    """Close a gateway run: model step, finished run, telemetry event.

    A completed call adds one model step carrying the same tokens and
    cost as its ledger row, so the trace, the run totals and the
    ledger agree. A failed call adds no model step (no model call
    succeeded) and finishes failed with the error.
    """
    from app.services import run_store

    run["_provider"] = provider
    run["_model"] = model
    if status == "completed":
        await run_store.add_step(db, run, {
            "kind": "model",
            "name": "model call",
            "status": "completed",
            "model": model,
            "provider": provider,
            "input": "gateway chat",
            "output": output,
            "duration_ms": duration_ms,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cost_usd": cost_usd,
            "ab_variant_id": run.get("ab_variant_id"),
        })
        run_store.finish_run(db, run, "completed", output=output)
    else:
        run_store.finish_run(db, run, "failed", error_message=error_message)
    await _record_gateway_telemetry(db, run, status, error_message)


def _detect_primary_provider(model_name: str) -> LLMProvider:
    """Detect the primary provider from a model-name prefix."""
    if model_name.startswith("claude"):
        return LLMProvider.ANTHROPIC
    if model_name.startswith("gemini"):
        return LLMProvider.GOOGLE
    if model_name.startswith("ollama"):
        return LLMProvider.OLLAMA
    if model_name.startswith("deepseek"):
        return LLMProvider.DEEPSEEK
    if model_name.startswith("grok"):
        return LLMProvider.XAI
    if model_name.startswith("gpt"):
        return LLMProvider.OPENAI
    if model_name.startswith("llama"):
        return LLMProvider.GROQ
    if model_name.startswith("mistral"):
        return LLMProvider.MISTRAL
    if model_name.startswith("command"):
        return LLMProvider.COHERE
    if model_name.startswith("sonar"):
        return LLMProvider.PERPLEXITY
    if model_name.startswith("qwen"):
        return LLMProvider.ALIBABA
    if model_name.startswith("glm"):
        return LLMProvider.ZHIPU_ZAI
    if model_name.startswith("solar"):
        return LLMProvider.UPSTAGE
    if model_name.startswith("step"):
        return LLMProvider.STEPFUN
    if model_name.startswith("hunyuan"):
        return LLMProvider.TENCENT
    return LLMProvider.OPENAI


async def _get_provider_config_for_workspace(
    db: AnyDB, provider: LLMProvider, workspace_id: str | None
) -> dict | None:
    """Provider config for one call: a workspace override wins over the
    instance default for that workspace only, everything else falls
    through to the instance config unchanged."""
    config, _source = await _get_provider_config_with_source(
        db, provider, workspace_id
    )
    return config


async def _get_provider_config_with_source(
    db: AnyDB, provider: LLMProvider, workspace_id: str | None
) -> tuple[dict | None, str | None]:
    """Provider config plus whose key it carries.

    A workspace override is the user's own key ("byok"); the instance
    config is the operator's platform key ("platform"). Hosted
    free-credit caps bind platform spend only, so the gateway needs
    the source, never the key value, at reservation and ledger time.
    """
    if workspace_id:
        override = await get_workspace_provider_config(db, str(workspace_id), provider)
        if override is not None and override.get("is_active", True):
            return override, "byok"
    config = await get_provider_config(db, provider)
    return config, ("platform" if config is not None else None)


async def _hosted_platform_for_chain(
    db: AnyDB,
    providers: list[LLMProvider],
    primary_provider: LLMProvider,
    workspace_id: str | None,
    api_key_override: str | None = None,
) -> bool:
    """True when a platform key could serve this call.

    The fallback chain is checked whole: a BYOK primary that fails
    over to a platform provider still spends platform money, so the
    reservation must count it. Only a chain where every usable key
    is the user's own bypasses hosted caps.
    """
    for provider in providers:
        if api_key_override and provider == primary_provider:
            continue
        config, source = await _get_provider_config_with_source(
            db, provider, workspace_id
        )
        if source == "platform" and get_api_key_for_provider(config):
            return True
    return False


def _default_provider(db: AnyDB) -> LLMProvider | None:
    """The instance default provider, from the deployment settings.

    The one read of ``default_provider`` in the provider chain (G15):
    ``deployment.resolve_default_provider`` resolves env > file >
    saved admin setting > mode default, and a stored value that names
    no known provider reads as no default, so a bad value never breaks
    routing. Every other reader of the setting only writes or displays
    it (Admin UI, setup status); this is the only place it steers a
    model call.
    """
    from app.core import deployment

    try:
        slug = deployment.resolve_default_provider(db)
    except Exception:
        return None
    if not slug:
        return None
    try:
        return LLMProvider(slug)
    except ValueError:
        return None


async def _resolve_provider_chain(
    db: AnyDB,
    model_name: str,
    preferred_provider: LLMProvider | None = None,
    workspace_id: str | None = None,
) -> tuple[list[LLMProvider], LLMProvider]:
    """Ordered providers to try (preferred → detected primary → priority chain)
    plus the detected primary provider.

    A configured provider whose default model is exactly the requested
    model wins over prefix detection: prefix rules alone misroute
    ``deepseek/deepseek-v4-flash`` to the unconfigured ``deepseek``
    provider (the model is really served by ``agentrouter``),
    ``gpt-4o`` to unconfigured ``openai`` (served here by ``llmapi``),
    and ``openai/gpt-oss-120b`` nowhere useful (it is Groq's replacement
    for the retired ``llama-3.3-70b-versatile`` and matches no prefix).
    """
    primary_provider = _detect_primary_provider(model_name)
    all_configs = await list_provider_configs(db)
    configured_slugs = [c.get("provider") for c in all_configs if c.get("is_active")]

    # A workspace override counts as a configured provider for that
    # workspace: without it, a workspace whose only key is an override
    # would never appear in the fallback chain and its calls would fall
    # through to the instance key (or fail as unconfigured). The
    # override slugs are kept too: an override for the provider the
    # model points at beats the instance default provider below.
    workspace_override_slugs: set[str] = set()
    if workspace_id:
        from app.services.provider_service import list_workspace_provider_configs

        for cfg in await list_workspace_provider_configs(db, str(workspace_id)):
            slug = cfg.get("provider")
            if not slug:
                continue
            workspace_override_slugs.add(slug)
            if slug in configured_slugs:
                continue
            configured_slugs.append(slug)
            all_configs.append({**cfg, "is_active": True})

    for cfg in all_configs:
        slug = cfg.get("provider")
        if not cfg.get("is_active") or not slug:
            continue
        default_model = cfg.get("default_model") or get_provider_metadata(slug).get("default_model")
        if default_model and default_model == model_name:
            try:
                primary_provider = LLMProvider(slug)
            except ValueError:
                continue
            break

    fallback_chain = get_fallback_chain(configured_slugs, model_name=model_name)
    fallback_providers = [
        LLMProvider(slug) for slug in fallback_chain if slug in configured_slugs
    ]
    if primary_provider.value in configured_slugs:
        if primary_provider in fallback_providers:
            fallback_providers.remove(primary_provider)
        fallback_providers.insert(0, primary_provider)
    if preferred_provider is not None and preferred_provider.value in configured_slugs:
        if preferred_provider in fallback_providers:
            fallback_providers.remove(preferred_provider)
        fallback_providers.insert(0, preferred_provider)

    if preferred_provider is None:
        # The instance default provider (G15): the fallback when no
        # agent named a provider. It applies only when the call uses
        # the instance default model: the default provider is the
        # provider for the default model, and a caller that names a
        # specific model names its provider through the prefix /
        # default-model match above. Without this guard the mode
        # default (openai) would hijack a llama model that names groq,
        # posting it to api.openai.com to 404 there. When it applies
        # it goes first, so the call runs on the default provider's
        # default model (the gateway treats a non-primary provider as
        # a fallback and swaps in its default model). Two guards: it
        # only applies when it is actually configured, and a workspace
        # override for the provider the model points at beats it, so
        # the default goes right after that provider instead of in
        # front of it. The order is agent provider > workspace
        # override > default provider > mode default (the mode default
        # is the last layer of the setting itself, resolved above).
        from app.core import deployment

        if model_name == deployment.resolve_default_model(db):
            default_provider = _default_provider(db)
            if (
                default_provider is not None
                and default_provider.value not in configured_slugs
                and primary_provider.value not in configured_slugs
                and configured_slugs
            ):
                # Named default is not configured (live had openai
                # named with no OpenAI key): route the default model
                # to the first configured provider instead of failing
                # against an unconfigured one.
                try:
                    default_provider = LLMProvider(configured_slugs[0])
                except ValueError:
                    default_provider = None
            if (
                default_provider is not None
                and default_provider != primary_provider
                and default_provider.value in configured_slugs
            ):
                if default_provider in fallback_providers:
                    fallback_providers.remove(default_provider)
                if primary_provider.value in workspace_override_slugs and fallback_providers:
                    fallback_providers.insert(1, default_provider)
                else:
                    fallback_providers.insert(0, default_provider)

    return (fallback_providers or [primary_provider]), primary_provider




async def route(
    db: AnyDB,
    request: ChatCompletionRequest,
    workspace_id: str | None = None,
    agent_id: str | None = None,
    execution_id: str | None = None,
    eval_run_id: str | None = None,
    user_id: str | None = None,
    use_fallback: bool = True,
    preferred_provider: LLMProvider | None = None,
    api_key_override: str | None = None,
    tools: list[dict] | None = None,
    run: dict | None = None,
    budget: dict | None = None,
    simulate_on_failure: bool = False,
    ab_variant_id: str | None = None,
    on_delta=None,
) -> dict:
    """One internal gateway: every model call runs here.

    ``on_delta`` is an async callback taking each text chunk as the
    provider produces it. When set, OpenAI-compatible providers are
    called with ``stream: true`` and chunks are forwarded live (the
    agent run loop turns them into ``model_delta`` events, #462);
    the return value is the same raw dict either way. Native
    Anthropic/Google calls stay single-shot and forward their text
    as one chunk at the end, same as ``stream_chat_completion``.
    Once any chunk has been forwarded a failure never falls back or
    retries: a second provider would duplicate text already shown.

    ``run`` is the owning run row when the caller has one (agent run,
    team supervisor run): the gateway then only records the ledger
    row, and the caller owns the trace step and telemetry. Without
    ``run`` the call is standalone, so the gateway creates a gateway
    run row here and closes it with a model step and a telemetry
    event. The budget reservation is the gateway's job for every
    call, owned or not: it runs once here, before any provider is
    called, reading the run's spend so far from the ledger.

    ``preferred_provider`` pins the first provider to try (used by
    agent and workflow execution so an agent's declared provider is
    honored); the normal model-prefix detection plus fallback chain
    still applies afterwards.

    A/B routing: when the caller already resolved a variant (the
    agent runtime resolves it once at run start and passes
    ``ab_variant_id``), that variant is trusted and recorded, never
    re-picked, so a run cannot flip variants between turns. Otherwise,
    when the request names a ``prompt_id`` or ``ab_test_id`` and a
    running test matches, one variant is picked through the one shared
    function ``ab_testing.resolve_variant`` (the same one the runtime
    calls), its content replaces the system prompt, and the result is
    recorded against that variant.
    ``api_key_override`` (guest session-only BYOK) replaces the
    stored key for the primary provider on this request only; it is
    never stored.

    Returns a raw-style dict: provider, model, message, usage,
    cost_usd, tool_warnings, plus llm_call_id, run_id,
    ab_variant_id, and simulated (True when every provider failed
    and ``simulate_on_failure`` asked for the simulated reply
    instead of an error). Raises ``MCPError`` when every provider
    fails and ``simulate_on_failure`` is False.
    """
    # ─── Run row + the one reservation ─────────────────────────
    # Every call is reserved exactly once, here, before any provider
    # is called: standalone calls get a gateway run row first, owned
    # calls already have one. The run loop no longer reserves.
    standalone = run is None
    if standalone:
        run = await _begin_gateway_run(
            db, request, workspace_id,
            user_id=user_id, agent_id=agent_id,
            execution_id=execution_id, budget=budget,
        )
    if not request.max_tokens:
        # Reservation assumes a cap; the provider call must send the
        # same cap or actual spend can blow past the reservation.
        request.max_tokens = 1024
    # Provider chain first (read-only): the reservation needs to know
    # whether a platform key could serve this call, because hosted
    # free-credit caps bind platform spend and BYOK bypasses them.
    providers_to_try, primary_provider = await _resolve_provider_chain(
        db, request.model, preferred_provider,
        workspace_id=str(workspace_id) if workspace_id else None,
    )
    if not use_fallback:
        providers_to_try = [primary_provider]
    hosted_platform = await _hosted_platform_for_chain(
        db, providers_to_try, primary_provider, workspace_id,
        api_key_override=api_key_override,
    )
    reservation_id = await _enforce_reservation(
        db, run, workspace_id, budget,
        request.model, request.messages, request.max_tokens,
        agent_id=agent_id, user_id=user_id, standalone=standalone,
        tools=tools, hosted_platform=hosted_platform,
    )
    # The ledger joins the call to the run: the caller's execution id
    # when one was given, else the gateway run id (same rule the
    # runtime uses when it sets execution_id to its run id).
    ledger_execution_id = execution_id or str(run["id"])
    trace_id = str(run["id"])

    model_name = request.model
    messages = list(request.messages)

    # ─── A/B test routing ────────────────────────────────────────
    # One shared resolution for both paths: the runtime resolves at
    # run start and passes the variant id in, the gateway resolves
    # here only for calls that arrive without one (raw chat, MCP
    # chat). Both call ab_testing.resolve_variant, so they agree.
    ab_test = None
    ab_variant = None
    if ab_variant_id:
        from app.services import ab_testing as ab_service

        # Trust the caller's pick: the runtime already swapped the
        # system text, so no content replacement here. An id that no
        # longer resolves (variant deleted mid-run) records nothing
        # instead of picking a different variant behind the caller's
        # back.
        ab_variant = ab_service.get_variant(db, str(ab_variant_id))
        if ab_variant is not None:
            ab_test = ab_service.get_ab_test(db, str(ab_variant.get("test_id") or ""))
    elif workspace_id and (request.prompt_id or request.ab_test_id):
        from app.services import ab_testing as ab_service

        ab_variant = ab_service.resolve_variant(
            db, request.prompt_id, request.ab_test_id,
            run_id=str(run["id"]), workspace_id=str(workspace_id),
        )
        if ab_variant is not None:
            ab_test = ab_service.get_ab_test(db, str(ab_variant.get("test_id") or ""))
            content = ab_variant.get("content")
            if content:
                replaced = False
                routed: list[ChatMessage] = []
                for m in messages:
                    if m.role == "system" and not replaced:
                        routed.append(ChatMessage(role="system", content=content))
                        replaced = True
                    else:
                        routed.append(m)
                if not replaced:
                    routed.insert(0, ChatMessage(role="system", content=content))
                messages = routed
    if standalone and ab_variant is not None:
        # A standalone gateway call records the variant it served on
        # its run row, same as an agent run does; finish_run persists
        # the row, so no separate write is needed.
        run["ab_variant_id"] = str(ab_variant["id"])
        run["ab_test_id"] = str(ab_variant.get("test_id") or "")

    system_prompt = _build_system_message(messages)
    temperature = request.temperature if request.temperature is not None else 0.7

    # The provider chain was resolved before the reservation above
    # (one provider-resolution path for every chat entry point, with
    # the full prefix map plus default-model matching).

    last_error = None
    # The first transient 429 seen on this call. If every provider
    # fails, the honest error is the rate limit (wait and retry), not
    # the fallback's failure, which only masks it.
    rate_limit_error: str | None = None
    rate_limit_retry_after: float | None = None
    messages_dict: list[dict] = _clean_messages([m.model_dump() for m in messages])

    # Index loop, not `for ... in`: a transient 429 retries the SAME
    # provider in place, so the loop only advances once a provider is
    # done (success, a non-retryable error, or retries exhausted).
    provider_idx = 0
    rate_limit_retries = 0
    # Set once on_delta has forwarded a chunk to the caller: from
    # then on a failure must not retry or fall back (#462).
    delta_streamed = False
    while provider_idx < len(providers_to_try):
        provider = providers_to_try[provider_idx]
        provider_config, key_source = await _get_provider_config_with_source(
            db, provider, workspace_id
        )
        api_key = get_api_key_for_provider(provider_config)
        if api_key_override and provider == primary_provider:
            api_key = api_key_override
            key_source = "byok"
        is_fallback = provider != primary_provider
        if not api_key:
            # No key for this provider: move on. (In a `for` loop the
            # `continue` advanced automatically; in this index loop the
            # index must advance explicitly, or this spins forever.)
            provider_idx += 1
            continue  # Skip if no key configured for this provider

        start_time = time.monotonic()
        tool_warnings: list[str] = []
        try:
            actual_model = model_name
            if is_fallback:
                default_model = (provider_config or {}).get("default_model") or _get_model_for_provider(provider)
                actual_model = default_model or model_name

            async def _openai_result(base_url: str) -> dict:
                # One OpenAI-compatible call, streamed when the caller
                # asked for live deltas. The streamed shape is rebuilt
                # into the same dict _call_openai_compatible returns,
                # tool calls included, so everything below (usage,
                # pricing, ledger) is shared.
                nonlocal delta_streamed
                if on_delta is None:
                    return await _call_openai_compatible(
                        api_key=api_key,
                        messages=messages_dict,
                        model=actual_model,
                        temperature=temperature,
                        max_tokens=request.max_tokens,
                        base_url=base_url,
                        tools=tools,
                        provider=provider.value,
                    )
                parts: list[str] = []
                streamed_tool_calls: list[dict] = []
                streamed_usage: dict = {}
                streamed_finish = "stop"
                async for evt in _stream_openai_compatible(
                    api_key=api_key,
                    messages=messages_dict,
                    model=actual_model,
                    temperature=temperature,
                    max_tokens=request.max_tokens,
                    base_url=base_url,
                    tools=tools,
                    provider=provider.value,
                ):
                    if evt["type"] == "delta" and evt.get("content"):
                        parts.append(evt["content"])
                        delta_streamed = True
                        await on_delta(evt["content"])
                    elif evt["type"] == "usage":
                        streamed_usage = evt
                    elif evt["type"] == "tool_calls":
                        streamed_tool_calls = evt.get("tool_calls") or []
                    elif evt["type"] == "finish":
                        streamed_finish = evt.get("finish_reason") or streamed_finish
                return {
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": "".join(parts),
                            "tool_calls": streamed_tool_calls,
                        },
                        "finish_reason": streamed_finish,
                    }],
                    "usage": {
                        "prompt_tokens": streamed_usage.get("prompt_tokens", 0),
                        "completion_tokens": streamed_usage.get("completion_tokens", 0),
                        "total_tokens": streamed_usage.get("total_tokens", 0),
                    },
                }

            if not _is_native_provider(provider):
                # All OpenAI-compatible providers (172+ from models.dev)
                base_url = _base_url_for_provider(provider, provider_config)
                result = await _openai_result(base_url)
                response_content = result["choices"][0]["message"]["content"]
                prompt_tokens = result["usage"].get("prompt_tokens", 10)
                completion_tokens = result["usage"].get("completion_tokens", 10)
                finish_reason = result["choices"][0].get("finish_reason", "stop")
                message = result["choices"][0]["message"]

            elif provider == LLMProvider.ANTHROPIC:
                anthropic_tools, tool_warnings = openai_tools_to_anthropic(tools)
                result = await _call_anthropic(
                    api_key, messages_dict, actual_model, temperature, request.max_tokens,
                    tools=anthropic_tools or None,
                    base_url=(provider_config or {}).get("base_url"),
                )
                response_content = result["choices"][0]["message"]["content"]
                prompt_tokens = result["usage"]["prompt_tokens"]
                completion_tokens = result["usage"]["completion_tokens"]
                finish_reason = result["choices"][0].get("finish_reason", "stop")
                message = result["choices"][0]["message"]
                if on_delta is not None and response_content:
                    delta_streamed = True
                    await on_delta(response_content)

            elif provider == LLMProvider.GOOGLE:
                gemini_tools, tool_warnings = openai_tools_to_gemini(tools)
                result = await _call_google(
                    api_key, messages_dict, actual_model, temperature, request.max_tokens,
                    tools=gemini_tools or None,
                    base_url=(provider_config or {}).get("base_url"),
                )
                response_content = result["choices"][0]["message"]["content"]
                prompt_tokens = result["usage"]["prompt_tokens"]
                completion_tokens = result["usage"]["completion_tokens"]
                finish_reason = result["choices"][0].get("finish_reason", "stop")
                message = result["choices"][0]["message"]
                if on_delta is not None and response_content:
                    delta_streamed = True
                    await on_delta(response_content)

            else:
                # Every other provider is OpenAI-compatible. Fall back to the
                # provider's metadata base URL when one wasn't stored (matches
                # test_connection), so all 30+ providers can actually chat.
                base_url = (provider_config.get("base_url") if provider_config else None) or ""
                if not base_url:
                    base_url = get_provider_metadata(provider).get("base_url") or ""
                if not base_url:
                    raise MCPError(
                        f"Provider '{provider.value}' has no base URL configured. "
                        "Set a base URL in the Providers page, or choose a different provider.",
                        status_code=400,
                    )
                result = await _openai_result(base_url)
                response_content = result["choices"][0]["message"]["content"]
                prompt_tokens = result["usage"].get("prompt_tokens", 10)
                completion_tokens = result["usage"].get("completion_tokens", 10)
                finish_reason = result["choices"][0].get("finish_reason", "stop")
                message = result["choices"][0]["message"]

            duration_ms = int((time.monotonic() - start_time) * 1000)
            # Explicit-zero usage (#446): some providers answer with
            # usage {0, 0} instead of omitting it, and the .get(..., 10)
            # defaults above only cover a missing key. A real call with
            # messages and a reply cannot cost zero tokens; trusting
            # the zeros verbatim zeroed the ledger, the budget check
            # and the demo cap. Estimate the zero side chars/4, the
            # same fallback the streaming path already uses, and flag
            # the row as estimated.
            usage_estimated = False
            if not prompt_tokens:
                prompt_tokens = max(len(str(messages_dict)) // 4, 10)
                usage_estimated = True
            if not completion_tokens and (response_content or message.get("tool_calls")):
                completion_tokens = max(
                    len(str(response_content or message.get("tool_calls"))) // 4, 10
                )
                usage_estimated = True
            total_tokens = prompt_tokens + completion_tokens
            # Provider-reported cost beats the price table; the table
            # beats an invented fallback (see model_pricing.py).
            priced = price_call(
                actual_model, prompt_tokens, completion_tokens,
                # An estimated-usage call's provider cost block is the
                # same untrusted zeros (#446): price the estimated
                # tokens from the table instead of trusting cost 0.
                usage=None if usage_estimated else (
                    result.get("usage") if isinstance(result, dict) else None
                ),
                db=db,
            )
            cost_usd = priced["cost_usd"]

            llm_call = _record_call(
                db, workspace_id, agent_id, ledger_execution_id,
                provider, actual_model, system_prompt,
                messages_dict,
                temperature, request.max_tokens,
                response_content, finish_reason,
                prompt_tokens, completion_tokens, cost_usd,
                duration_ms, False, None, request.stream,
                cost_known=priced["pricing_known"],
                cost_source=priced["cost_source"],
                eval_run_id=eval_run_id,
                trace_id=trace_id,
                user_id=user_id,
                ab_variant_id=ab_variant["id"] if ab_variant is not None else None,
                tool_names=[
                    str((tc.get("function") or {}).get("name") or "")
                    for tc in (message.get("tool_calls") or [])
                    if isinstance(tc, dict)
                ],
                cost_breakdown=priced.get("breakdown"),
                usage_estimated=usage_estimated,
                key_source=key_source,
            )
            # Ledger row landed: real spend counts now, the held
            # estimate must stop counting.
            from app.services import guardrails as _guardrails

            _guardrails.settle_reservation(db, reservation_id, cost_usd)

            # A/B routing: record which variant served this request, so
            # the results ledger is fed by real traffic, not by hand.
            if ab_variant is not None and ab_test is not None:
                from app.services import ab_testing as ab_service

                last_user = next(
                    (m.content for m in reversed(messages) if m.role == "user"), ""
                )
                ab_service.record_ab_result(
                    db, ab_test["id"],
                    variant_id=ab_variant["id"],
                    input_text=last_user or "",
                    output_text=response_content,
                    latency_ms=duration_ms,
                    tokens_used=total_tokens,
                )

            if standalone:
                await _finish_gateway_run(
                    db, run,
                    provider=provider.value, model=actual_model,
                    output=response_content,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cost_usd=cost_usd, duration_ms=duration_ms,
                )

            return {
                "provider": provider.value,
                "model": actual_model,
                "message": message,
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": total_tokens,
                    "estimated": usage_estimated,
                },
                "cost_usd": cost_usd,
                "tool_warnings": tool_warnings,
                "finish_reason": finish_reason,
                "llm_call_id": str(llm_call["id"]),
                "run_id": str(run["id"]),
                "ab_variant_id": str(ab_variant["id"]) if ab_variant is not None else None,
                "simulated": False,
            }

        except Exception as e:
            if isinstance(e, httpx.HTTPError):
                error_str = _connect_error_message(provider, e)
            else:
                error_str = str(e)
                # Mask any API keys that might appear in error messages
                for sensitive in [api_key, api_key[:8] if api_key else ""]:
                    if sensitive and len(sensitive) > 4:
                        error_str = error_str.replace(sensitive, _mask_key(sensitive))
            last_error = error_str

            duration_ms = int((time.monotonic() - start_time) * 1000)
            _record_call(
                db, workspace_id, agent_id, ledger_execution_id,
                provider, model_name, system_prompt,
                messages_dict,
                temperature, request.max_tokens,
                "", "error", 0, 0, 0.0, duration_ms,
                True, f"Fallback from {provider.value}: {error_str}", request.stream,
                trace_id=trace_id,
                user_id=user_id,
                ab_variant_id=ab_variant["id"] if ab_variant is not None else None,
                key_source=key_source,
            )

            # A transient 429 retries THIS provider first (exponential
            # backoff, honoring Retry-After): the next provider is only
            # tried once the retries are exhausted. A 402/quota error
            # is not retried — it will not clear on retry.
            if delta_streamed:
                # Text already reached the caller: retrying or falling
                # back would stream a second reply over the partial
                # one. Fail with what happened instead.
                break
            if _is_transient_rate_limit_error(e, error_str):
                if rate_limit_error is None:
                    rate_limit_error = error_str
                    rate_limit_retry_after = getattr(e, "retry_after", None)
                if rate_limit_retries < _429_MAX_RETRIES:
                    rate_limit_retries += 1
                    await asyncio.sleep(
                        _rate_limit_backoff(
                            rate_limit_retries,
                            getattr(e, "retry_after", None),
                        )
                    )
                    continue  # same provider_idx: retry this provider
            rate_limit_retries = 0
            if is_fallback or ((is_rate_limit_error(error_str) or is_dead_key_error(error_str) or is_provider_outage_error(error_str)) and len(providers_to_try) > 1):
                provider_idx += 1
                continue
            break

    # All providers failed. If a provider hit a transient rate limit,
    # that is the honest error: the fallback's failure only masks it
    # (a 502 from a dead fallback says nothing about the 429 that
    # actually stopped the call). The status is 429 with the
    # provider's Retry-After when one was sent.
    final_error = last_error or "No configured providers"
    if len(providers_to_try) > 1 and last_error:
        # Honest named state (#498): say the fallback chain ran and
        # which providers it tried, not just the last 502.
        tried = ", ".join(_provider_label(p.value) for p in providers_to_try)
        final_error = f"{last_error} (tried {tried})"
    final_status = 503
    final_retry_after: float | None = None
    if rate_limit_error is not None:
        final_error = rate_limit_error
        final_status = 429
        final_retry_after = rate_limit_retry_after
    if not simulate_on_failure:
        from app.services import guardrails as _guardrails

        # No provider spend happened: release, do not settle.
        _guardrails.release_reservation(db, reservation_id)
        if standalone:
            await _finish_gateway_run(
                db, run,
                provider=primary_provider.value, model=model_name,
                output="", prompt_tokens=0, completion_tokens=0,
                cost_usd=0.0, duration_ms=0,
                status="failed",
                error_message=final_error,
            )
        raise MCPError(final_error, status_code=final_status, retry_after=final_retry_after)

    last_user_msg = ""
    for msg in reversed(messages):
        if msg.role == "user":
            last_user_msg = msg.content[:100]
            break

    response_content = (
        f"⚠️ All providers unavailable. "
        f"Last error: {final_error}. "
        f"Your message: '{last_user_msg}...'"
    )
    prompt_tokens = max(len(str([m.model_dump() for m in messages])) // 4, 10)
    completion_tokens = max(len(response_content) // 4, 10)
    total_tokens = prompt_tokens + completion_tokens
    # No provider call happened, so no spend happened either. The old
    # code priced this simulated error reply as a real call.
    cost_usd = 0.0

    llm_call = _record_call(
        db, workspace_id, agent_id, ledger_execution_id,
        primary_provider, model_name, system_prompt,
        [m.model_dump() for m in messages],
        temperature, request.max_tokens,
        response_content, "stop", prompt_tokens, completion_tokens, cost_usd,
        0, True, f"All providers failed. Last: {final_error}", request.stream,
        cost_known=True, cost_source="no_call",
        trace_id=trace_id,
        user_id=user_id,
        ab_variant_id=ab_variant["id"] if ab_variant is not None else None,
    )
    from app.services import guardrails as _guardrails

    _guardrails.release_reservation(db, reservation_id)

    if standalone:
        await _finish_gateway_run(
            db, run,
            provider=primary_provider.value, model=model_name,
            output="", prompt_tokens=0, completion_tokens=0,
            cost_usd=0.0, duration_ms=0,
            status="failed",
            error_message=f"All providers failed. Last: {final_error}",
        )

    return {
        "provider": primary_provider.value,
        "model": model_name,
        "message": {"role": "assistant", "content": response_content, "tool_calls": []},
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
        },
        "cost_usd": cost_usd,
        "tool_warnings": [],
        "finish_reason": "stop",
        "llm_call_id": str(llm_call["id"]),
        "run_id": str(run["id"]),
        "ab_variant_id": str(ab_variant["id"]) if ab_variant is not None else None,
        "simulated": True,
    }


async def route_chat_completion(
    db: AnyDB,
    request: ChatCompletionRequest,
    workspace_id: str | None = None,
    agent_id: str | None = None,
    execution_id: str | None = None,
    eval_run_id: str | None = None,
    user_id: str | None = None,
    use_fallback: bool = True,
    preferred_provider: LLMProvider | None = None,
    api_key_override: str | None = None,
    run: dict | None = None,
    budget: dict | None = None,
    ab_variant_id: str | None = None,
    on_delta=None,
) -> ChatCompletionResponse:
    """Route a chat completion request to the appropriate LLM provider.

    Thin wrapper over :func:`route`: same provider chain, same ledger
    row, same run record. When every provider fails it answers with
    the simulated all-providers-unavailable reply instead of raising,
    as before. ``run`` is the owning run row when the caller has one
    (the agent runtime passes its run, so the gateway does not create
    a second run for a call the run loop already records).
    ``ab_variant_id`` is a variant the caller already resolved (the
    agent runtime resolves at run start): the gateway records it
    instead of picking a second one.
    """
    result = await route(
        db, request,
        workspace_id=workspace_id, agent_id=agent_id,
        execution_id=execution_id, eval_run_id=eval_run_id,
        user_id=user_id, use_fallback=use_fallback,
        preferred_provider=preferred_provider,
        api_key_override=api_key_override,
        run=run,
        budget=budget,
        ab_variant_id=ab_variant_id,
        simulate_on_failure=True,
        on_delta=on_delta,
    )
    return ChatCompletionResponse(
        id=f"chatcmpl-{result['llm_call_id']}",
        model=result["model"],
        provider=LLMProvider(result["provider"]),
        choices=[{
            "index": 0,
            "message": {"role": "assistant", "content": result["message"].get("content") or ""},
            "finish_reason": result["finish_reason"],
        }],
        usage=result["usage"],
        cost_usd=result["cost_usd"],
        created=datetime.now(timezone.utc),
        ab_variant_id=result["ab_variant_id"],
        # The gateway run that owns this call: bare-model eval cases
        # and judge calls keep it, so their results link to a trace
        # instead of dropping the id on the floor.
        run_id=result.get("run_id"),
    )


async def route_chat_completion_raw(
    db: AnyDB,
    request: ChatCompletionRequest,
    workspace_id: str | None = None,
    agent_id: str | None = None,
    execution_id: str | None = None,
    eval_run_id: str | None = None,
    user_id: str | None = None,
    preferred_provider: LLMProvider | None = None,
    tools: list[dict] | None = None,
    api_key_override: str | None = None,
    run: dict | None = None,
    budget: dict | None = None,
    ab_variant_id: str | None = None,
    on_delta=None,
) -> dict:
    """Like ``route_chat_completion`` but returns the raw first-choice message
    (content **and** ``tool_calls``) so callers can run a tool-calling loop.

    Thin wrapper over :func:`route`. Tools go to every provider now:
    OpenAI-compatible providers get the OpenAI schemas as-is, Anthropic
    gets them translated to its native tool format and Google to
    functionDeclarations. Tools that cannot be translated are skipped
    and reported in ``tool_warnings`` on the returned dict, so the run
    trace records why a tool never fired. The call is recorded in the
    ledger, and a ``MCPError`` is raised if every configured provider
    fails. ``run`` is the owning run row when the caller has one (the
    agent runtime and the team supervisor pass theirs, so the gateway
    does not create a second run for a call the run loop already
    records). ``ab_variant_id`` is a variant the caller already
    resolved (the agent runtime resolves at run start): the gateway
    records it instead of picking a second one.
    """
    result = await route(
        db, request,
        workspace_id=workspace_id, agent_id=agent_id,
        execution_id=execution_id, eval_run_id=eval_run_id,
        user_id=user_id,
        preferred_provider=preferred_provider,
        api_key_override=api_key_override,
        tools=tools,
        run=run,
        budget=budget,
        ab_variant_id=ab_variant_id,
        simulate_on_failure=False,
        on_delta=on_delta,
    )
    return {
        "provider": result["provider"],
        "model": result["model"],
        "message": result["message"],
        "usage": result["usage"],
        "cost_usd": result["cost_usd"],
        "tool_warnings": result["tool_warnings"],
        "ab_variant_id": result["ab_variant_id"],
    }



# ─── Streaming ──────────────────────────────────────


def _pick_stream_url(base_url: str) -> str:
    """Append ``/chat/completions`` to an OpenAI-compatible base URL unless the
    base URL already names a chat endpoint (e.g. API Free LLM's ``/chat``)."""
    url = base_url.rstrip("/")
    if not (url.endswith("chat/completions") or url.endswith("/chat")):
        url += "/chat/completions"
    return url


async def _stream_openai_compatible(
    api_key: str,
    messages: list[dict],
    model: str,
    temperature: float,
    max_tokens: int | None,
    base_url: str,
    provider: str = "",
    tools: list[dict] | None = None,
):
    """Stream an OpenAI-compatible chat completion.

    Yields ``{"type": "delta", "content": str}`` for each text chunk,
    ``{"type": "usage", ...}`` when the provider reports token usage,
    then ``{"type": "tool_calls", "tool_calls": [...]}`` when the model
    called tools (fragments reassembled by index) and
    ``{"type": "finish", "finish_reason": str}`` last. A provider
    that ignores ``stream: true`` and answers plain JSON still yields
    its whole reply as one delta instead of an empty stream (#462).
    """
    import json as _json

    body = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if max_tokens:
        body["max_tokens"] = max_tokens
    if tools:
        body["tools"] = tools

    from app.services.ssrf_guard import pin_if_custom
    import asyncio as _asyncio
    target = await _asyncio.to_thread(
        pin_if_custom,
        _pick_stream_url(base_url),
        get_provider_metadata(provider).get("base_url") if provider else None,
    )

    def _text(content) -> str:
        # Delta content is a string in the spec; some providers send
        # OpenAI content parts instead. Join the text parts only.
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict)
            )
        return ""

    tool_fragments: dict[int, dict] = {}
    finish_reason = "stop"
    async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
        async with client.stream(
            "POST",
            target.url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", **target.headers},
            json=body,
            extensions=target.extensions or None,
        ) as resp:
            if resp.status_code != 200:
                raw = (await resp.aread()).decode(errors="replace")
                raise MCPError(
                    _friendly_http_error(
                        resp.status_code, provider or _provider_from_url(base_url), model, raw
                    ),
                    resp.status_code,
                )

            if "application/json" in (resp.headers.get("content-type") or ""):
                # Provider ignored stream: true. One whole reply, one
                # delta: honest, and never an empty bubble.
                try:
                    obj = _json.loads((await resp.aread()).decode(errors="replace"))
                except ValueError:
                    obj = {}
                choices = obj.get("choices") or []
                if choices:
                    message = choices[0].get("message") or {}
                    content = _text(message.get("content"))
                    if content:
                        yield {"type": "delta", "content": content}
                    if message.get("tool_calls"):
                        yield {"type": "tool_calls", "tool_calls": message["tool_calls"]}
                    finish_reason = choices[0].get("finish_reason") or finish_reason
                usage = obj.get("usage") or {}
                if usage:
                    yield {
                        "type": "usage",
                        "prompt_tokens": usage.get("prompt_tokens", 0),
                        "completion_tokens": usage.get("completion_tokens", 0),
                        "total_tokens": usage.get("total_tokens", 0),
                    }
                yield {"type": "finish", "finish_reason": finish_reason}
                return

            async for line in resp.aiter_lines():
                line = line.strip()
                if line.startswith("data:"):
                    payload = line[5:].strip()
                elif line.startswith("{"):
                    # A few providers stream bare JSON lines, no SSE
                    # data: prefix. Same chunk shape either way.
                    payload = line
                else:
                    continue
                if not payload or payload == "[DONE]":
                    continue
                try:
                    obj = _json.loads(payload)
                except ValueError:
                    continue

                choices = obj.get("choices") or []
                if choices:
                    choice = choices[0]
                    delta = choice.get("delta") or {}
                    content = _text(delta.get("content"))
                    if content:
                        yield {"type": "delta", "content": content}
                    for pos, fragment in enumerate(delta.get("tool_calls") or []):
                        if not isinstance(fragment, dict):
                            continue
                        index = fragment.get("index")
                        if not isinstance(index, int):
                            index = pos
                        slot = tool_fragments.setdefault(index, {
                            "id": "",
                            "type": "function",
                            "function": {"name": "", "arguments": ""},
                        })
                        if fragment.get("id"):
                            slot["id"] = fragment["id"]
                        if fragment.get("type"):
                            slot["type"] = fragment["type"]
                        fn = fragment.get("function") or {}
                        if fn.get("name"):
                            slot["function"]["name"] += fn["name"]
                        if fn.get("arguments"):
                            slot["function"]["arguments"] += fn["arguments"]
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]

                usage = obj.get("usage")
                if usage and usage.get("total_tokens"):
                    yield {
                        "type": "usage",
                        "prompt_tokens": usage.get("prompt_tokens", 0),
                        "completion_tokens": usage.get("completion_tokens", 0),
                        "total_tokens": usage.get("total_tokens", 0),
                    }

    if tool_fragments:
        yield {
            "type": "tool_calls",
            "tool_calls": [tool_fragments[i] for i in sorted(tool_fragments)],
        }
    yield {"type": "finish", "finish_reason": finish_reason}

async def stream_chat_completion(
    db: AnyDB,
    request: ChatCompletionRequest,
    workspace_id: str | None = None,
    agent_id: str | None = None,
    execution_id: str | None = None,
    eval_run_id: str | None = None,
    user_id: str | None = None,
    preferred_provider: LLMProvider | None = None,
):
    """Stream a chat completion to an LLM provider.

    Yields SSE payload dicts: ``{"type": "delta", "content": ...}`` for text,
    ``{"type": "usage", ...}`` for token counts (when reported), and finally
    ``{"type": "done", "model", "provider", "usage", "cost_usd"}``. On total
    failure yields ``{"type": "error", "message": ...}``. The call is recorded
    in the LLM-call ledger exactly like the non-streaming path, and it is
    a traced run too: the gateway run row is created and the budget
    reservation runs before any provider is called, same as ``route()``.
    The transport loop stays here (streaming deltas cannot go through
    the non-streaming core), but the run record and the reservation
    are shared with it.
    """
    try:
        gateway_run = await _begin_gateway_run(
            db, request, workspace_id,
            user_id=user_id, agent_id=agent_id, execution_id=execution_id,
        )
        # The one reservation for this streamed call: _begin only
        # creates the run row now, so the check lives here, once.
        # Chain first, same as route(): hosted caps need the key source.
        if not request.max_tokens:
            request.max_tokens = 1024
        providers_to_try, primary_provider = await _resolve_provider_chain(
            db, request.model, preferred_provider,
            workspace_id=str(workspace_id) if workspace_id else None,
        )
        hosted_platform = await _hosted_platform_for_chain(
            db, providers_to_try, primary_provider, workspace_id
        )
        reservation_id = await _enforce_reservation(
            db, gateway_run, workspace_id, None,
            request.model, request.messages, request.max_tokens,
            agent_id=agent_id, user_id=user_id, standalone=True,
            hosted_platform=hosted_platform,
        )
    except MCPError as e:
        yield {"type": "error", "message": e.message}
        return
    # The ledger joins the call to the run: the caller's execution id
    # when one was given, else the gateway run id (same rule the
    # runtime uses when it sets execution_id to its run id).
    ledger_execution_id = execution_id or str(gateway_run["id"])
    model_name = request.model
    system_prompt = _build_system_message(request.messages)
    temperature = request.temperature if request.temperature is not None else 0.7
    messages_dict = _clean_messages([m.model_dump() for m in request.messages])

    # Provider chain resolved before the reservation above.
    last_error = None
    # First transient 429 seen: if every provider fails, the honest
    # error is the rate limit, not the fallback's failure (see route()).
    rate_limit_error: str | None = None
    rate_limit_retry_after: float | None = None

    # Index loop, not `for ... in`: a transient 429 retries the SAME
    # provider in place (see route()).
    provider_idx = 0
    rate_limit_retries = 0
    while provider_idx < len(providers_to_try):
        provider = providers_to_try[provider_idx]
        provider_config, key_source = await _get_provider_config_with_source(
            db, provider, workspace_id
        )
        api_key = get_api_key_for_provider(provider_config)
        is_fallback = provider != primary_provider
        if not api_key:
            # No key for this provider: move on (see route(): the index
            # must advance explicitly in this loop).
            provider_idx += 1
            continue  # Skip providers without a configured key
        start_time = time.monotonic()

        actual_model = model_name
        if is_fallback:
            actual_model = (provider_config or {}).get("default_model") or _get_model_for_provider(provider) or model_name

        prompt_tokens = 0
        completion_tokens = 0
        chunks: list[str] = []

        try:
            if not _is_native_provider(provider):
                # All OpenAI-compatible providers (172+ from models.dev)
                base_url = _base_url_for_provider(provider, provider_config)

                async for evt in _stream_openai_compatible(
                    api_key=api_key, messages=messages_dict, model=actual_model,
                    temperature=temperature, max_tokens=request.max_tokens, base_url=base_url,
                    provider=provider.value,
                ):
                    if evt["type"] == "usage":
                        prompt_tokens = evt["prompt_tokens"]
                        completion_tokens = evt["completion_tokens"]
                    elif evt["type"] == "delta":
                        chunks.append(evt["content"])
                        yield evt

            elif provider == LLMProvider.ANTHROPIC:
                # Anthropic SSE is a different format; do a single-shot call and
                # emit its text as one delta (still token-streamed to the client
                # in one chunk, with real usage recorded).
                result = await _call_anthropic(api_key, messages_dict, actual_model, temperature, request.max_tokens)
                prompt_tokens = result["usage"]["prompt_tokens"]
                completion_tokens = result["usage"]["completion_tokens"]
                content = result["choices"][0]["message"]["content"]
                chunks.append(content)
                yield {"type": "delta", "content": content}

            elif provider == LLMProvider.GOOGLE:
                result = await _call_google(api_key, messages_dict, actual_model, temperature, request.max_tokens)
                prompt_tokens = result["usage"]["prompt_tokens"]
                completion_tokens = result["usage"]["completion_tokens"]
                content = result["choices"][0]["message"]["content"]
                chunks.append(content)
                yield {"type": "delta", "content": content}

            else:
                base_url = (provider_config.get("base_url") if provider_config else None) or ""
                if not base_url:
                    base_url = get_provider_metadata(provider).get("base_url") or ""
                if not base_url:
                    raise MCPError(
                        f"Provider '{provider.value}' has no base URL configured. "
                        "Set a base URL in the Providers page, or choose a different provider.",
                        status_code=400,
                    )
                async for evt in _stream_openai_compatible(
                    api_key=api_key, messages=messages_dict, model=actual_model,
                    temperature=temperature, max_tokens=request.max_tokens, base_url=base_url,
                    provider=provider.value,
                ):
                    if evt["type"] == "usage":
                        prompt_tokens = evt["prompt_tokens"]
                        completion_tokens = evt["completion_tokens"]
                    elif evt["type"] == "delta":
                        chunks.append(evt["content"])
                        yield evt

            duration_ms = int((time.monotonic() - start_time) * 1000)
            # Some OpenAI-compatible endpoints ignore ``include_usage``; if we
            # never got real usage, fall back to a rough token estimate (mirrors
            # the non-streaming path) so cost tracking stays meaningful.
            if prompt_tokens == 0 and completion_tokens == 0:
                joined = "".join(chunks)
                prompt_tokens = max(len(str([m.model_dump() for m in request.messages])) // 4, 10)
                completion_tokens = max(len(joined) // 4, 10)
            # Streamed usage has no provider cost block, so this is
            # always table-priced (and flagged unknown when unpriced).
            priced = calculate_cost_detailed(
                actual_model, prompt_tokens, completion_tokens,
                db=db,
            )
            cost_usd = priced["cost_usd"]

            _record_call(
                db, workspace_id, agent_id, ledger_execution_id,
                provider, actual_model, system_prompt, messages_dict,
                temperature, request.max_tokens,
                "".join(chunks), "stop",
                prompt_tokens, completion_tokens, cost_usd,
                duration_ms, False, None, True,
                cost_known=priced["pricing_known"],
                cost_source=priced["cost_source"],
                eval_run_id=eval_run_id,
                trace_id=str(gateway_run["id"]),
                user_id=user_id,
                key_source=key_source,
            )

            await _finish_gateway_run(
                db, gateway_run,
                provider=provider.value, model=actual_model,
                output="".join(chunks),
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=cost_usd, duration_ms=duration_ms,
            )

            from app.services import guardrails as _guardrails

            _guardrails.settle_reservation(db, reservation_id, cost_usd)
            yield {
                "type": "done",
                "model": actual_model,
                "provider": provider.value,
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                },
                "cost_usd": cost_usd,
            }
            return

        except Exception as e:
            if isinstance(e, httpx.HTTPError):
                error_str = _connect_error_message(provider, e)
            else:
                error_str = str(e)
                # Mask any API keys that might appear in error messages
                for sensitive in [api_key, api_key[:8] if api_key else ""]:
                    if sensitive and len(sensitive) > 4:
                        error_str = error_str.replace(sensitive, _mask_key(sensitive))
            last_error = error_str
            # A transient 429 retries THIS provider first — but only
            # before any content was streamed: once deltas have been
            # yielded, a retry would duplicate output.
            if _is_transient_rate_limit_error(e, error_str) and not chunks:
                if rate_limit_error is None:
                    rate_limit_error = error_str
                    rate_limit_retry_after = getattr(e, "retry_after", None)
                if rate_limit_retries < _429_MAX_RETRIES:
                    rate_limit_retries += 1
                    await asyncio.sleep(
                        _rate_limit_backoff(
                            rate_limit_retries,
                            getattr(e, "retry_after", None),
                        )
                    )
                    continue  # same provider_idx: retry this provider
            rate_limit_retries = 0
            if is_fallback or ((is_rate_limit_error(error_str) or is_dead_key_error(error_str) or is_provider_outage_error(error_str)) and len(providers_to_try) > 1):
                provider_idx += 1
                continue
            break

    # Record the total failure in the ledger for observability. Same
    # honest-error rule as route(): a rate limit beats the fallback's
    # failure.
    final_error = last_error or "No configured providers"
    if rate_limit_error is not None:
        final_error = rate_limit_error
    try:
        _record_call(
            db, workspace_id, agent_id, ledger_execution_id,
            primary_provider, model_name, system_prompt, messages_dict,
            temperature, request.max_tokens, "", "error", 0, 0, 0.0,
            0, True, f"Streaming failed: {final_error}", True,
            trace_id=str(gateway_run["id"]),
            user_id=user_id,
        )
    except Exception:
        pass
    await _finish_gateway_run(
        db, gateway_run,
        provider=primary_provider.value, model=model_name,
        output="", prompt_tokens=0, completion_tokens=0,
        cost_usd=0.0, duration_ms=0,
        status="failed",
        error_message=final_error,
    )
    from app.services import guardrails as _guardrails

    _guardrails.release_reservation(db, reservation_id)
    yield {"type": "error", "message": final_error}


# ─── Cost Tracking ─────────────────────────────────


def _cost_rows(db: AnyDB, workspace_id: str | None, days: int) -> list[dict]:
    """LLM calls within the last N days, date-filtered in Firestore.

    Previously this downloaded the ENTIRE llm_calls collection and filtered
    in Python - an O(n) scan that grows forever. ``query_since`` pushes the
    ``created_at >= cutoff`` range down to Firestore (composite index declared
    in firestore.indexes.json), so only in-window rows ever leave the DB.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    if workspace_id is None:
        rows = db.query_since(LLM_CALLS, None, None, cutoff)
    else:
        rows = db.query_since(LLM_CALLS, "workspace_id", str(workspace_id), cutoff)
    return rows


def _cost_rows_for(db: AnyDB, workspace_ids: list[str] | None, days: int) -> list[dict]:
    """LLM calls for a list of workspaces.

    ``None`` means every workspace (superusers only; the endpoints
    resolve the list before calling). An empty list means no workspace
    the caller may see, so no rows. A workspace id is fetched per id
    because the store has no multi-value equality query.
    """
    if workspace_ids is None:
        return _cost_rows(db, None, days)
    rows: list[dict] = []
    for ws_id in workspace_ids:
        rows.extend(_cost_rows(db, ws_id, days))
    return rows


def call_total_tokens(row: dict) -> int:
    """One ledger row's tokens (#492).

    Some rows carry total_tokens 0 with real prompt/completion
    parts (a provider that reported usage in parts only). Summing
    the stored total alone read those calls as 0 tokens in the
    trace header and cost cards while the call rows showed 94.
    """
    return int(
        row.get("total_tokens")
        or (row.get("prompt_tokens") or 0) + (row.get("completion_tokens") or 0)
    )


async def get_cost_summary(
    db: AnyDB, workspace_id: str | None = None, days: int = 30,
    workspace_ids: list[str] | None = None,
) -> dict:
    """Get cost summary for a workspace or globally.

    ``workspace_ids`` scopes the summary to the caller's workspaces;
    ``None`` is the global total and only superusers may ask for it.
    ``workspace_id`` is kept for single-workspace callers.
    """
    if workspace_ids is None and workspace_id is not None:
        workspace_ids = [str(workspace_id)]
    # Failed calls never reached a provider: 0 tokens, $0. The rows stay
    # in the ledger (and in /mcp/calls, with their error status), but
    # they are not spend, so the cost aggregates skip them.
    rows = [r for r in _cost_rows_for(db, workspace_ids, days) if not r.get("is_error")]

    total_calls = len(rows)
    total_prompt = sum(r.get("prompt_tokens") or 0 for r in rows)
    total_completion = sum(r.get("completion_tokens") or 0 for r in rows)
    total_tokens = sum(call_total_tokens(r) for r in rows)
    total_cost = float(sum(r.get("cost_usd") or 0 for r in rows))

    return {
        "total_cost_usd": round(total_cost, 8),
        "total_prompt_tokens": total_prompt,
        "total_completion_tokens": total_completion,
        "total_tokens": total_tokens,
        "total_calls": total_calls,
        "avg_cost_per_call": round(total_cost / total_calls, 8) if total_calls > 0 else 0,
        "period_days": days,
    }


async def get_cost_by_provider(
    db: AnyDB, workspace_id: str | None = None, days: int = 30,
    workspace_ids: list[str] | None = None,
) -> list[dict]:
    """Get cost breakdown by LLM provider."""
    if workspace_ids is None and workspace_id is not None:
        workspace_ids = [str(workspace_id)]
    # Failed calls are not spend; see get_cost_summary.
    rows = [r for r in _cost_rows_for(db, workspace_ids, days) if not r.get("is_error")]
    agg: dict[str, dict] = {}
    for r in rows:
        prov = r.get("provider") or "unknown"
        entry = agg.setdefault(prov, {"calls": 0, "tokens": 0, "cost_usd": 0.0})
        entry["calls"] += 1
        entry["tokens"] += call_total_tokens(r)
        entry["cost_usd"] += r.get("cost_usd") or 0
    result = [
        {"provider": k, "calls": v["calls"], "tokens": v["tokens"], "cost_usd": round(v["cost_usd"], 8)}
        for k, v in agg.items()
    ]
    result.sort(key=lambda x: x["cost_usd"], reverse=True)
    return result


async def get_cost_by_model(
    db: AnyDB, workspace_id: str | None = None, days: int = 30,
    workspace_ids: list[str] | None = None,
) -> list[dict]:
    """Get cost breakdown by model."""
    if workspace_ids is None and workspace_id is not None:
        workspace_ids = [str(workspace_id)]
    # Failed calls are not spend; see get_cost_summary.
    rows = [r for r in _cost_rows_for(db, workspace_ids, days) if not r.get("is_error")]
    agg: dict[tuple, dict] = {}
    for r in rows:
        key = (r.get("model_name") or "unknown", r.get("provider") or "unknown")
        entry = agg.setdefault(key, {"calls": 0, "tokens": 0, "cost_usd": 0.0})
        entry["calls"] += 1
        entry["tokens"] += call_total_tokens(r)
        entry["cost_usd"] += r.get("cost_usd") or 0
    result = [
        {"model": k[0], "provider": k[1], "calls": v["calls"], "tokens": v["tokens"], "cost_usd": round(v["cost_usd"], 8)}
        for k, v in agg.items()
    ]
    result.sort(key=lambda x: x["cost_usd"], reverse=True)
    return result


async def get_recent_calls(
    db: AnyDB, workspace_id: str | None = None, limit: int = 50,
    execution_id: str | None = None,
    workspace_ids: list[str] | None = None,
) -> list[dict]:
    """Get the newest N LLM calls (order+limit pushed to Firestore).

    ``execution_id`` narrows to one run: the trace endpoint reads its
    calls this way, so a caller no longer has to page the whole list
    and filter client side.

    ``workspace_ids`` scopes the rows to the caller's workspaces;
    ``None`` is the global list and only superusers may ask for it.
    Rows recorded without a workspace (unscoped gateway calls) are
    never in a scoped list.
    """
    if workspace_ids is None and workspace_id is not None:
        workspace_ids = [str(workspace_id)]
    if execution_id is not None:
        rows = db.query(LLM_CALLS, "execution_id", str(execution_id))
        rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        if workspace_ids is not None:
            rows = [r for r in rows if str(r.get("workspace_id") or "") in workspace_ids]
        return rows[:limit]
    if workspace_ids is None:
        rows = db.query_top(LLM_CALLS, None, None, limit)
    else:
        rows = []
        for ws_id in workspace_ids:
            rows.extend(db.query_top(LLM_CALLS, "workspace_id", ws_id, limit))
        rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        rows = rows[:limit]
    return rows
