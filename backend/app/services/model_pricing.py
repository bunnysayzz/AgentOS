"""Model pricing: one price table every cost surface reads from.

The old table in ``mcp_service`` covered 11 models and priced everything
else at $0.01/$0.03 per 1k tokens. DeepSeek chat costs about $0.00014 /
$0.00028 per 1k, so a DeepSeek run was billed about 70x its real price
in AgentOS math while the provider invoice said something else entirely.
The dashboard, the budget meter, telemetry and the run trace all read
this table, so they agreed with each other and disagreed with the
invoice. That is the bug this module fixes.

Prices here are per 1k tokens in USD, taken from the providers public
list prices (OpenAI, Anthropic, Google, DeepSeek, Groq, Mistral,
Cerebras). They are a snapshot, not a live feed: list prices move, so
two rules keep the numbers honest.

1. Provider-reported cost wins. When a provider returns a cost with its
   usage block (OpenRouter does), that number is recorded and the table
   is never consulted for that call.
2. Unknown models cost nothing on the record and are flagged. A model
   with no price gets ``cost_usd`` 0.0 and ``pricing_known`` False,
   instead of an invented fallback price. The budget reservation path
   still uses a conservative estimate for unknown models (see
   ``estimate_cost``), so an unpriced model cannot silently blow past
   a cap, but the recorded spend never pretends to know a price it
   does not.

A workspace can override a price for a custom model in the model
registry (``input_price_per_1k`` / ``output_price_per_1k`` on the model
row); pass those in as ``overrides`` to ``calculate_cost_detailed``.

Price lookup order (B11), same for ``calculate_cost``,
``calculate_cost_detailed``, ``estimate_cost`` and ``price_call``:

1. an explicit ``overrides`` row handed to the call (a registry row the
   caller already fetched);
2. the ``model_registry`` collection, via the optional ``db`` argument
   (``lookup_registry_price``): a price changed there changes the cost
   of the next call, no code change, no redeploy of pricing code;
3. the built-in table below (``MODEL_PRICING``), which is also the seed
   the registry is populated from when it is empty (see
   ``seed_default_models`` in ``mcp_service``) and the fallback when
   the registry has no row for the model;
4. unknown: cost 0.0, ``pricing_known`` False.

The table never overrides a registry row. ``calculate_cost`` keeps its
three positional arguments; ``db`` is keyword-only so existing callers
keep working and the registry lookup is explicit, not a global.
"""

from app.core.collections import MODEL_REGISTRY

