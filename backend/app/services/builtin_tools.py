"""Builtin tool executors.

The nine seeded public tools (Web Search, Web Extract, Calculator, Current Date and
Time, UUID Generator, JSON Formatter, Word Counter, GitHub Search,
Write Code, Send Email) are offered to the model but ``run_tool`` used to have no builtin branch, so every call
failed with "has no resolvable source URL". These executors run locally
in-process: no external credentials, no stored secrets, no network call
except Web Search and Web Extract (Tavily first, Exa as the multi-hop
fallback, DuckDuckGo last with no key; the keyed ones
read their key from the workspace Secrets at call time), GitHub
Search (public repos and issues need no token; code search needs a
GITHUB_TOKEN secret), and Send Email (deployment SMTP setting, off
unless configured).

The three workspace tools the demo seed binds to its demo agents
(Search Knowledge Base, Get Order Status, Slack Notify) have real
executors here too. They used to be stubs: ``is_builtin_tool`` matched
them (their source is the literal string "builtin") but no executor
existed for their workspace-suffixed slugs, so every agent tool call
failed with "has no executor". Search reads the workspace memory the
seed wrote, order status reads the seeded demo orders, and Slack posts
to the webhook URL configured on the tool (unconfigured means a clear
configuration error, never a fake success).

Every executor returns ``{"ok": True, "data": ...}`` or
``{"ok": False, "error": ...}`` so the runtime can retry transient
failures and report permanent ones the same way it does for HTTP tools.
"""

import ast
import json
import logging
import operator
import re
import uuid
from datetime import datetime, timezone

import httpx

from app.core.collections import ORDERS

logger = logging.getLogger(__name__)

# Collection holding the seeded demo orders the order-status tool reads.

_BUILTIN_SLUGS = {
    "web-search",
    "web-extract",
    "calculator",
    "current-datetime",
    "uuid-generator",
    "json-formatter",
    "word-counter",
    "github-search",
    "write-code",
    "send-email",
}


def smtp_configured() -> bool:
    """True when the deployment has an SMTP host for outbound email."""
    from app.core.config import settings

    return settings.smtp_configured


async def _send_email(params: dict, ctx: dict | None = None) -> dict:
    """Send one plain-text email through the deployment SMTP setting.

    Off unless SMTP_HOST is set: an unconfigured deploy gets a clear
    configuration error, never a fake success. The SMTP call is
    blocking, so it runs in a worker thread.
    """
    import asyncio
    import smtplib
    from email.message import EmailMessage

    from app.core.config import settings

    to = str(params.get("to") or params.get("address") or "").strip()
    subject = str(params.get("subject") or "AgentOS workflow delivery").strip()
    body = str(params.get("message") or params.get("body") or "")
    if not to:
        return {"ok": False, "error": "send-email needs a 'to' address"}
    if "@" not in to:
        return {"ok": False, "error": f"send-email got an invalid address '{to}'"}
    if not settings.smtp_configured:
        return {
            "ok": False,
            "error": (
                "Email is not configured on this deployment: set SMTP_HOST "
                "(and SMTP_FROM) in Settings, then try again."
            ),
        }

    def _send() -> None:
        msg = EmailMessage()
        msg["From"] = settings.SMTP_FROM or settings.SMTP_USERNAME
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        if settings.SMTP_USE_TLS:
            server = smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=15)
            try:
                server.starttls()
                if settings.SMTP_USERNAME:
                    server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
                server.send_message(msg)
            finally:
                server.quit()
        else:
            server = smtplib.SMTP_SSL(settings.SMTP_HOST, settings.SMTP_PORT, timeout=15)
            try:
                if settings.SMTP_USERNAME:
                    server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
                server.send_message(msg)
            finally:
                server.quit()

    try:
        await asyncio.to_thread(_send)
    except Exception as exc:  # noqa: BLE001 - network failure is a retryable tool error
        logger.warning("send-email failed for %r: %s", to, exc)
        return {"ok": False, "error": f"Email send failed: {exc}", "retryable": True}
    return {"ok": True, "data": {"to": to, "subject": subject}}


def is_builtin_tool(tool: dict) -> bool:
    """True when a tool row is one of the seeded builtin tools."""
    if (tool.get("tool_type") or "") == "builtin":
        return True
    if (tool.get("source") or "") == "builtin":
        return True
    return (tool.get("slug") or "") in _BUILTIN_SLUGS


# ─── Calculator (safe AST eval, no eval()) ──────────────────────────

