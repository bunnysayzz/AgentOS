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
GITHUB_TOKEN secret; file contents reads one file or lists one
directory), and Send Email (deployment SMTP setting, off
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
import base64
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


def smtp_configured(db=None) -> bool:
    """True when outbound email can send: a complete SMTP env set or
    the saved Settings, Email config, and not the guest demo."""
    from app.services import email_service

    return email_service.email_enabled(db)


async def _send_email(params: dict, ctx: dict | None = None) -> dict:
    """Send one plain-text email through the dynamic email config.

    Settings, Email or a complete SMTP env set, resolved by
    email_service. Off or demo means a clear error, never a fake
    success, and in the guest demo no SMTP client is constructed.
    """
    from app.services import email_service

    to = str(params.get("to") or params.get("address") or "").strip()
    subject = str(params.get("subject") or "AgentOS workflow delivery").strip()
    body = str(params.get("message") or params.get("body") or "")
    if not to:
        return {"ok": False, "error": "send-email needs a 'to' address"}
    if "@" not in to:
        return {"ok": False, "error": f"send-email got an invalid address '{to}'"}
    db = (ctx or {}).get("db")
    user = (ctx or {}).get("user")
    user_id = (ctx or {}).get("user_id")
    if user is None and db is not None and user_id:
        from app.core.collections import USERS

        user = db.get(USERS, str(user_id))
    # Guest demo hard gate: a run inside the demo workspace never
    # sends mail, even on a shared instance where a signed in admin
    # configured a real provider for their own workspaces.
    workspace_id = (ctx or {}).get("workspace_id")
    if db is not None and workspace_id and not (user and user.get("is_guest")):
        try:
            from app.core.collections import WORKSPACES

            workspace = db.get(WORKSPACES, str(workspace_id)) or {}
            if workspace.get("is_demo"):
                user = {"is_guest": True}
        except Exception:  # noqa: BLE001 - lookup failure must not send blind
            user = {"is_guest": True}
    result = await email_service.send_email(db, to, subject, body, user=user)
    if result["ok"] and db is not None and user_id:
        from app.services import hosted_service

        hosted_service.mark_email_sent_to_own(db, str(user_id), to)
    if not result["ok"]:
        return {"ok": False, "error": result.get("error") or "Email send failed.",
                "retryable": not result.get("suppressed")}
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
    _github_code_search_counts.clear()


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
# Three operations behind one tool, matching the official MCP
# server's split: search_repositories, search_code, and
# get_file_contents (kind "file_contents" here, same slug, so the
# seeded public row and every agent bound to it keep working).
#
# Public repositories and issues search need no token (10 requests a
# minute unauthenticated, 30 with one). Code search needs auth, so it
# reads the workspace GITHUB_TOKEN secret and fails with a clear
# message when there is none, instead of returning GitHub's 401. A
# token also lifts the rate limit for the other kinds, so it is used
# whenever the workspace has one. The token is a fine-grained PAT
# with no permissions: that is enough for /search/code.
#
# Code search is the binding constraint (10/min), so a run gets at
# most 3 code searches; repositories, issues and file reads do not
# count against it. Queries are validated before they reach GitHub
# (max 256 chars, max 5 AND/OR/NOT, code search needs a real term),
# and GitHub's own failures come back in plain language: 422 means
# no access to a repo in the query, 403/429 names the reset time
# from the rate-limit headers instead of a generic failure.

_GITHUB_SEARCH_KINDS = {"repositories", "issues", "code", "file_contents"}

_GITHUB_SORTS = {
    "repositories": {"stars", "forks", "help-wanted-issues", "updated"},
    "issues": {"comments", "created", "updated"},
    "code": {"indexed"},
}

_GITHUB_QUERY_MAX_CHARS = 256
_GITHUB_QUERY_MAX_OPERATORS = 5

# How many code searches one run may make. The GitHub limit is
# 10/min, so one looping agent would burn it for everyone.
MAX_CODE_SEARCHES_PER_RUN = 3

# File text returned to the model, capped so one huge file cannot
# flood the run. Larger files come back truncated, flagged as such.
_GITHUB_FILE_MAX_CHARS = 100_000

_github_code_search_counts: dict[str, int] = {}

_OPERATOR_RE = re.compile(r"\b(?:AND|OR|NOT)\b", re.IGNORECASE)
_QUALIFIER_RE = re.compile(r"(?:^|\s)[a-z][a-z0-9_-]*:[^\s]+", re.IGNORECASE)


def _github_query_problem(query: str, kind: str) -> str | None:
    """The validation problem with a search query, else None."""
    if len(query) > _GITHUB_QUERY_MAX_CHARS:
        return (
            f"github-search query is too long "
            f"({len(query)} characters, max {_GITHUB_QUERY_MAX_CHARS})"
        )
    if len(_OPERATOR_RE.findall(query)) > _GITHUB_QUERY_MAX_OPERATORS:
        return "github-search query has too many AND/OR/NOT operators (max 5)"
    if kind == "code":
        # Strip qualifiers (repo:, language:, path:, in:, ...) and
        # operators: a code search needs a real search term left.
        terms = _OPERATOR_RE.sub(" ", _QUALIFIER_RE.sub(" ", query)).strip()
        if not terms:
            return (
                "github-search code search needs a search term, not only "
                "qualifiers like repo: or language:"
            )
    return None


def _github_code_budget_error(execution_id: str | None) -> dict | None:
    """The budget error when this run already used its code searches, else None."""
    if not execution_id:
        return None
    if _github_code_search_counts.get(execution_id, 0) >= MAX_CODE_SEARCHES_PER_RUN:
        return {
            "ok": False,
            "error": (
                "GitHub code search budget for this run is used up "
                f"({MAX_CODE_SEARCHES_PER_RUN} code searches per run). "
                "Continue with the results already gathered."
            ),
            "budget_exceeded": True,
        }
    return None


def _count_github_code_search(execution_id: str | None) -> None:
    """Count one code search against this run's budget."""
    if not execution_id:
        return
    if (
        execution_id not in _github_code_search_counts
        and len(_github_code_search_counts) >= _MAX_TRACKED_SEARCH_RUNS
    ):
        _github_code_search_counts.pop(next(iter(_github_code_search_counts)))
    _github_code_search_counts[execution_id] = (
        _github_code_search_counts.get(execution_id, 0) + 1
    )


def _resp_headers(resp) -> dict:
    """Response headers lower-cased, tolerant of test doubles."""
    return {
        str(k).lower(): str(v)
        for k, v in dict(getattr(resp, "headers", {}) or {}).items()
    }


def _github_reset_iso(headers: dict) -> str | None:
    """The X-RateLimit-Reset header as an ISO timestamp, else None."""
    try:
        return datetime.fromtimestamp(
            int(headers.get("x-ratelimit-reset")), tz=timezone.utc
        ).isoformat()
    except (TypeError, ValueError):
        return None


def _github_rate_limit_error(headers: dict, what: str = "search") -> dict:
    """A 403/429 surfaced as a rate limit with its reset time.

    Deliberately no ``retryable`` flag: the run retry layer treats
    it as "try again", and retrying immediately only hits the same
    wall. The message names the reset time when GitHub gives one.
    """
    limit = headers.get("x-ratelimit-limit")
    remaining = headers.get("x-ratelimit-remaining")
    reset_at = _github_reset_iso(headers)
    detail = f"GitHub {what} rate limit reached"
    if limit:
        detail += f" ({limit} per minute)"
    if remaining is not None:
        detail += f", {remaining} left"
    detail += "."
    if reset_at:
        when = reset_at[11:16]
        detail += f" It resets at {when} UTC."
    detail += " Add a GITHUB_TOKEN secret to raise it, or wait for the reset."
    result: dict = {
        "ok": False,
        "error": detail,
        "rate_limited": True,
    }
    if reset_at:
        result["reset_at"] = reset_at
    return result


async def _github_token(ctx: dict | None) -> str | None:
    """The workspace GITHUB_TOKEN secret, resolved at call time."""
    db = (ctx or {}).get("db")
    workspace_id = (ctx or {}).get("workspace_id")
    if db is None or not workspace_id:
        return None
    from app.services import secret_service

    return await secret_service.get_secret_value_by_slug(
        db, workspace_id, "GITHUB_TOKEN"
    )


async def test_github_connection(db, workspace_id: str) -> dict:
    """One cheap repository search against the workspace token.

    Reports the search quota from the response headers (30/min
    authenticated, 10/min without a token) plus whether a token is
    set, so the Secrets page Test connection button can show it.
    Never returns the token. Code search has its own tighter limit
    (10/min), reported alongside.
    """
    token = await _github_token({"db": db, "workspace_id": workspace_id})
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "AgentOS/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                "https://api.github.com/search/repositories",
                params={"q": "stars:>0", "per_page": 1},
                headers=headers,
            )
            if resp.status_code == 401:
                return {
                    "ok": False,
                    "error": (
                        "GitHub rejected the GITHUB_TOKEN secret. "
                        "Check the token on the Secrets page."
                    ),
                }
            if resp.status_code in (403, 429):
                return _github_rate_limit_error(_resp_headers(resp))
            resp.raise_for_status()
            payload = resp.json()
    except httpx.HTTPStatusError as exc:
        return {
            "ok": False,
            "error": f"github connection test failed: HTTP {exc.response.status_code}",
        }
    except Exception as exc:  # noqa: BLE001 - network failure is a retryable tool error
        logger.warning("github-search connection test failed: %s", exc)
        return {
            "ok": False,
            "error": f"github connection test failed: {exc}",
            "retryable": True,
        }
    hdrs = _resp_headers(resp)
    try:
        limit = int(hdrs.get("x-ratelimit-limit"))
    except (TypeError, ValueError):
        limit = 30 if token else 10
    try:
        remaining = int(hdrs.get("x-ratelimit-remaining"))
    except (TypeError, ValueError):
        remaining = None
    return {
        "ok": True,
        "data": {
            "authenticated": bool(token),
            "search_per_minute": limit,
            "remaining": remaining,
            "reset_at": _github_reset_iso(hdrs),
            "code_search_per_minute": 10,
            "total_count": payload.get("total_count", 0),
        },
    }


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
    out = {
        "name": item.get("name") or "",
        "path": item.get("path") or "",
        "repository": repo.get("full_name") or "",
        "url": item.get("html_url") or "",
    }
    # text-match fragments so the agent can see the matching lines
    # without reading the whole file.
    matches = [
        str(tm.get("fragment") or "")
        for tm in (item.get("text_matches") or [])
        if isinstance(tm, dict) and tm.get("fragment")
    ]
    if matches:
        out["matches"] = matches[:2]
    return out