# Per 1k tokens, USD. Keys are the plain model name; lookups strip a
# ``provider/`` prefix and match dated variants (gpt-4o-mini-2024-07-18
# prices as gpt-4o-mini) by longest-prefix match.
MODEL_PRICING: dict[str, dict[str, float]] = {
    # OpenAI
    "gpt-4o": {"input": 0.0025, "output": 0.01, "cache_read": 0.00125},
    "gpt-4o-mini": {"input": 0.00015, "output": 0.0006, "cache_read": 0.000075},
    "gpt-4.1": {"input": 0.002, "output": 0.008},
    "gpt-4.1-mini": {"input": 0.0004, "output": 0.0016},
    "gpt-4.1-nano": {"input": 0.0001, "output": 0.0004},
    "gpt-4-turbo": {"input": 0.01, "output": 0.03},
    "gpt-3.5-turbo": {"input": 0.0005, "output": 0.0015},
    "gpt-5": {"input": 0.00125, "output": 0.01},
    "gpt-5-mini": {"input": 0.00025, "output": 0.002},
    "o1": {"input": 0.015, "output": 0.06},
    "o1-mini": {"input": 0.003, "output": 0.012},
    "o3": {"input": 0.002, "output": 0.008},
    "o3-mini": {"input": 0.0011, "output": 0.0044},
    # Anthropic
    "claude-3-5-sonnet": {"input": 0.003, "output": 0.015},
    "claude-3-7-sonnet": {"input": 0.003, "output": 0.015},
    "claude-sonnet-4": {"input": 0.003, "output": 0.015},
    "claude-sonnet-4-5": {"input": 0.003, "output": 0.015, "cache_read": 0.0003, "cache_write": 0.00375},
    "claude-opus-4": {"input": 0.015, "output": 0.075},
    "claude-opus-4-1": {"input": 0.015, "output": 0.075},
    "claude-haiku-4-5": {"input": 0.001, "output": 0.005, "cache_read": 0.0001, "cache_write": 0.00125},
    "claude-3-haiku": {"input": 0.00025, "output": 0.00125},
    "claude-3-opus": {"input": 0.015, "output": 0.075},
    # Google Gemini
    "gemini-1.5-pro": {"input": 0.00125, "output": 0.005},
    "gemini-1.5-flash": {"input": 0.000075, "output": 0.0003},
    "gemini-2.0-flash": {"input": 0.0001, "output": 0.0004},
    "gemini-2.5-flash": {"input": 0.0003, "output": 0.0025, "cache_read": 0.000075},
    "gemini-2.5-pro": {"input": 0.00125, "output": 0.01},
    # DeepSeek
    "deepseek-chat": {"input": 0.00014, "output": 0.00028},
    "deepseek-reasoner": {"input": 0.00055, "output": 0.00219},
    # AgentRouter serves DeepSeek v4 flash under this name. No public
    # list price exists for the proxied model, so it is priced at the
    # DeepSeek chat rates and marked estimated; a provider-reported
    # cost, when one arrives, replaces it.
    "deepseek-v4-flash": {"input": 0.00014, "output": 0.00028},
    # Groq
    "llama-3.3-70b-versatile": {"input": 0.00059, "output": 0.00079},
    "llama-3.1-8b-instant": {"input": 0.00005, "output": 0.00008},
    "mixtral-8x7b-32768": {"input": 0.00027, "output": 0.00027},
    "gemma2-9b-it": {"input": 0.0002, "output": 0.0002},
    # Groq's default model (served as openai/gpt-oss-120b) and its
    # smaller sibling. Groq list prices, $0.15/$0.60 and $0.075/$0.30
    # per 1M tokens. Without these rows every Groq-default call recorded
    # $0: the registry has no row for them on an install seeded before
    # they were added, so the table is what prices them. A registry row
    # beats these numbers when an admin sets one.
    "gpt-oss-120b": {"input": 0.00015, "output": 0.0006},
    "gpt-oss-20b": {"input": 0.000075, "output": 0.0003},
    # Mistral
    "mistral-large-latest": {"input": 0.002, "output": 0.006},
    "mistral-small-latest": {"input": 0.0002, "output": 0.0006},
    "mistral-medium-latest": {"input": 0.0004, "output": 0.0012},
    "open-mistral-7b": {"input": 0.00025, "output": 0.00025},
    "codestral-latest": {"input": 0.0002, "output": 0.0006},
    # Cerebras
    "llama3.1-8b": {"input": 0.0001, "output": 0.0001},
    "llama-3.3-70b": {"input": 0.0006, "output": 0.0006},
    # Local / free
    "ollama": {"input": 0.0, "output": 0.0},
}

# ─── Canonical default catalog ──────────────────────────────────────
# The ONE model set the registry is seeded from AND the /mcp/models
# fallback returns when the registry is empty. Bug 15: two sessions saw
# two different 12-model catalogues, because the seed only ran when the
# registry was empty (so whatever an older deploy seeded stayed forever)
# while the empty-registry fallback returned a different hardcoded set.
# Both paths now read this one list, and seed_default_models upserts it,
# so every session converges on the same catalogue. Prices live in
# MODEL_PRICING above (one table); this list only adds the provider and
# context window per model. Keep the count at 12: the seed test asserts
# it, and the Providers page shows exactly this set.
CANONICAL_DEFAULT_MODELS: list[dict] = [
    {"provider": "anthropic", "model_name": "claude-opus-4-1", "context": 200000},
    {"provider": "anthropic", "model_name": "claude-sonnet-4-5", "context": 200000},
    {"provider": "anthropic", "model_name": "claude-haiku-4-5", "context": 200000},
    {"provider": "google", "model_name": "gemini-2.5-pro", "context": 1000000},
    {"provider": "google", "model_name": "gemini-2.5-flash", "context": 1000000},
    {"provider": "google", "model_name": "gemini-2.0-flash", "context": 1000000},
    {"provider": "groq", "model_name": "llama-3.1-8b-instant", "context": 131072},
    {"provider": "groq", "model_name": "gpt-oss-120b", "context": 131072},
    {"provider": "openai", "model_name": "gpt-5", "context": 400000},
    {"provider": "openai", "model_name": "gpt-5-mini", "context": 400000},
    {"provider": "openai", "model_name": "gpt-4.1", "context": 1000000},
    {"provider": "openai", "model_name": "gpt-4o", "context": 128000},
]