_ALLOWED_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_ALLOWED_UNARYOPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _eval_node(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_BINOPS:
        return _ALLOWED_BINOPS[type(node.op)](_eval_node(node.left), _eval_node(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _ALLOWED_UNARYOPS:
        return _ALLOWED_UNARYOPS[type(node.op)](_eval_node(node.operand))
    raise ValueError("unsupported expression: only numbers and + - * / % ** () are allowed")


def _calculator(params: dict, ctx: dict | None = None) -> dict:
    expression = str(params.get("expression") or "").strip()
    if not expression:
        return {"ok": False, "error": "calculator needs an 'expression' argument"}
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError:
        return {"ok": False, "error": f"could not parse expression: {expression!r}"}
    try:
        result = _eval_node(tree)
    except Exception as exc:  # noqa: BLE001 - bad input is a tool error, not a crash
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "data": {"expression": expression, "result": result}}


# ─── Current date and time ──────────────────────────────────────────


def _current_datetime(params: dict, ctx: dict | None = None) -> dict:
    tz_name = str(params.get("timezone") or "UTC").strip() or "UTC"
    try:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(tz_name)
    except Exception:
        return {"ok": False, "error": f"unknown timezone: {tz_name!r}"}
    now = datetime.now(tz)
    return {
        "ok": True,
        "data": {
            "timezone": tz_name,
            "iso": now.isoformat(),
            "date": now.strftime("%Y-%m-%d"),
            "time": now.strftime("%H:%M:%S"),
            "utc_iso": datetime.now(timezone.utc).isoformat(),
        },
    }


# ─── UUID generator ─────────────────────────────────────────────────


def _uuid_generator(params: dict, ctx: dict | None = None) -> dict:
    try:
        count = int(params.get("count") or 1)
    except (TypeError, ValueError):
        return {"ok": False, "error": "'count' must be an integer"}
    if count < 1 or count > 100:
        return {"ok": False, "error": "'count' must be between 1 and 100"}
    return {"ok": True, "data": {"uuids": [str(uuid.uuid4()) for _ in range(count)]}}


# ─── JSON formatter ─────────────────────────────────────────────────


def _json_formatter(params: dict, ctx: dict | None = None) -> dict:
    text = str(params.get("text") or "")
    if not text.strip():
        return {"ok": False, "error": "json-formatter needs a 'text' argument"}
    try:
        parsed = json.loads(text)
    except Exception as exc:  # noqa: BLE001 - bad input is a tool error
        return {"ok": False, "error": f"invalid JSON: {exc}"}
    try:
        indent = int(params.get("indent") or 2)
    except (TypeError, ValueError):
        indent = 2
    indent = max(0, min(indent, 8))
    formatted = json.dumps(parsed, indent=indent if indent else None, ensure_ascii=False)
    return {"ok": True, "data": {"formatted": formatted}}


# ─── Word counter ───────────────────────────────────────────────────


def _word_counter(params: dict, ctx: dict | None = None) -> dict:
    text = str(params.get("text") or "")
    return {
        "ok": True,
        "data": {
            "words": len(text.split()),
            "characters": len(text),
            "characters_no_spaces": len(text.replace(" ", "")),
            "lines": text.count("\n") + 1 if text else 0,
        },
    }


# ─── Web search (Tavily first, Exa for multi-hop, DuckDuckGo last) ──
# Tavily is the primary: the most agent-native contract (search +
# extract on one credit pool, 1,000 free credits a month, no card).
# Exa is the fallback for multi-hop or comparison questions, where one
# Nov 2026 benchmark found Tavily's default single search weak (18%
# multi-hop accuracy vs Exa 50%): when Tavily comes back empty the
# search is retried on Exa before giving up. Brave is deliberately not
# in the chain: it has had no free plan since Feb 2026 (card required).
# DuckDuckGo instant-answer needs no key and is the last resort, so
# search still answers something with no key configured at all.
#
# Keys are BYOK: the workspace brings TAVILY_API_KEY / EXA_API_KEY as
# Secrets, resolved at call time, never hardcoded, never logged.
# A 429 from a provider is a quota error, not a generic failure, and it
# is not retried: retrying an exhausted monthly allowance just burns
# the run. The per-run budget (5 searches, search + extract together)
# is counted per execution id, so one run cannot loop on search
# forever; the model is told to continue with what it already has.

MAX_WEB_SEARCHES_PER_RUN = 5

# How many execution ids the budget counter keeps before it starts
# forgetting the oldest ones. Runs are short-lived; this is only a
# guard against unbounded growth, not a cache.
_MAX_TRACKED_SEARCH_RUNS = 1000

_search_counts: dict[str, int] = {}


def reset_search_budgets() -> None:
    """Clear the per-run search counters (tests)."""
    _search_counts.clear()


def _search_budget_error(execution_id: str | None) -> dict | None:
    """The budget error when this run already used its searches, else None."""
    if not execution_id:
        return None
    if _search_counts.get(execution_id, 0) >= MAX_WEB_SEARCHES_PER_RUN:
        return {
            "ok": False,
            "error": (
                f"Web search budget for this run is used up "
                f"({MAX_WEB_SEARCHES_PER_RUN} searches per run). "
                "Continue with the results already gathered."
            ),
            "budget_exceeded": True,
        }
    return None


def _count_search(execution_id: str | None) -> None:
    """Count one search or extract against this run's budget."""
    if not execution_id:
        return
    if (
        execution_id not in _search_counts
        and len(_search_counts) >= _MAX_TRACKED_SEARCH_RUNS
    ):
        _search_counts.pop(next(iter(_search_counts)))
    _search_counts[execution_id] = _search_counts.get(execution_id, 0) + 1


def _quota_error(provider: str) -> dict:
    """A 429 surfaced as quota-exhausted, never as a generic failure.

    Deliberately no "HTTP 429" in the message and no ``retryable`` flag:
    the run retry layer treats both as "try again", and retrying an
    exhausted monthly allowance only burns the run.
    """
    return {
        "ok": False,
        "error": (
            f"Web search quota exhausted on {provider}: the free monthly "
            "allowance is used up. Add a key for the other provider as a "
            "workspace secret (TAVILY_API_KEY or EXA_API_KEY), or try again "
            "after the allowance resets."
        ),
        "quota_exhausted": True,
    }


def _search_error(provider: str) -> dict:
    """A pinned-provider failure: honest, and worth one retry."""
    return {
        "ok": False,
        "error": f"{provider} search failed, try again.",
        "retryable": True,
    }


async def _web_search(params: dict, ctx: dict | None = None) -> dict:
    """Search the web: Tavily, then Exa, then DuckDuckGo.

    ``provider`` picks one provider ("tavily" or "exa") or "auto", the
    default chain. In auto mode a Tavily failure or an empty Tavily
    result falls through to Exa, and a 429 on every keyed provider
    comes back as a quota error instead of silently degrading to the
    no-key fallback. Every provider returns the same shape:
    {query, results: [{title, url, snippet}], provider}, so the URLs
    double as citations for the answer.
    """
    query = str(params.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "web-search needs a 'query' argument"}
    try:
        max_results = int(params.get("max_results") or 5)
    except (TypeError, ValueError):
        max_results = 5
    max_results = max(1, min(max_results, 10))
    provider = str(params.get("provider") or "auto").strip().lower()
    if provider not in ("auto", "tavily", "exa"):
        return {
            "ok": False,
            "error": f"web-search provider must be auto, tavily, or exa, got '{provider}'",
        }
    search_depth = str(params.get("search_depth") or "basic").strip().lower()
    if search_depth not in ("basic", "advanced"):
        return {
            "ok": False,
            "error": f"web-search search_depth must be basic or advanced, got '{search_depth}'",
        }
    execution_id = (ctx or {}).get("execution_id")
    budget_error = _search_budget_error(execution_id)
    if budget_error is not None:
        return budget_error
    _count_search(execution_id)
    db = (ctx or {}).get("db")
    workspace_id = (ctx or {}).get("workspace_id")
    tavily_key = exa_key = None
    if db is not None and workspace_id:
        from app.services import secret_service

        tavily_key = await secret_service.get_secret_value_by_slug(
            db, workspace_id, "TAVILY_API_KEY"
        )
        exa_key = await secret_service.get_secret_value_by_slug(
            db, workspace_id, "EXA_API_KEY"
        )
    if provider == "tavily":
        if not tavily_key:
            return {
                "ok": False,
                "error": (
                    "web-search with provider tavily needs a Tavily key. "
                    "Add one as the TAVILY_API_KEY secret on the Secrets page."
                ),
            }
        result = await _search_tavily(query, max_results, tavily_key, search_depth)
        return result if result is not None else _search_error("Tavily")
    if provider == "exa":
        if not exa_key:
            return {
                "ok": False,
                "error": (
                    "web-search with provider exa needs an Exa key. "
                    "Add one as the EXA_API_KEY secret on the Secrets page."
                ),
            }
        result = await _search_exa(query, max_results, exa_key)
        return result if result is not None else _search_error("Exa")
    quota_error: dict | None = None
    empty_ok: dict | None = None
    if tavily_key:
        result = await _search_tavily(query, max_results, tavily_key, search_depth)
        if result is not None:
            if result.get("ok"):
                results = (result.get("data") or {}).get("results") or []
                if results:
                    return result
                # Thin Tavily result: retry on Exa before giving up.
                empty_ok = result
            elif result.get("quota_exhausted"):
                quota_error = result
    if exa_key:
        result = await _search_exa(query, max_results, exa_key)
        if result is not None:
            if result.get("ok"):
                results = (result.get("data") or {}).get("results") or []
                if results:
                    return result
                empty_ok = result
            if result.get("quota_exhausted"):
                quota_error = result
    if quota_error is not None:
        # Every keyed provider answered quota-exhausted: say so instead
        # of silently degrading to the no-key fallback.
        return quota_error
    ddg = await _search_duckduckgo(query, max_results)
    if ddg.get("ok") or empty_ok is None:
        return ddg
    # The no-key fallback failed but a keyed provider already answered
    # honestly with zero results: the empty answer beats the error.
    return empty_ok


async def _search_tavily(
    query: str, max_results: int, api_key: str, search_depth: str = "basic"
) -> dict | None:
    """One Tavily search. None when Tavily fails, so the caller falls through."""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(
                "https://api.tavily.com/search",
                json={
                    "api_key": api_key,
                    "query": query,
                    "max_results": max_results,
                    "search_depth": search_depth,
                },
                headers={"User-Agent": "AgentOS/1.0"},
            )
            if resp.status_code == 429:
                return _quota_error("Tavily")
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:  # noqa: BLE001 - provider failure falls through
        logger.warning("web-search Tavily failed for %r: %s", query, exc)
        return None
    results = [
        {
            "title": item.get("title") or "",
            "url": item.get("url") or "",
            "snippet": item.get("content") or "",
        }
        for item in payload.get("results") or []
        if isinstance(item, dict)
    ]
    return {
        "ok": True,
        "data": {
            "query": query,
            "results": results[:max_results],
            "provider": "tavily",
        },
    }


async def _search_exa(query: str, max_results: int, api_key: str) -> dict | None:
    """One Exa search. None when Exa fails, so the caller falls through."""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(
                "https://api.exa.ai/search",
                json={
                    "query": query,
                    "numResults": max_results,
                    "type": "auto",
                },
                headers={
                    "x-api-key": api_key,
                    "Content-Type": "application/json",
                    "User-Agent": "AgentOS/1.0",
                },
            )
            if resp.status_code == 429:
                return _quota_error("Exa")
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:  # noqa: BLE001 - provider failure falls through
        logger.warning("web-search Exa failed for %r: %s", query, exc)
        return None
    results = [
        {
            "title": item.get("title") or "",
            "url": item.get("url") or "",
            "snippet": item.get("text") or "",
        }
        for item in payload.get("results") or []
        if isinstance(item, dict)
    ]
    return {
        "ok": True,
        "data": {
            "query": query,
            "results": results[:max_results],
            "provider": "exa",
        },
    }


async def _search_duckduckgo(query: str, max_results: int) -> dict:
    """DuckDuckGo instant-answer search, the no-key fallback."""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                "https://api.duckduckgo.com/",
                params={"q": query, "format": "json", "no_html": 1, "skip_disambig": 1},
                headers={"User-Agent": "AgentOS/1.0"},
            )
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:  # noqa: BLE001 - network failure is a retryable tool error
        logger.warning("web-search failed for %r: %s", query, exc)
        return {"ok": False, "error": f"web search failed: {exc}", "retryable": True}
    results: list[dict] = []
    abstract = (payload.get("AbstractText") or "").strip()
    if abstract:
        results.append({
            "title": payload.get("Heading") or query,
            "url": payload.get("AbstractURL") or "",
            "snippet": abstract,
        })
    for topic in payload.get("RelatedTopics") or []:
        if len(results) >= max_results:
            break
        if isinstance(topic, dict) and topic.get("Text"):
            results.append({
                "title": topic.get("Text", "")[:120],
                "url": topic.get("FirstURL") or "",
                "snippet": topic.get("Text") or "",
            })
    if not results:
        return {
            "ok": True,
            "data": {
                "query": query,
                "results": [],
                "provider": "duckduckgo",
                "note": "No instant-answer results for this query.",
            },
        }
    return {
        "ok": True,
        "data": {"query": query, "results": results[:max_results], "provider": "duckduckgo"},
    }


# ─── Web extract (read one page as text) ────────────────────────────
# The second half of multi-hop search: search finds the promising
# URLs, extract reads one, then the agent searches again with what it
# learned. Tavily Extract first, Exa Contents as the fallback; both
# fetch the page on the provider's side, so AgentOS itself never
# fetches an agent-chosen URL. No key for either provider is a clear
# config error naming both secrets, never a fake empty page.

_EXTRACT_MAX_CHARS = 20000
_EXTRACT_DEFAULT_CHARS = 8000


async def _web_extract(params: dict, ctx: dict | None = None) -> dict:
    """Fetch one page as text, with the source URL for citation."""
    url = str(params.get("url") or "").strip()
    if not url:
        return {"ok": False, "error": "web-extract needs a 'url' argument"}
    if not url.lower().startswith(("http://", "https://")):
        return {"ok": False, "error": f"web-extract url must start with http:// or https://, got '{url}'"}
    try:
        max_chars = int(params.get("max_chars") or _EXTRACT_DEFAULT_CHARS)
    except (TypeError, ValueError):
        max_chars = _EXTRACT_DEFAULT_CHARS
    max_chars = max(1, min(max_chars, _EXTRACT_MAX_CHARS))
    query = str(params.get("query") or "").strip()
    execution_id = (ctx or {}).get("execution_id")
    budget_error = _search_budget_error(execution_id)
    if budget_error is not None:
        return budget_error
    _count_search(execution_id)
    db = (ctx or {}).get("db")
    workspace_id = (ctx or {}).get("workspace_id")
    tavily_key = exa_key = None
    if db is not None and workspace_id:
        from app.services import secret_service

        tavily_key = await secret_service.get_secret_value_by_slug(
            db, workspace_id, "TAVILY_API_KEY"
        )
        exa_key = await secret_service.get_secret_value_by_slug(
            db, workspace_id, "EXA_API_KEY"
        )
    if not tavily_key and not exa_key:
        return {
            "ok": False,
            "error": (
                "web-extract needs a search key. Add one as the "
                "TAVILY_API_KEY or EXA_API_KEY secret on the Secrets page."
            ),
        }
    quota_error: dict | None = None
    if tavily_key:
        result = await _extract_tavily(url, query, max_chars, tavily_key)
        if result is not None:
            if result.get("ok"):
                return result
            if result.get("quota_exhausted"):
                quota_error = result
    if exa_key:
        result = await _extract_exa(url, max_chars, exa_key)
        if result is not None:
            if result.get("ok"):
                return result
            if result.get("quota_exhausted"):
                quota_error = result
    if quota_error is not None:
        return quota_error
    return {"ok": False, "error": "web extract failed, try again.", "retryable": True}


async def _extract_tavily(
    url: str, query: str, max_chars: int, api_key: str
) -> dict | None:
    """One Tavily extract. None when Tavily fails, so the caller falls through."""
    body: dict = {
        "api_key": api_key,
        "urls": [url],
        "extract_depth": "basic",
    }
    if query:
        body["query"] = query
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                "https://api.tavily.com/extract",
                json=body,
                headers={"User-Agent": "AgentOS/1.0"},
            )
            if resp.status_code == 429:
                return _quota_error("Tavily")
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:  # noqa: BLE001 - provider failure falls through
        logger.warning("web-extract Tavily failed for %r: %s", url, exc)
        return None
    items = payload.get("results") or []
    if not items or not isinstance(items[0], dict):
        return None
    text = str(items[0].get("raw_content") or "").strip()
    if not text:
        return None
    return {
        "ok": True,
        "data": {
            "url": url,
            "title": items[0].get("title") or "",
            "text": text[:max_chars],
            "provider": "tavily",
        },
    }


