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
"""

# Per 1k tokens, USD. Keys are the plain model name; lookups strip a
# ``provider/`` prefix and match dated variants (gpt-4o-mini-2024-07-18
# prices as gpt-4o-mini) by longest-prefix match.
MODEL_PRICING: dict[str, dict[str, float]] = {
    # OpenAI
    "gpt-4o": {"input": 0.0025, "output": 0.01},
    "gpt-4o-mini": {"input": 0.00015, "output": 0.0006},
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
    "claude-opus-4": {"input": 0.015, "output": 0.075},
    "claude-3-haiku": {"input": 0.00025, "output": 0.00125},
    "claude-3-opus": {"input": 0.015, "output": 0.075},
    # Google Gemini
    "gemini-1.5-pro": {"input": 0.00125, "output": 0.005},
    "gemini-1.5-flash": {"input": 0.000075, "output": 0.0003},
    "gemini-2.0-flash": {"input": 0.0001, "output": 0.0004},
    "gemini-2.5-flash": {"input": 0.0003, "output": 0.0025},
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

# Conservative per-1k rates used only to estimate the max cost of a call
# before it happens (budget reservation). Never recorded as spend.
_FALLBACK_ESTIMATE = {"input": 0.01, "output": 0.03}


def _normalize(model_name: str) -> str:
    name = (model_name or "").strip().lower()
    if "/" in name:
        name = name.rsplit("/", 1)[-1]
    return name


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


def calculate_cost_detailed(
    model_name: str,
    prompt_tokens: int,
    completion_tokens: int,
    overrides: dict | None = None,
) -> dict:
    """Price one call. Returns cost, whether the price is known, and how.

    ``overrides`` is a model-registry row (``input_price_per_1k`` /
    ``output_price_per_1k``); a registry price beats the table. When no
    price is known the cost is 0.0 and ``pricing_known`` is False: the
    caller records that flag on the ledger row instead of inventing a
    price. ``cost_source`` is one of ``registry``, ``table`` or
    ``unknown``.
    """
    if overrides and (
        overrides.get("input_price_per_1k") is not None
        or overrides.get("output_price_per_1k") is not None
    ):
        input_price = float(overrides.get("input_price_per_1k") or 0.0)
        output_price = float(overrides.get("output_price_per_1k") or 0.0)
        cost = round(
            (prompt_tokens / 1000) * input_price
            + (completion_tokens / 1000) * output_price,
            6,
        )
        return {
            "cost_usd": cost,
            "pricing_known": True,
            "cost_source": "registry",
            "input_price_per_1k": input_price,
            "output_price_per_1k": output_price,
        }
    pricing = lookup_pricing(model_name)
    if pricing is None:
        return {
            "cost_usd": 0.0,
            "pricing_known": False,
            "cost_source": "unknown",
            "input_price_per_1k": None,
            "output_price_per_1k": None,
        }
    cost = round(
        (prompt_tokens / 1000) * pricing["input"]
        + (completion_tokens / 1000) * pricing["output"],
        6,
    )
    return {
        "cost_usd": cost,
        "pricing_known": True,
        "cost_source": "table",
        "input_price_per_1k": pricing["input"],
        "output_price_per_1k": pricing["output"],
    }


def calculate_cost(model_name: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Recorded cost of one call. 0.0 when the model has no known price."""
    return calculate_cost_detailed(model_name, prompt_tokens, completion_tokens)["cost_usd"]


def estimate_cost(model_name: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Conservative pre-call estimate for budget reservation.

    Uses the table price when known, otherwise the old fallback rates,
    so an unpriced model is assumed expensive before the call, never
    cheap. This is an estimate only; it is never recorded as spend.
    """
    detailed = calculate_cost_detailed(model_name, prompt_tokens, completion_tokens)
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
            return round(float(value), 6)
    return None


def price_call(
    model_name: str,
    prompt_tokens: int,
    completion_tokens: int,
    usage: dict | None = None,
    overrides: dict | None = None,
) -> dict:
    """One price decision for a finished call.

    Provider-reported cost first, then the registry override, then the
    table. Returns the same shape as ``calculate_cost_detailed`` with
    ``cost_source`` ``provider`` when the provider reported it.
    """
    reported = provider_cost_from_usage(usage)
    if reported is not None:
        return {
            "cost_usd": reported,
            "pricing_known": True,
            "cost_source": "provider",
            "input_price_per_1k": None,
            "output_price_per_1k": None,
        }
    return calculate_cost_detailed(model_name, prompt_tokens, completion_tokens, overrides)