# Conservative per-1k rates used only to estimate the max cost of a call
# before it happens (budget reservation). Never recorded as spend.
_FALLBACK_ESTIMATE = {"input": 0.01, "output": 0.03}


def _normalize(model_name: str) -> str:
    name = (model_name or "").strip().lower()
    if "/" in name:
        name = name.rsplit("/", 1)[-1]
    return name


# Collection holding the model registry rows (see ModelRegistry in
# app/models/mcp.py: provider, model_name, input_price_per_1k,
# output_price_per_1k, context_window, is_active, is_deprecated).
# Rows are plain dicts from the store (Firestore/SQLite via FirestoreDB);
# the ORM model is only the schema, the store is the source of truth.


def lookup_registry_price(db, model_name: str) -> dict | None:
    """Registry price row for a model, or None when it has no priced row.

    Matches the exact name first, then the bare name with a provider
    prefix stripped (``openai/gpt-oss-120b`` finds a ``gpt-oss-120b``
    row), then a provider-prefixed row for a bare name. A row with
    neither price set is not a price and returns None, so the caller
    falls through to the built-in table. A lookup failure (store
    error) also returns None: pricing must never fail a call because
    the registry read failed.
    """
    if db is None:
        return None
    name = (model_name or "").strip()
    if not name:
        return None
    try:
        rows = db.query(MODEL_REGISTRY, "model_name", name)
        base = _normalize(name)
        if not rows and base != name:
            rows = db.query(MODEL_REGISTRY, "model_name", base)
        if not rows and "/" not in name:
            rows = [
                r
                for r in db.query(MODEL_REGISTRY)
                if (r.get("model_name") or "").strip().lower().endswith("/" + base)
                or _normalize(r.get("model_name") or "") == base
            ]
        if not rows:
            return None
        row = rows[0]
        if row.get("input_price_per_1k") is None and row.get("output_price_per_1k") is None:
            return None
        return row
    except Exception:
        return None


def lookup_pricing(model_name: str) -> dict[str, float] | None:
    """Price row for a model, or None when the model has no known price."""
    name = _normalize(model_name)
    if not name:
        return None
    if name.endswith(":free"):
        return {"input": 0.0, "output": 0.0}
    if name in MODEL_PRICING:
        return MODEL_PRICING[name]
    # Dated variant, e.g. gpt-4o-mini-2024-07-18 prices as gpt-4o-mini.
    best = None
    for key in MODEL_PRICING:
        if name.startswith((key + "-", key + ":")) and (
            best is None or len(key) > len(best)
        ):
            best = key
    if best is not None:
        return MODEL_PRICING[best]
    return None



# Bucket rates when the table row has no explicit one (#411). Cache
# reads are about a tenth of input at Anthropic and Google, half at
# OpenAI; cache writes about 1.25x input at Anthropic; reasoning
# tokens bill at the output rate everywhere they are reported. The
# explicit rows above win; these defaults only fill gaps, and the
# breakdown says which rate priced each bucket.
_BUCKET_DEFAULTS = {"cache_read": 0.1, "cache_write": 1.25}