async def _extract_exa(url: str, max_chars: int, api_key: str) -> dict | None:
    """One Exa contents fetch. None when Exa fails, so the caller falls through."""
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                "https://api.exa.ai/contents",
                json={
                    "urls": [url],
                    "text": {"maxCharacters": max_chars},
                },
                headers={
                    "x-api-key": api_key,
                    "Content-Type": "application/json",
                    "User-Agent": "AgentOS/1.0",
                },
            )
            if resp.status_code == 429:
                return _quota_error("Exa")
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:  # noqa: BLE001 - provider failure falls through
        logger.warning("web-extract Exa failed for %r: %s", url, exc)
        return None
    items = payload.get("results") or []
    if not items or not isinstance(items[0], dict):
        return None
    text = str(items[0].get("text") or "").strip()
    if not text:
        return None
    return {
        "ok": True,
        "data": {
            "url": url,
            "title": items[0].get("title") or "",
            "text": text[:max_chars],
            "provider": "exa",
        },
    }


# ─── GitHub search ──────────────────────────────────────────────
# Public repositories and issues search need no token (60 requests an
# hour unauthenticated). Code search needs auth, so it reads the
# workspace GITHUB_TOKEN secret and fails with a clear message when
# there is none, instead of returning GitHub's 401. A token also
# lifts the rate limit for the other kinds, so it is used whenever
# the workspace has one.

