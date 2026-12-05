"""Builtin tool executors.

The six seeded public tools (Web Search, Calculator, Current Date and
Time, UUID Generator, JSON Formatter, Word Counter) are offered to the
model but ``run_tool`` used to have no builtin branch, so every call
failed with "has no resolvable source URL". These executors run locally
in-process: no external credentials, no stored secrets, no network call
except Web Search, which uses the DuckDuckGo instant-answer API (no key).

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

logger = logging.getLogger(__name__)

# Collection holding the seeded demo orders the order-status tool reads.
ORDERS = "orders"

_BUILTIN_SLUGS = {
    "web-search",
    "calculator",
    "current-datetime",
    "uuid-generator",
    "json-formatter",
    "word-counter",
}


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


# ─── Web search (DuckDuckGo instant answer, no key) ────────────────


async def _web_search(params: dict, ctx: dict | None = None) -> dict:
    query = str(params.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "web-search needs a 'query' argument"}
    try:
        max_results = int(params.get("max_results") or 5)
    except (TypeError, ValueError):
        max_results = 5
    max_results = max(1, min(max_results, 10))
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
                "note": "No instant-answer results for this query.",
            },
        }
    return {"ok": True, "data": {"query": query, "results": results[:max_results]}}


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
    "calculator": _calculator,
    "current-datetime": _current_datetime,
    "uuid-generator": _uuid_generator,
    "json-formatter": _json_formatter,
    "word-counter": _word_counter,
}


async def execute_builtin(
    tool: dict,
    params: dict | None = None,
    db=None,
    workspace_id: str | None = None,
) -> dict:
    """Run a seeded builtin tool. Unknown slugs fail, never crash.

    ``db``/``workspace_id`` are the workspace the call runs in: the
    workspace-seeded tools read the seeded memory entries and demo
    orders from it, the search executors read provider keys from that
    workspace's Secrets, and the write executors store artifacts
    there. Public tools carry no workspace of their own, so callers
    pass the run's workspace. Executors that need no context ignore
    ``ctx``.
    """
    slug = tool.get("slug") or ""
    executor = _BUILTIN_EXECUTORS.get(slug)
    if executor is not None:
        ctx = {"db": db, "workspace_id": workspace_id}
        result = executor(params or {}, ctx)
        if hasattr(result, "__await__"):
            result = await result
        return result
    base = _workspace_base_slug(slug)
    if base is not None:
        return await _WORKSPACE_EXECUTORS[base](tool, params or {}, db)
    return {"ok": False, "error": f"Builtin tool '{slug}' has no executor"}