def usage_buckets(usage: dict | None) -> dict:
    """Normalize provider usage into cache/reasoning buckets.

    OpenAI: prompt_tokens_details.cached_tokens (subset of prompt),
    completion_tokens_details.reasoning_tokens (subset of completion).
    Anthropic: cache_read_input_tokens / cache_creation_input_tokens
    (the caller folds them into prompt_tokens). Google:
    cachedContentTokenCount / thoughtsTokenCount, also passed through
    as cache_read_tokens / reasoning_tokens by the caller.
    """
    usage = usage or {}
    prompt_details = usage.get("prompt_tokens_details") or {}
    completion_details = usage.get("completion_tokens_details") or {}
    def _int(*values):
        for value in values:
            if isinstance(value, (int, float)) and value > 0:
                return int(value)
        return 0
    return {
        "cache_read_tokens": _int(
            usage.get("cache_read_tokens"), usage.get("cache_read_input_tokens"),
            usage.get("cachedContentTokenCount"), prompt_details.get("cached_tokens")),
        "cache_write_tokens": _int(
            usage.get("cache_write_tokens"), usage.get("cache_creation_input_tokens")),
        "reasoning_tokens": _int(
            usage.get("reasoning_tokens"), usage.get("thoughtsTokenCount"),
            completion_details.get("reasoning_tokens")),
    }


def _bucket_rates(pricing: dict, overrides: dict | None) -> dict:
    overrides = overrides or {}
    input_price = float(overrides.get("input_price_per_1k") or pricing.get("input") or 0.0)
    output_price = float(overrides.get("output_price_per_1k") or pricing.get("output") or 0.0)
    return {
        "input": input_price,
        "output": output_price,
        "cache_read": float(
            overrides.get("cache_read_price_per_1k")
            or pricing.get("cache_read")
            or input_price * _BUCKET_DEFAULTS["cache_read"]),
        "cache_write": float(
            overrides.get("cache_write_price_per_1k")
            or pricing.get("cache_write")
            or input_price * _BUCKET_DEFAULTS["cache_write"]),
        "reasoning": float(
            overrides.get("reasoning_price_per_1k")
            or pricing.get("reasoning")
            or output_price),
    }


def _priced(prompt_tokens, completion_tokens, rates, buckets):
    """Bucket math: bucket tokens are subsets of the totals, priced
    at their own rate instead of the plain input/output rate."""
    cache_read = min(buckets["cache_read_tokens"], prompt_tokens)
    cache_write = min(buckets["cache_write_tokens"],
                      max(prompt_tokens - cache_read, 0))
    reasoning = min(buckets["reasoning_tokens"], completion_tokens)
    plain_input = max(prompt_tokens - cache_read - cache_write, 0)
    plain_output = max(completion_tokens - reasoning, 0)
    parts = {
        "input_usd": plain_input / 1000 * rates["input"],
        "cache_read_usd": cache_read / 1000 * rates["cache_read"],
        "cache_write_usd": cache_write / 1000 * rates["cache_write"],
        "output_usd": plain_output / 1000 * rates["output"],
        "reasoning_usd": reasoning / 1000 * rates["reasoning"],
    }
    breakdown = {k: round(v, 8) for k, v in parts.items()}
    breakdown["buckets"] = {
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "reasoning_tokens": reasoning,
    }
    breakdown["rates_per_1k"] = rates
    return round(sum(parts.values()), 8), breakdown