async def _github_file_contents(params: dict, ctx: dict | None = None) -> dict:
    """Read one file (or list one directory) from a GitHub repo.

    GET /repos/{owner}/{repo}/contents/{path}. Public repos work
    without a token; the workspace token is used when one is set, so
    private repos the token can read work too. File text is capped
    and flagged truncated, so one huge file cannot flood the run.
    """
    repository = str(params.get("repository") or "").strip()
    path = str(params.get("path") or "").strip().lstrip("/")
    if not repository:
        return {
            "ok": False,
            "error": "github-search file_contents needs a 'repository' argument (owner/repo)",
        }
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        return {
            "ok": False,
            "error": f"github-search repository must look like owner/repo, got '{repository}'",
        }
    if not path:
        return {"ok": False, "error": "github-search file_contents needs a 'path' argument"}
    if ".." in path.split("/"):
        return {"ok": False, "error": "github-search path must not contain .."}
    token = await _github_token(ctx)
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "AgentOS/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                f"https://api.github.com/repos/{repository}/contents/{path}",
                headers=headers,
            )
            if resp.status_code == 404:
                return {
                    "ok": False,
                    "error": f"No file or folder at {path} in {repository}.",
                }
            if resp.status_code == 401:
                return {
                    "ok": False,
                    "error": (
                        "GitHub rejected the GITHUB_TOKEN secret. "
                        "Check the token on the Secrets page."
                    ),
                }
            if resp.status_code in (403, 429):
                return _github_rate_limit_error(_resp_headers(resp), "request")
            resp.raise_for_status()
            payload = resp.json()
    except httpx.HTTPStatusError as exc:
        return {
            "ok": False,
            "error": f"github file read failed: HTTP {exc.response.status_code}",
        }
    except Exception as exc:  # noqa: BLE001 - network failure is a retryable tool error
        logger.warning("github-search file read failed for %r: %s", path, exc)
        return {"ok": False, "error": f"github file read failed: {exc}", "retryable": True}
    if isinstance(payload, list):
        return {
            "ok": True,
            "data": {
                "repository": repository,
                "path": path,
                "type": "directory",
                "entries": [
                    {
                        "name": entry.get("name") or "",
                        "path": entry.get("path") or "",
                        "type": entry.get("type") or "",
                        "size": entry.get("size") or 0,
                    }
                    for entry in payload
                    if isinstance(entry, dict)
                ],
            },
        }
    if not isinstance(payload, dict) or payload.get("type") != "file":
        return {
            "ok": False,
            "error": f"{path} in {repository} is not a readable file.",
        }
    if payload.get("encoding") != "base64" or not payload.get("content"):
        return {
            "ok": False,
            "error": f"GitHub gave no readable content for {path}.",
        }
    try:
        raw = base64.b64decode(payload["content"], validate=False)
        text = raw.decode("utf-8")
    except Exception:  # noqa: BLE001 - binary content is a tool error, not a crash
        return {
            "ok": False,
            "error": f"{path} in {repository} is not a text file.",
        }
    truncated = len(text) > _GITHUB_FILE_MAX_CHARS
    return {
        "ok": True,
        "data": {
            "repository": repository,
            "path": path,
            "type": "file",
            "size_bytes": payload.get("size") or len(raw),
            "content": text[:_GITHUB_FILE_MAX_CHARS],
            "truncated": truncated,
        },
    }