_GITHUB_SEARCH_KINDS = {"repositories", "issues", "code"}


def _github_search_item(kind: str, item: dict) -> dict:
    if kind == "repositories":
        return {
            "name": item.get("full_name") or "",
            "url": item.get("html_url") or "",
            "description": item.get("description") or "",
            "stars": item.get("stargazers_count") or 0,
        }
    if kind == "issues":
        repo_url = item.get("repository_url") or ""
        parts = [p for p in repo_url.split("/") if p]
        return {
            "title": item.get("title") or "",
            "url": item.get("html_url") or "",
            "state": item.get("state") or "",
            "repository": "/".join(parts[-2:]) if len(parts) >= 2 else "",
        }
    repo = item.get("repository") or {}
    return {
        "name": item.get("name") or "",
        "path": item.get("path") or "",
        "repository": repo.get("full_name") or "",
        "url": item.get("html_url") or "",
    }


async def _github_search(params: dict, ctx: dict | None = None) -> dict:
    query = str(params.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "github-search needs a 'query' argument"}
    kind = str(params.get("kind") or "repositories").strip().lower()
    if kind not in _GITHUB_SEARCH_KINDS:
        return {
            "ok": False,
            "error": f"github-search kind must be one of repositories, issues, code, got '{kind}'",
        }
    try:
        max_results = int(params.get("max_results") or 5)
    except (TypeError, ValueError):
        max_results = 5
    max_results = max(1, min(max_results, 10))
    db = (ctx or {}).get("db")
    workspace_id = (ctx or {}).get("workspace_id")
    token = None
    if db is not None and workspace_id:
        from app.services import secret_service

        token = await secret_service.get_secret_value_by_slug(
            db, workspace_id, "GITHUB_TOKEN"
        )
    if kind == "code" and not token:
        return {
            "ok": False,
            "error": (
                "github-search code search needs a GitHub token. Add one as "
                "the GITHUB_TOKEN secret on the Secrets page."
            ),
        }
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "AgentOS/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                f"https://api.github.com/search/{kind}",
                params={"q": query, "per_page": max_results},
                headers=headers,
            )
            if resp.status_code == 403:
                return {
                    "ok": False,
                    "error": (
                        "GitHub search rate limit reached. Add a GITHUB_TOKEN "
                        "secret to raise it, or try again later."
                    ),
                }
            resp.raise_for_status()
            payload = resp.json()
    except httpx.HTTPStatusError as exc:
        return {"ok": False, "error": f"github search failed: HTTP {exc.response.status_code}"}
    except Exception as exc:  # noqa: BLE001 - network failure is a retryable tool error
        logger.warning("github-search failed for %r: %s", query, exc)
        return {"ok": False, "error": f"github search failed: {exc}", "retryable": True}
    items = [
        _github_search_item(kind, item)
        for item in payload.get("items") or []
        if isinstance(item, dict)
    ]
    return {
        "ok": True,
        "data": {
            "kind": kind,
            "total_count": payload.get("total_count", len(items)),
            "items": items[:max_results],
        },
    }