def calculate_cost_detailed(
    model_name: str,
    prompt_tokens: int,
    completion_tokens: int,
    overrides: dict | None = None,
    *,
    db=None,
    buckets: dict | None = None,
) -> dict:
    """Price one call. Returns cost, whether the price is known, and how.

    Lookup order: an explicit ``overrides`` row first, then the model
    registry (``db``, see ``lookup_registry_price``), then the built-in
    table. A registry price beats the table even when they disagree.
    When no price is known the cost is 0.0 and ``pricing_known`` is
    False: the caller records that flag on the ledger row instead of
    inventing a price. ``cost_source`` is one of ``registry``,
    ``table`` or ``unknown``.

    Cache read/write and reasoning buckets (#411) price at their own
    rates and are subsets of the prompt/completion totals. Cost keeps
    sub-cent precision (8 places) so a real small cost never rounds
    to 0.00; ``breakdown`` carries each bucket amount and rate.
    """
    buckets = buckets or {"cache_read_tokens": 0, "cache_write_tokens": 0,
                          "reasoning_tokens": 0}
    if overrides and (
        overrides.get("input_price_per_1k") is not None
        or overrides.get("output_price_per_1k") is not None
    ):
        rates = _bucket_rates({}, overrides)
        cost, breakdown = _priced(prompt_tokens, completion_tokens, rates, buckets)
        return {
            "cost_usd": cost,
            "pricing_known": True,
            "cost_source": "registry",
            "input_price_per_1k": rates["input"],
            "output_price_per_1k": rates["output"],
            "breakdown": breakdown,
        }
    registry_row = lookup_registry_price(db, model_name)
    if registry_row is not None:
        rates = _bucket_rates(lookup_pricing(model_name) or {}, registry_row)
        cost, breakdown = _priced(prompt_tokens, completion_tokens, rates, buckets)
        return {
            "cost_usd": cost,
            "pricing_known": True,
            "cost_source": "registry",
            "input_price_per_1k": rates["input"],
            "output_price_per_1k": rates["output"],
            "breakdown": breakdown,
        }
    pricing = lookup_pricing(model_name)
    if pricing is None:
        return {
            "cost_usd": 0.0,
            "pricing_known": False,
            "cost_source": "unknown",
            "input_price_per_1k": None,
            "output_price_per_1k": None,
            "breakdown": None,
        }
    rates = _bucket_rates(pricing, None)
    cost, breakdown = _priced(prompt_tokens, completion_tokens, rates, buckets)
    return {
        "cost_usd": cost,
        "pricing_known": True,
        "cost_source": "table",
        "input_price_per_1k": pricing["input"],
        "output_price_per_1k": pricing["output"],
        "breakdown": breakdown,
    }

def calculate_cost(
    model_name: str, prompt_tokens: int, completion_tokens: int, *, db=None
) -> float:
    """Recorded cost of one call. 0.0 when the model has no known price.

    With ``db`` the model registry is read first, so a price changed
    there changes this cost on the next call; without it the built-in
    table prices the call.
    """
    return calculate_cost_detailed(
        model_name, prompt_tokens, completion_tokens, db=db
    )["cost_usd"]


def estimate_cost(
    model_name: str, prompt_tokens: int, completion_tokens: int, *, db=None
) -> float:
    """Conservative pre-call estimate for budget reservation.

    Uses the registry price (``db``) when one exists, else the table
    price when known, otherwise the old fallback rates, so an unpriced
    model is assumed expensive before the call, never cheap. This is an
    estimate only; it is never recorded as spend.
    """
    detailed = calculate_cost_detailed(
        model_name, prompt_tokens, completion_tokens, db=db
    )
    if detailed["pricing_known"]:
        return detailed["cost_usd"]
    return round(
        (prompt_tokens / 1000) * _FALLBACK_ESTIMATE["input"]
        + (completion_tokens / 1000) * _FALLBACK_ESTIMATE["output"],
        6,
    )


def provider_cost_from_usage(usage: dict | None) -> float | None:
    """Cost reported by the provider itself, if the usage block has one.

    OpenRouter and some proxies return ``usage.cost`` (and sometimes
    ``usage.total_cost``) with the response. When present it beats the
    table: the provider knows what it charged.
    """
    if not isinstance(usage, dict):
        return None
    for key in ("cost", "total_cost", "cost_usd"):
        value = usage.get(key)
        if isinstance(value, (int, float)) and value >= 0:
            return round(float(value), 8)
    return None


def price_call(
    model_name: str,
    prompt_tokens: int,
    completion_tokens: int,
    usage: dict | None = None,
    overrides: dict | None = None,
    *,
    db=None,
) -> dict:
    """One price decision for a finished call.

    Provider-reported cost first, then the registry override, then the
    registry via ``db``, then the table. Returns the same shape as
    ``calculate_cost_detailed`` with ``cost_source`` ``provider`` when
    the provider reported it.
    """
    reported = provider_cost_from_usage(usage)
    if reported is not None:
        return {
            "cost_usd": reported,
            "pricing_known": True,
            "cost_source": "provider",
            "input_price_per_1k": None,
            "output_price_per_1k": None,
            "breakdown": {"buckets": usage_buckets(usage)},
        }
    return calculate_cost_detailed(
        model_name, prompt_tokens, completion_tokens, overrides, db=db,
        buckets=usage_buckets(usage),
    )