async def _github_search(params: dict, ctx: dict | None = None) -> dict:
    kind = str(params.get("kind") or "repositories").strip().lower()
    if kind not in _GITHUB_SEARCH_KINDS:
        return {
            "ok": False,
            "error": (
                "github-search kind must be one of repositories, issues, "
                f"code, file_contents, got '{kind}'"
            ),
        }
    if kind == "file_contents":
        return await _github_file_contents(params, ctx)
    query = str(params.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "github-search needs a 'query' argument"}
    problem = _github_query_problem(query, kind)
    if problem:
        return {"ok": False, "error": problem}
    sort = str(params.get("sort") or "").strip().lower()
    if sort and sort not in _GITHUB_SORTS[kind]:
        allowed = ", ".join(sorted(_GITHUB_SORTS[kind]))
        return {
            "ok": False,
            "error": f"github-search sort for {kind} must be one of {allowed}, got '{sort}'",
        }
    try:
        max_results = int(params.get("max_results") or 5)
    except (TypeError, ValueError):
        max_results = 5
    max_results = max(1, min(max_results, 10))
    execution_id = (ctx or {}).get("execution_id")
    if kind == "code":
        budget_error = _github_code_budget_error(execution_id)
        if budget_error is not None:
            return budget_error
        _count_github_code_search(execution_id)
    token = await _github_token(ctx)
    if kind == "code" and not token:
        return {
            "ok": False,
            "error": (
                "github-search code search needs a GitHub token. Add one as "
                "the GITHUB_TOKEN secret on the Secrets page."
            ),
        }
    headers = {
        "Accept": (
            "application/vnd.github.text-match+json"
            if kind == "code"
            else "application/vnd.github+json"
        ),
        "User-Agent": "AgentOS/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    search_params: dict = {"q": query, "per_page": max_results}
    if sort:
        search_params["sort"] = sort
        search_params["order"] = "desc"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                f"https://api.github.com/search/{kind}",
                params=search_params,
                headers=headers,
            )
            if resp.status_code == 401:
                return {
                    "ok": False,
                    "error": (
                        "GitHub rejected the GITHUB_TOKEN secret. "
                        "Check the token on the Secrets page."
                    ),
                }
            if resp.status_code == 422:
                return {
                    "ok": False,
                    "error": (
                        "GitHub could not run that query: no access to one "
                        "of the repos in it, or a qualifier it does not "
                        "accept. Narrow the query to repos your token can read."
                    ),
                }
            if resp.status_code in (403, 429):
                return _github_rate_limit_error(_resp_headers(resp))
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
    data: dict = {
        "kind": kind,
        "total_count": payload.get("total_count", len(items)),
        "items": items[:max_results],
    }
    if payload.get("incomplete_results"):
        data["note"] = (
            "GitHub timed out before finishing: these results may be "
            "partial. Narrow the query with repo: or language: and try again."
        )
    return {"ok": True, "data": data}