# ─── Write code ─────────────────────────────────────────────────
# Writes a file into the workspace as an artifact: downloadable,
# versioned, and readable from the Artifacts page. It never touches
# the host filesystem, and it never runs the code. Running code needs
# a sandbox service with its own account (E2B, Daytona), which is
# not wired up, so this tool only writes. A second write of the same
# filename creates a second artifact row; the returned artifact_id
# says which one it is.

_WRITE_CODE_MAX_BYTES = 200 * 1024

_CODE_CONTENT_TYPES = {
    ".py": "text/x-python",
    ".js": "text/javascript",
    ".ts": "text/typescript",
    ".json": "application/json",
    ".md": "text/markdown",
    ".html": "text/html",
    ".css": "text/css",
    ".sh": "text/x-sh",
    ".yaml": "text/yaml",
    ".yml": "text/yaml",
    ".txt": "text/plain",
}


async def _write_code(params: dict, ctx: dict | None = None) -> dict:
    filename = str(params.get("filename") or "").strip()
    content = params.get("content")
    if not filename:
        return {"ok": False, "error": "write-code needs a 'filename' argument"}
    if "/" in filename or "\\" in filename or ".." in filename:
        return {
            "ok": False,
            "error": "write-code filename must be a plain file name, no folders or ..",
        }
    if len(filename) > 128:
        return {"ok": False, "error": "write-code filename is too long (max 128 characters)"}
    if content is None or str(content) == "":
        return {"ok": False, "error": "write-code needs a 'content' argument"}
    data = str(content).encode("utf-8")
    if len(data) > _WRITE_CODE_MAX_BYTES:
        return {"ok": False, "error": "write-code content is too large (max 200 KB)"}
    db = (ctx or {}).get("db")
    workspace_id = (ctx or {}).get("workspace_id")
    if db is None or not workspace_id:
        return {"ok": False, "error": "write-code needs a workspace to write into"}
    language = str(params.get("language") or "").strip()
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    content_type = _CODE_CONTENT_TYPES.get(suffix, "text/plain")
    from app.schemas.artifact import ArtifactCreate
    from app.services import artifact_service

    try:
        artifact = await artifact_service.create_artifact(
            db,
            str(workspace_id),
            ArtifactCreate(
                name=filename,
                content_type=content_type,
                metadata={"language": language, "tool": "write-code"},
            ),
            data=data,
        )
    except Exception as exc:  # noqa: BLE001 - storage errors become tool errors
        return {"ok": False, "error": f"write-code failed: {exc}"}
    return {
        "ok": True,
        "data": {
            "artifact_id": str(artifact.get("id")),
            "filename": filename,
            "size_bytes": len(data),
            "content_type": content_type,
        },
    }


