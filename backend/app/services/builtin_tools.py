"""Builtin tool executors.

The six seeded public tools (Web Search, Calculator, Current Date and
Time, UUID Generator, JSON Formatter, Word Counter) are offered to the
model but ``run_tool`` used to have no builtin branch, so every call
failed with "has no resolvable source URL". These executors run locally
in-process: no external credentials, no stored secrets, no network call
except Web Search, which uses the DuckDuckGo instant-answer API (no key).

Every executor returns ``{"ok": True, "data": ...}`` or
``{"ok": False, "error": ...}`` so the runtime can retry transient
failures and report permanent ones the same way it does for HTTP tools.
"""

import ast
import json
import logging
import operator
import uuid
from datetime import datetime, timezone

import httpx

logger = logging.getLogger(__name__)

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


def _calculator(params: dict) -> dict:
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


def _current_datetime(params: dict) -> dict:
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


def _uuid_generator(params: dict) -> dict:
    try:
        count = int(params.get("count") or 1)
    except (TypeError, ValueError):
        return {"ok": False, "error": "'count' must be an integer"}
    if count < 1 or count > 100:
        return {"ok": False, "error": "'count' must be between 1 and 100"}
    return {"ok": True, "data": {"uuids": [str(uuid.uuid4()) for _ in range(count)]}}


# ─── JSON formatter ─────────────────────────────────────────────────


def _json_formatter(params: dict) -> dict:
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


def _word_counter(params: dict) -> dict:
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


async def _web_search(params: dict) -> dict:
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


_BUILTIN_EXECUTORS = {
    "web-search": _web_search,
    "calculator": _calculator,
    "current-datetime": _current_datetime,
    "uuid-generator": _uuid_generator,
    "json-formatter": _json_formatter,
    "word-counter": _word_counter,
}


async def execute_builtin(tool: dict, params: dict | None = None) -> dict:
    """Run a seeded builtin tool. Unknown slugs fail, never crash."""
    slug = tool.get("slug") or ""
    executor = _BUILTIN_EXECUTORS.get(slug)
    if executor is None:
        return {"ok": False, "error": f"Builtin tool '{slug}' has no executor"}
    result = executor(params or {})
    if hasattr(result, "__await__"):
        result = await result
    return result