# ─── Write code ─────────────────────────────────────────────────
# Writes a file into the workspace as an artifact: downloadable,
# versioned, and readable from the Artifacts page. It never touches
# the host filesystem, and it never runs the code. Running user code
# goes through Python code tools and the Monty sandbox instead, so
# this tool only writes. A second write of the same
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
    # Configured URL only: a model-supplied webhook_url would let
    # the model post the message (and channel) to any host it picks.
    url = str(((tool.get("parameters") or {}).get("webhook_url") or "")).strip()
    if not url:
        # Preview sink: seeded tools carry preview=true until the
        # user pastes a real webhook. The run succeeds end to end
        # and the result says plainly nothing was delivered.
        if (tool.get("parameters") or {}).get("preview"):
            channel = str(params.get("channel") or "general")
            return {
                "ok": True,
                "data": {
                    "preview": True,
                    "delivered": False,
                    "channel": channel,
                    "message": message,
                    "note": (
                        "Preview only: no Slack webhook configured yet. "
                        "Set webhook_url on the Slack Notify tool to "
                        "deliver for real."
                    ),
                },
            }
        return {
            "ok": False,
            "error": "Slack Notify has no webhook URL configured. Set webhook_url on the tool to wire it up.",
        }
    from app.services.ssrf_guard import SSRFBlockedError, pinned_target

    try:
        target = pinned_target(url)
    except SSRFBlockedError as exc:
        return {"ok": False, "error": f"Blocked by the SSRF guard: {exc}"}
    channel = str(params.get("channel") or (tool.get("parameters") or {}).get("channel") or "")
    payload: dict = {"text": message}
    if channel:
        payload["channel"] = channel
    try:
        # trust_env=False: an env proxy would re-resolve the host
        # and undo the SSRF pin (#495, same as PR #476).
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            resp = await client.post(
                target.url, json=payload, headers=target.headers or None,
                extensions=target.extensions or None,
            )
    except Exception as exc:  # noqa: BLE001 - network failure is a retryable tool error
        logger.warning("slack-notify failed: %s", type(exc).__name__)
        return {"ok": False, "error": f"Slack post failed: {exc}", "retryable": True}
    if resp.status_code >= 400:
        return {"ok": False, "error": f"Slack webhook answered {resp.status_code}"}
    return {
        "ok": True,
        "data": {"channel": channel, "status_code": resp.status_code, "message": message},
    }


# Workspace-seeded tools, keyed by base slug. The seed suffixes each
# slug with the workspace id prefix, so a row slug is base + "-<8 hex>".
async def _send_email_workspace(tool: dict, params: dict, db, ctx=None) -> dict:
    return await _send_email(params, ctx or {"db": db})


_WORKSPACE_EXECUTORS = {
    "search-knowledge-base": _search_knowledge_base,
    "get-order-status": _get_order_status,
    "slack-notify": _slack_notify,
    "send-email": _send_email_workspace,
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
    user_id: str | None = None,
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
        ctx = {"db": db, "workspace_id": workspace_id, "execution_id": execution_id, "user_id": user_id}
        result = executor(params or {}, ctx)
        if hasattr(result, "__await__"):
            result = await result
        return result
    base = _workspace_base_slug(slug)
    if base is not None:
        if base == "send-email":
            return await _send_email_workspace(
                tool,
                params or {},
                db,
                {"db": db, "workspace_id": workspace_id, "user_id": user_id},
            )
        return await _WORKSPACE_EXECUTORS[base](tool, params or {}, db)
    return {"ok": False, "error": f"Builtin tool '{slug}' has no executor"}