# ─── Demo workspace tools ─────────────────────────────────────────
# The demo seed binds these to its demo agents with workspace-suffixed
# slugs (search-knowledge-base-<ws id prefix> and friends), so they are
# resolved by base slug, not by exact match. They need the workspace
# database handle: search reads the seeded memory entries, order status
# reads the seeded demo orders. Called through run_tool the handle is
# always there; a direct call without one fails with a clear error
# instead of pretending to search nothing.

_STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "what", "how", "do",
    "does", "did", "i", "my", "me", "we", "you", "of", "for", "to",
    "in", "on", "and", "or", "with", "about", "can", "could", "please",
}

_WORD_RE = re.compile(r"[a-z0-9]+")


def _search_terms(query: str) -> list[str]:
    return [
        w for w in _WORD_RE.findall(query.lower())
        if len(w) > 2 and w not in _STOPWORDS
    ]


async def _search_knowledge_base(tool: dict, params: dict, db) -> dict:
    from app.services import memory_service

    query = str(params.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "search-knowledge-base needs a 'query' argument"}
    if db is None:
        return {
            "ok": False,
            "error": "search-knowledge-base needs the workspace database; call it through run_tool",
        }
    ws_id = str(tool.get("workspace_id") or "")
    entries = await memory_service.list_workspace_memory(db, ws_id, limit=50)
    terms = _search_terms(query)
    scored: list[tuple[int, dict]] = []
    for entry in entries:
        content = str(entry.get("content") or "")
        haystack = content.lower()
        topic = str((entry.get("entry_metadata") or {}).get("topic") or "")
        score = sum(1 for term in terms if term in haystack)
        if topic and any(term in topic.lower() for term in terms):
            score += 1
        if score > 0:
            scored.append((score, entry))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    try:
        max_results = int(params.get("max_results") or 5)
    except (TypeError, ValueError):
        max_results = 5
    max_results = max(1, min(max_results, 10))
    matches = [
        {
            "role": entry.get("role"),
            "content": entry.get("content"),
            "memory_type": entry.get("memory_type"),
            "topic": (entry.get("entry_metadata") or {}).get("topic"),
        }
        for _, entry in scored[:max_results]
    ]
    return {
        "ok": True,
        "data": {
            "query": query,
            "matches": matches,
            "note": "No matching entries in the demo knowledge base." if not matches else None,
        },
    }


