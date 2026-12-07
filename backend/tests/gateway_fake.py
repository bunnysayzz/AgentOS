"""Shared helper for tests that stand in for the MCP gateway.

A scripted ``route_chat_completion`` / ``route_chat_completion_raw``
fake skips the real gateway, which always writes one ``llm_calls``
row per call. Since T8 the run totals are read from that ledger, so
a fake that skips the row leaves every run at zero spend and trips
neither the token budget nor the reservation. Call
:func:`record_ledger_row` in the fake, before returning the canned
response, and the fake behaves like the gateway it replaces.
"""

from app.core.enums import LLMProvider


def record_ledger_row(db, request, response, kwargs):
    """Record the ``llm_calls`` row a scripted gateway response stands for.

    ``response`` is either a raw dict (``route_chat_completion_raw``)
    or a ``ChatCompletionResponse`` (``route_chat_completion``). The
    row joins the owning run by trace id. No run in kwargs means a
    standalone call the test does not trace, so nothing is recorded.
    """
    from app.services import mcp_service

    run = (kwargs or {}).get("run")
    if run is None:
        return
    if isinstance(response, dict):
        usage = response.get("usage") or {}
        cost = response.get("cost_usd") or 0.0
        content = (response.get("message") or {}).get("content") or ""
        provider = response.get("provider") or "groq"
    else:
        usage = response.usage or {}
        cost = response.cost_usd or 0.0
        content = response.choices[0]["message"]["content"] if response.choices else ""
        provider = response.provider
    try:
        provider_enum = provider if isinstance(provider, LLMProvider) else LLMProvider(str(provider))
    except ValueError:
        provider_enum = LLMProvider.OPENAI
    mcp_service._record_call(
        db,
        (kwargs or {}).get("workspace_id"),
        (kwargs or {}).get("agent_id"),
        (kwargs or {}).get("execution_id"),
        provider_enum,
        request.model,
        None,
        [m.model_dump() for m in request.messages],
        request.temperature,
        request.max_tokens,
        content,
        "stop",
        usage.get("prompt_tokens", 0),
        usage.get("completion_tokens", 0),
        cost,
        0,
        False,
        None,
        False,
        trace_id=str(run["id"]),
        eval_run_id=(kwargs or {}).get("eval_run_id"),
        user_id=(kwargs or {}).get("user_id"),
        ab_variant_id=(kwargs or {}).get("ab_variant_id"),
    )