async def _get_order_status(tool: dict, params: dict, db) -> dict:
    order_id = str(params.get("order_id") or "").strip()
    if not order_id:
        return {"ok": False, "error": "get-order-status needs an 'order_id' argument"}
    if db is None:
        return {
            "ok": False,
            "error": "get-order-status needs the workspace database; call it through run_tool",
        }
    ws_id = str(tool.get("workspace_id") or "")
    rows = [
        r for r in db.query(ORDERS, "workspace_id", ws_id)
        if str(r.get("order_id") or "").upper() == order_id.upper()
    ]
    if not rows:
        return {
            "ok": True,
            "data": {
                "order_id": order_id,
                "found": False,
                "note": f"No order with ID {order_id} in this workspace.",
            },
        }
    row = rows[0]
    return {
        "ok": True,
        "data": {
            "order_id": row.get("order_id"),
            "found": True,
            "status": row.get("status"),
            "items": row.get("items"),
            "total_usd": row.get("total_usd"),
            "tracking": row.get("tracking") or None,
        },
    }


async def _slack_notify(tool: dict, params: dict, db) -> dict:
    message = str(params.get("message") or "").strip()
    if not message:
        return {"ok": False, "error": "slack-notify needs a 'message' argument"}
    url = str(
        ((tool.get("parameters") or {}).get("webhook_url") or params.get("webhook_url") or "")
    ).strip()
    if not url:
        return {
            "ok": False,
            "error": "Slack Notify has no webhook URL configured. Set webhook_url on the tool to wire it up.",
        }
    channel = str(params.get("channel") or (tool.get("parameters") or {}).get("channel") or "")
    payload: dict = {"text": message}
    if channel:
        payload["channel"] = channel
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(url, json=payload)
    except Exception as exc:  # noqa: BLE001 - network failure is a retryable tool error
        logger.warning("slack-notify failed for %r: %s", url, exc)
        return {"ok": False, "error": f"Slack post failed: {exc}", "retryable": True}
    if resp.status_code >= 400:
        return {"ok": False, "error": f"Slack webhook answered {resp.status_code}"}
    return {
        "ok": True,
        "data": {"channel": channel, "status_code": resp.status_code, "message": message},
    }


# Workspace-seeded tools, keyed by base slug. The seed suffixes each
# slug with the workspace id prefix, so a row slug is base + "-<8 hex>".
_WORKSPACE_EXECUTORS = {
    "search-knowledge-base": _search_knowledge_base,
    "get-order-status": _get_order_status,
    "slack-notify": _slack_notify,
}


def _workspace_base_slug(slug: str) -> str | None:
    for base in _WORKSPACE_EXECUTORS:
        if slug == base or slug.startswith(base + "-"):
            return base
    return None


_BUILTIN_EXECUTORS = {
    "web-search": _web_search,
    "web-extract": _web_extract,
    "calculator": _calculator,
    "current-datetime": _current_datetime,
    "uuid-generator": _uuid_generator,
    "json-formatter": _json_formatter,
    "word-counter": _word_counter,
    "github-search": _github_search,
    "write-code": _write_code,
    "send-email": _send_email,
}


async def execute_builtin(
    tool: dict,
    params: dict | None = None,
    db=None,
    workspace_id: str | None = None,
    execution_id: str | None = None,
) -> dict:
    """Run a seeded builtin tool. Unknown slugs fail, never crash.

    ``db``/``workspace_id`` are the workspace the call runs in: the
    workspace-seeded tools read the seeded memory entries and demo
    orders from it, the search executors read provider keys from that
    workspace's Secrets, and the write executors store artifacts
    there. Public tools carry no workspace of their own, so callers
    pass the run's workspace. ``execution_id`` scopes the web search
    budget to one run; without it (a manual test click) no budget
    applies. Executors that need no context ignore ``ctx``.
    """
    slug = tool.get("slug") or ""
    executor = _BUILTIN_EXECUTORS.get(slug)
    if executor is not None:
        ctx = {"db": db, "workspace_id": workspace_id, "execution_id": execution_id}
        result = executor(params or {}, ctx)
        if hasattr(result, "__await__"):
            result = await result
        return result
    base = _workspace_base_slug(slug)
    if base is not None:
        return await _WORKSPACE_EXECUTORS[base](tool, params or {}, db)
    return {"ok": False, "error": f"Builtin tool '{slug}' has no executor"}
