"""Agent runtime: one ReAct run loop behind the existing agent definition.

This is the missing verb the audit points at. Every surface that runs an
agent (standalone executions, workflow agent nodes, the external runs API,
demo chat) goes through :func:`run_agent` here, so an agent behaves the
same everywhere and every run lands in the same durable trace store.

The loop, copied from LangGraph ``create_react_agent`` and the OpenAI
Agents SDK ``Runner``:

- load the agent definition + session history + memory summaries at run start
- resolve tools fresh from the single registry at run start
- fail fast before the first model call when a bound tool is missing
- loop at most ``max_turns`` (default 10, agent config overridable, hard
  cap 25) calling the LLM with bound tools
- validate tool-call args against the tool JSON Schema before executing
- execute tools with a timeout, retrying transient errors (429/5xx)
  with per-tool retry config and exponential backoff, never retrying
  4xx auth errors, and a circuit breaker that fails fast after 3
  consecutive failures per tool
- stop with an error after 3 identical tool calls, never loop silently
- check the run budget (max steps, max tokens, max cost, max wall time)
  before every LLM call; the gateway reserves the estimated max cost
  of the next call against the run budget and the workspace hard limit
  (``mcp_service.route`` is the one enforcement point), and a refused
  call fails the run with a blocked guardrail step and zero spend
- run the input rail (prompt-injection + PII) before the first model
  call: a hit ends the run with zero model spend
- pause before a destructive tool executes, checkpoint the state, and
  resume only with an explicit approve/reject/edit decision
- scan tool results for injected instructions before they re-enter
  the reasoning loop, and validate the final answer against the
  agent's output schema with a retry budget
- checkpoint state to the run store after every step so a restart or a
  pause can resume instead of failing
- persist the run + trace + usage before returning

Tool loading lives here now (lifted out of ``execution_engine`` so there
is exactly one copy). ``execution_engine`` imports these helpers back.
"""

import asyncio
import copy
import json
import logging

try:
    import re2 as _re2
except ImportError:  # pragma: no cover - wheel missing on odd platforms
    _re2 = None
import re
import time
from datetime import datetime, timezone

from app.core import deployment
from app.core.db import AnyDB, now_iso
from app.core.enums import EventSeverity, LLMProvider
from app.schemas.mcp import ChatCompletionRequest, ChatMessage
from app.schemas.telemetry import TelemetryEventCreate
from app.services import (
    ab_testing,
    approval_service,
    guardrails,
    mcp_service,
    run_store,
    secret_service,
    telemetry_service,
)
from app.services.guardrails import BudgetExceededError, InputBlockedError

logger = logging.getLogger(__name__)


# ─── Semantic loop detection ────────────────────────────────────────
# Exact repeats and 3-cycles are caught in the loop below. Semantic
# loops rephrase instead: search("pricing plans"), search("plan
# pricing"), search("pricing for plans") make no progress while
# never repeating a byte. Token-set similarity on the same tool
# catches that without embeddings or a model call.

_LOOP_STOPWORDS = {
    "the", "a", "an", "for", "of", "to", "in", "on", "and", "or",
    "please", "me", "my", "is", "are", "what", "how",
}
SEMANTIC_LOOP_SIMILARITY = 0.8
SEMANTIC_LOOP_REPEATS = 3
SEMANTIC_LOOP_WINDOW = 12


def _call_tokens(args) -> set[str]:
    # Values only, never keys: every calculator call carries an
    # "expression" key, and key tokens would make unlike calls look
    # identical. Numbers count at any length for the same reason.
    values: list[str] = []

    def walk(value):
        if isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)
        elif value is not None:
            values.append(str(value))

    walk(args)
    text = " ".join(values).lower()
    return {
        t for t in re.findall(r"[a-z0-9]+", text)
        if t not in _LOOP_STOPWORDS and (len(t) > 1 or t.isdigit())
    }


def semantic_loop_check(history: list[tuple], fn_name: str, args: dict) -> str | None:
    """Return a stop reason when this call is a near-duplicate loop.

    ``history`` is the run's prior (tool, token-set, exact-key)
    calls. The new
    call counts as a repeat when its token set is at least 80%
    Jaccard-similar to a prior call to the same tool inside the
    recent window. Three such calls (this one included) stop the
    run: two similar searches can be legitimate refinement, three
    near-identical ones are churn. Exact repeats are excluded here;
    the exact counter owns those with its own message.
    """
    tokens = _call_tokens(args)
    if not tokens:
        return None
    exact = json.dumps(args, sort_keys=True, default=str)
    similar = 1
    for entry in history[-SEMANTIC_LOOP_WINDOW:]:
        prior_name, prior_tokens = entry[0], entry[1]
        prior_exact = entry[2] if len(entry) > 2 else None
        if prior_name != fn_name or not prior_tokens or prior_exact == exact:
            continue
        union = tokens | prior_tokens
        if union and len(tokens & prior_tokens) / len(union) >= SEMANTIC_LOOP_SIMILARITY:
            similar += 1
    if similar >= SEMANTIC_LOOP_REPEATS:
        return (
            f"stopped: '{fn_name}' was called {similar} times with "
            "near-identical arguments and no progress. Change the "
            "approach or answer with what you have."
        )
    return None


# ─── Run budgets (defaults; agent config overrides, hard caps win) ──

DEFAULT_MAX_TURNS = 10
HARD_MAX_TURNS = 25
DEFAULT_MAX_TOKENS_TOTAL = 50000
DEFAULT_MAX_WALL_SECONDS = 300
HARD_MAX_WALL_SECONDS = 900
MAX_REPEATED_TOOL_CALLS = 3
MAX_TOOL_CALLS_PER_TURN = 10
APPROVAL_TTL_HOURS = 24

# How much session history the model sees at run start.
SESSION_HISTORY_MESSAGES = 10


def _approval_expiry_iso() -> str:
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) + timedelta(hours=APPROVAL_TTL_HOURS)).isoformat()


def approval_expired(pending: dict | None) -> bool:
    if not pending or not pending.get("expires_at"):
        return False
    return str(pending["expires_at"]) <= now_iso()


class RunError(Exception):
    """A run failed for a reason the caller should report, not retry blindly."""


class ToolUnavailableError(RunError):
    """A bound tool was missing or had an invalid schema at run start."""


# ─── Tool resolution (single copy; execution_engine imports this) ───


async def load_agent_tools(db: AnyDB, agent: dict) -> list[dict]:
    """Resolve an agent's configured tools (active, not deleted).

    Every ref goes through the one resolver in
    ``services.tool_registry``: a stored id, a synthetic ``mcp:`` id,
    a slug, or a name all resolve the same way here as in a workflow
    node and over MCP. Enabled custom MCP servers in the workspace add
    their tools too: a server an admin enabled is available to every
    agent in that workspace, with schemas from the stored tools/list
    result. That is the default, but an agent that binds specific
    ``mcp:`` tool ids gets only those: a binding is a choice, not a
    hint, so a second enabled server's tools do not leak into the run.

    One dead MCP server never fails the run: its tools are skipped
    with a warning, and the rest still resolve (T-10). The only
    fail-fast case is an agent whose ``tool_ids`` explicitly bind a
    tool from the dead server: that agent asked for a tool that does
    not exist right now, and the run says so by name instead of
    answering without it.
    """
    from app.services import tool_registry

    workspace_id = str(agent.get("workspace_id") or "")
    registry_tools, unavailable = await tool_registry.list_registry_tools(
        db, workspace_id
    )
    mcp_tools = [
        t for t in registry_tools if str(t.get("id") or "").startswith("mcp:")
    ]
    bound_mcp_ids = {
        str(tool_id)
        for tool_id in agent.get("tool_ids") or []
        if str(tool_id).startswith("mcp:")
    }
    tools: list[dict] = []
    for tool_id in agent.get("tool_ids") or []:
        tool = await tool_registry.resolve_tool(
            db, workspace_id, str(tool_id), mcp_tools=mcp_tools
        )
        if tool is not None:
            tools.append(tool)
    mcp_off = (agent.get("config") or {}).get("mcp_tools_enabled") is False
    if bound_mcp_ids:
        sweep = [t for t in mcp_tools if str(t.get("id")) in bound_mcp_ids]
    elif mcp_off:
        # The user removed the last MCP tool (or a workflow node set an
        # explicit tool list): MCP stays off instead of sweeping every
        # enabled server back in.
        sweep = []
    else:
        sweep = mcp_tools
    seen = {str(t.get("id")) for t in tools}
    tools.extend(t for t in sweep if str(t.get("id")) not in seen)
    if unavailable:
        bound_dead = []
        for tool_id in agent.get("tool_ids") or []:
            for server in unavailable:
                if str(tool_id).startswith(f"mcp:{server['server_id']}:"):
                    bound_dead.append(server)
        if bound_dead:
            names = ", ".join(
                f"'{s['server_name']}' ({s['error']})" for s in bound_dead
            )
            raise ToolUnavailableError(
                f"tool from MCP server {names} is unavailable: the server "
                "is down or never listed tools. Fix the connection on the "
                "MCP page, or remove the tool from the agent."
            )
        for server in unavailable:
            logger.warning(
                "MCP server '%s' unavailable (%s); its tools are skipped for this run",
                server.get("server_name"), server.get("error"),
            )
    return tools


async def resolve_tool_secret_refs(db: AnyDB, tool: dict) -> dict:
    """Return a copy of a tool with {{secrets.NAME}} refs resolved.

    The stored tool keeps the placeholders, so the plaintext never leaves
    the backend in a stored or exported form; resolution happens here, at
    execution time only. A missing secret fails the call, not the run.
    """
    workspace_id = tool.get("workspace_id")
    resolved = copy.deepcopy(tool)
    source = resolved.get("source")
    if isinstance(source, str) and "{{secrets." in source:
        resolved["source"] = await secret_service.resolve_secret_refs(db, workspace_id, source)
    parameters = resolved.get("parameters") or {}
    url_template = parameters.get("url_template")
    if isinstance(url_template, str) and "{{secrets." in url_template:
        parameters["url_template"] = await secret_service.resolve_secret_refs(
            db, workspace_id, url_template
        )
    headers = parameters.get("headers")
    if isinstance(headers, dict):
        parameters["headers"] = await secret_service.resolve_secret_refs_in_dict(
            db, workspace_id, {str(k): v for k, v in headers.items()}
        )
    auth_config = resolved.get("auth_config") or {}
    if auth_config:
        resolved["auth_config"] = await secret_service.resolve_secret_refs_in_dict(
            db, workspace_id, auth_config
        )
    return resolved


def find_tool_by_name(tools: list[dict], name: str) -> dict | None:
    """Match a tool by slug, name, or id."""
    return next(
        (
            t for t in tools
            if (t.get("slug") or "") == name or (t.get("name") or "") == name or (t.get("id") or "") == name
        ),
        None,
    )


def tool_parameters(tool: dict) -> dict:
    """The tool's argument schema, in either stored shape.

    Some tools store ``schema_definition.parameters`` (the wrapped shape);
    the seeded builtin tools store the parameters object itself as
    ``schema_definition`` (type object + properties at the top level).
    Both mean the same thing, so accept both instead of silently
    dropping the real arguments.
    """
    schema = tool.get("schema_definition") or {}
    if not isinstance(schema, dict):
        return {}
    wrapped = schema.get("parameters")
    if isinstance(wrapped, dict):
        return wrapped
    if schema.get("type") == "object" and isinstance(schema.get("properties"), dict):
        return schema
    return {}


def tool_to_openai_schema(tool: dict) -> dict:
    """Convert a registered tool into an OpenAI function-calling schema.

    Uses the tool's argument schema when present; otherwise derives the
    real arguments from the ``{placeholder}`` fields in the URL template
    (never the implementation fields like ``method``/``url_template``).
    """
    parameters = tool_parameters(tool)
    if not isinstance(parameters, dict) or parameters.get("type") != "object":
        properties: dict = {}
        url_template = str((tool.get("parameters") or {}).get("url_template") or "")
        for placeholder in re.findall(r"\{(\w+)\}", url_template):
            properties.setdefault(
                placeholder,
                {"type": "string", "description": f"Parameter '{placeholder}'"},
            )
        if not properties:
            properties = {
                "input": {"type": "string", "description": "Input for the tool"}
            }
        parameters = {"type": "object", "properties": properties}

    return {
        "type": "function",
        "function": {
            "name": tool.get("slug") or tool["id"],
            "description": (tool.get("description") or f"Call the '{tool.get('name')}' tool")[:1024],
            "parameters": parameters,
        },
    }



def tool_use_instruction(tools: list[dict]) -> str | None:
    """A system-prompt line telling the model it has tools to use.

    The model only ever saw the tools as a ``tools`` array on the
    provider request: nothing in the prompt text said to use them.
    A bound agent runs its prompt template instead of its own system
    prompt, so when the template never mentions tools (the Launch
    Research Brief Template did not), the model answers from memory
    and never calls a tool: the Web Researcher ran twice with 0 tool
    calls on exactly this shape. State the tools by name here, at run
    start, so every tool-bound agent is told to use them whatever its
    template says. Returns None when the agent has no tools.
    """
    if not tools:
        return None
    lines = [
        "You have these tools available, use them when the task needs "
        "live data, external facts, or computation instead of answering "
        "from memory:",
    ]
    for tool in tools:
        name = tool.get("slug") or tool.get("name") or tool.get("id") or "tool"
        description = (tool.get("description") or "").strip()
        lines.append(f"- {name}" + (f": {description}" if description else ""))
    lines.append(
        "Call the tools first when they apply, then give your final "
        "answer from their results."
    )
    return "\n".join(lines)


# ─── Tool schema validation ─────────────────────────────────────────

# A tool author pattern is a real regex by design, so it cannot be
# escaped. Bound it instead: short pattern, no backreferences, no
# nested quantifiers (the classic catastrophic-backtracking shape),
# and only ever run it over a capped value.
_PATTERN_MAX_CHARS = 200
_PATTERN_VALUE_MAX_CHARS = 2000


def _pattern_is_safe(pattern: str) -> bool:
    """Plain scan, no regex over the author pattern itself.

    Rejects backreferences and a quantified group that itself
    contains a quantifier, e.g. (a+)+ or (a*)*.
    """
    if not 0 < len(pattern) <= _PATTERN_MAX_CHARS or "\\1" in pattern:
        return False
    depth = 0
    group_has_quantifier: list[bool] = []
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "[":
            end = pattern.find("]", i + 1)
            i = len(pattern) if end == -1 else end + 1
            continue
        if ch == "(":
            depth += 1
            group_has_quantifier.append(False)
        elif ch == ")":
            had = group_has_quantifier.pop() if group_has_quantifier else False
            depth = max(0, depth - 1)
            nxt = pattern[i + 1] if i + 1 < len(pattern) else ""
            if had and nxt in "+*{":
                return False
        elif ch in "+*" and depth:
            group_has_quantifier[-1] = True
        i += 1
    return True


def _schema_prop_problems(name: str, prop: dict) -> list[str]:
    """Structural checks beyond the type name, at registration time.

    A schema that contradicts itself (minimum above maximum, an
    uncompilable pattern, an enum of the wrong type) would otherwise
    fail every call at run time with no hint that the schema is the
    bug. Only declared keywords are checked, so old schemas keep
    passing exactly as before.
    """
    problems: list[str] = []
    ptype = prop.get("type")
    enum = prop.get("enum")
    if enum is not None:
        if not isinstance(enum, list) or not enum:
            problems.append(f"parameter '{name}' enum must be a non-empty list")
        elif ptype in _JSON_TYPES and not all(
            isinstance(v, _JSON_TYPES[ptype]) and not (ptype in ("integer", "number") and isinstance(v, bool))
            for v in enum
        ):
            problems.append(f"parameter '{name}' enum values must all be {ptype}")
    if "default" in prop and prop["default"] is not None and ptype in _JSON_TYPES:
        value = prop["default"]
        if not isinstance(value, _JSON_TYPES[ptype]) or (
            ptype in ("integer", "number") and isinstance(value, bool)
        ):
            problems.append(f"parameter '{name}' default must be {ptype}")
        elif enum and value not in enum:
            problems.append(f"parameter '{name}' default is not one of its enum values")
    if ptype in ("integer", "number"):
        lo, hi = prop.get("minimum"), prop.get("maximum")
        for key, bound in (("minimum", lo), ("maximum", hi)):
            if bound is not None and (not isinstance(bound, (int, float)) or isinstance(bound, bool)):
                problems.append(f"parameter '{name}' {key} must be a number")
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and lo > hi:
            problems.append(f"parameter '{name}' minimum is above its maximum")
    if ptype == "string":
        for key in ("minLength", "maxLength"):
            bound = prop.get(key)
            if bound is not None and (not isinstance(bound, int) or isinstance(bound, bool) or bound < 0):
                problems.append(f"parameter '{name}' {key} must be a non-negative integer")
        if isinstance(prop.get("minLength"), int) and isinstance(prop.get("maxLength"), int) \
                and prop["minLength"] > prop["maxLength"]:
            problems.append(f"parameter '{name}' minLength is above its maxLength")
        pattern = prop.get("pattern")
        if pattern is not None:
            if not isinstance(pattern, str):
                problems.append(f"parameter '{name}' pattern must be a string")
            else:
                if not _pattern_is_safe(pattern):
                    problems.append(
                        f"parameter '{name}' pattern is too complex "
                        "(keep it under 200 characters, no nested quantifiers)"
                    )
                else:
                    try:
                        re.compile(pattern)
                    except re.error:
                        problems.append(f"parameter '{name}' pattern does not compile")
    if ptype == "array" and "items" in prop and not isinstance(prop["items"], dict):
        problems.append(f"parameter '{name}' items must be an object with a type")
    if ptype == "object" and "properties" in prop and not isinstance(prop["properties"], dict):
        problems.append(f"parameter '{name}' properties must be an object")
    return problems


def validate_tool_schema(tool: dict) -> list[str]:
    """Check a tool's argument schema. Returns a list of problems (empty = ok).

    Runs at registration time (tool create/update) and again at run start,
    so a bad schema is refused early instead of failing mid-run when the
    model tries to call the tool.
    """
    problems: list[str] = []
    schema = tool.get("schema_definition") or {}
    if not isinstance(schema, dict):
        return ["schema_definition must be an object"]
    if not schema:
        return problems
    parameters = tool_parameters(tool)
    if not parameters:
        # No argument schema stored: the model-facing schema is derived
        # from the URL template at run time, so there is nothing to
        # validate here.
        return problems
    if parameters.get("type") != "object":
        problems.append("tool parameters.type must be 'object'")
    properties = parameters.get("properties") or {}
    if not isinstance(properties, dict):
        problems.append("tool parameters.properties must be an object")
        return problems
    for name, prop in properties.items():
        if not isinstance(prop, dict):
            problems.append(f"parameter '{name}' must be an object with a type")
            continue
        if prop.get("type") not in (
            "string", "integer", "number", "boolean", "object", "array", "null",
        ):
            problems.append(f"parameter '{name}' has unknown type {prop.get('type')!r}")
            continue
        problems.extend(_schema_prop_problems(name, prop))
    addl = parameters.get("additionalProperties")
    if addl is not None and not isinstance(addl, (bool, dict)):
        problems.append("tool parameters.additionalProperties must be a boolean or an object")
    required = parameters.get("required") or []
    if not isinstance(required, list) or not all(isinstance(r, str) for r in required):
        problems.append("tool parameters.required must be a list of strings")
    else:
        for name in required:
            if name not in properties:
                problems.append(f"required parameter '{name}' is not in properties")
    return problems


_JSON_TYPES = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "object": dict,
    "array": list,
}


def validate_tool_args(tool: dict, args: dict) -> list[str]:
    """Validate model-supplied tool args against the tool JSON Schema.

    Returns a list of problems (empty = ok). Runs before the tool
    executes, so a bad call fails fast with a clear error instead of
    hitting the outside world with garbage.
    """
    problems: list[str] = []
    if not isinstance(args, dict):
        return ["tool arguments must be a JSON object"]
    parameters = tool_parameters(tool)
    if not isinstance(parameters, dict) or parameters.get("type") != "object":
        return problems
    properties = parameters.get("properties") or {}
    for name in parameters.get("required") or []:
        if name not in args or args[name] is None:
            problems.append(f"missing required argument: '{name}'")
    for name, value in args.items():
        prop = properties.get(name)
        if prop is None:
            if parameters.get("additionalProperties") is False:
                problems.append(f"unknown argument: '{name}'")
            continue
        expected = prop.get("type")
        if expected is None or value is None:
            continue
        want = _JSON_TYPES.get(expected)
        if want is None:
            continue
        if expected == "integer" and isinstance(value, bool):
            problems.append(f"argument '{name}' must be an integer")
        elif expected == "number" and isinstance(value, bool):
            problems.append(f"argument '{name}' must be a number")
        elif not isinstance(value, want):
            problems.append(f"argument '{name}' must be {expected}")
        enum = prop.get("enum")
        if enum and value not in enum:
            problems.append(f"argument '{name}' must be one of {enum}")
        if expected in ("integer", "number") and isinstance(value, (int, float)) and not isinstance(value, bool):
            if isinstance(prop.get("minimum"), (int, float)) and value < prop["minimum"]:
                problems.append(f"argument '{name}' must be at least {prop['minimum']}")
            if isinstance(prop.get("maximum"), (int, float)) and value > prop["maximum"]:
                problems.append(f"argument '{name}' must be at most {prop['maximum']}")
        if expected == "string" and isinstance(value, str):
            if isinstance(prop.get("minLength"), int) and len(value) < prop["minLength"]:
                problems.append(f"argument '{name}' must be at least {prop['minLength']} characters")
            if isinstance(prop.get("maxLength"), int) and len(value) > prop["maxLength"]:
                problems.append(f"argument '{name}' must be at most {prop['maxLength']} characters")
            pattern = prop.get("pattern")
            if (
                isinstance(pattern, str)
                and _pattern_is_safe(pattern)
                # Allowlist shape only: anchors, classes, escapes,
                # groups, alternation and bounded quantifiers. No
                # lookaround, backreference or lazy tricks reach re.
                and re.fullmatch(r"[A-Za-z0-9 _\-\^$.*+?()\[\]{}|,:/@#%~=<>!&'\"\\]+", pattern)
                and len(value) <= _PATTERN_VALUE_MAX_CHARS
            ):
                # Author pattern is a regex by design (JSON Schema
                # pattern), so it runs on RE2: linear time, no
                # backtracking, whatever pattern and value meet.
                # _pattern_is_safe already bounded the shape and the
                # value is capped above. Without the wheel the check
                # is skipped rather than falling back to re.
                if _re2 is not None:
                    try:
                        if not _re2.search(pattern, value):
                            problems.append(
                                f"argument '{name}' must match pattern {pattern}"
                            )
                    except Exception:
                        pass  # broken schema is a registration problem
        if expected == "array" and isinstance(value, list):
            items = prop.get("items") or {}
            item_type = items.get("type") if isinstance(items, dict) else None
            want_item = _JSON_TYPES.get(item_type or "")
            if want_item and any(
                not isinstance(v, want_item) or (item_type in ("integer", "number") and isinstance(v, bool))
                for v in value
            ):
                problems.append(f"argument '{name}' items must all be {item_type}")
        if expected == "object" and isinstance(value, dict):
            nested_required = prop.get("required") or []
            for sub in nested_required:
                if sub not in value or value[sub] is None:
                    problems.append(f"argument '{name}.{sub}' is required")
    return problems


# ─── Run budgets ────────────────────────────────────────────────────


def resolve_budget(agent: dict, overrides: dict | None = None) -> dict:
    """Run budget from the agent config, with overrides, capped hard."""
    config = dict(agent.get("config") or {})
    if overrides:
        config.update({k: v for k, v in overrides.items() if v is not None})
    try:
        max_turns = int(config.get("max_turns") or config.get("max_tool_iterations") or DEFAULT_MAX_TURNS)
    except (TypeError, ValueError):
        max_turns = DEFAULT_MAX_TURNS
    max_turns = max(1, min(max_turns, HARD_MAX_TURNS))
    try:
        max_tokens = int(config.get("max_tokens_total") or DEFAULT_MAX_TOKENS_TOTAL)
    except (TypeError, ValueError):
        max_tokens = DEFAULT_MAX_TOKENS_TOTAL
    max_tokens = max(1, max_tokens)
    max_cost = config.get("max_cost_usd")
    try:
        max_cost = float(max_cost) if max_cost is not None else None
    except (TypeError, ValueError):
        max_cost = None
    try:
        max_wall = int(config.get("timeout_seconds") or config.get("max_wall_seconds") or DEFAULT_MAX_WALL_SECONDS)
    except (TypeError, ValueError):
        max_wall = DEFAULT_MAX_WALL_SECONDS
    max_wall = max(1, min(max_wall, HARD_MAX_WALL_SECONDS))
    # Step budget: one model turn costs a model step plus one tool step
    # per tool call, so twice the turn count covers the single loop.
    # A caller whose tool calls legitimately add extra trace steps per
    # turn (the supervisor records a handoff step per delegation) can
    # raise it with a max_steps override instead of raising max_turns.
    try:
        max_steps = int(config.get("max_steps") or max_turns * 2)
    except (TypeError, ValueError):
        max_steps = max_turns * 2
    max_steps = max(1, max_steps)
    return {
        "max_turns": max_turns,
        "max_tokens_total": max_tokens,
        "max_cost_usd": max_cost,
        "max_wall_seconds": max_wall,
        "max_steps": max_steps,
    }


def _check_budget(budget: dict, run: dict, started_mono: float) -> None:
    """Raise BudgetExceededError when any budget is already spent.

    The check reads the parent total, own spend plus child spend: a
    supervisor or orchestrator parent with N members could otherwise
    spend N times the cap while each child stayed under its own.
    """
    max_steps = budget.get("max_steps") or budget["max_turns"] * 2
    if (run.get("step_count") or 0) >= max_steps:
        raise BudgetExceededError("run hit the max step budget")
    total_tokens = (run.get("total_tokens") or 0) + (run.get("child_tokens") or 0)
    if total_tokens >= budget["max_tokens_total"]:
        raise BudgetExceededError(
            f"run hit the max token budget ({budget['max_tokens_total']} tokens)"
        )
    total_cost = (run.get("cost_usd") or 0.0) + (run.get("child_cost_usd") or 0.0)
    if budget["max_cost_usd"] is not None and total_cost >= budget["max_cost_usd"]:
        raise BudgetExceededError(
            f"run hit the max cost budget (${budget['max_cost_usd']})"
        )
    max_wall = budget.get("max_wall_seconds")
    if max_wall is not None and time.monotonic() - started_mono >= max_wall:
        raise BudgetExceededError(
            f"run hit the max wall time ({max_wall}s)"
        )



def resolve_envelope(agent: dict) -> dict:
    """Budget envelope config: graceful landing instead of a hard kill.

    Opt-in per agent (config.budget_envelope). At ``downgrade_at_pct``
    of the run cap, remaining turns switch to the fallback model. At
    the cap, ``partial_at_cap`` returns the work already done as a
    partial result with a next action, instead of failing the run
    and throwing the work away.
    """
    raw = (agent.get("config") or {}).get("budget_envelope") or {}
    if not isinstance(raw, dict):
        raw = {}
    try:
        pct = float(raw.get("downgrade_at_pct") or 80)
    except (TypeError, ValueError):
        pct = 80.0
    return {
        "enabled": bool(raw.get("enabled")),
        "downgrade_at_pct": max(1.0, min(99.0, pct)),
        "fallback_model": raw.get("fallback_model") or None,
        "fallback_provider": raw.get("fallback_provider") or None,
        "partial_at_cap": bool(raw.get("partial_at_cap", True)),
    }


def _budget_fraction(budget: dict, run: dict) -> float:
    """How much of the tightest run cap is spent, 0..1+."""
    fractions = []
    total_tokens = (run.get("total_tokens") or 0) + (run.get("child_tokens") or 0)
    if budget.get("max_tokens_total"):
        fractions.append(total_tokens / budget["max_tokens_total"])
    total_cost = (run.get("cost_usd") or 0.0) + (run.get("child_cost_usd") or 0.0)
    if budget.get("max_cost_usd"):
        fractions.append(total_cost / budget["max_cost_usd"])
    return max(fractions) if fractions else 0.0


def context_breakdown(messages, tool_schemas, prompt_tokens_reported=None) -> dict:
    """Estimated context tokens by category for one model call.

    Estimate is chars/4 per message, labelled as an estimate in the
    UI and reconciled against the provider-reported prompt tokens
    stored beside it. The point is the split: system vs tool
    schemas vs history vs tool results vs retrieval/memory, so a
    bloated category is visible before it rots the answer.
    """
    import json as _json
    import math as _math

    def est(text) -> int:
        return _math.ceil(len(str(text or "")) / 4)

    parts = {"system": 0, "tools": 0, "history": 0, "tool_results": 0, "retrieval": 0}
    for message in messages or []:
        role = getattr(message, "role", None)
        if role is None and isinstance(message, dict):
            role = message.get("role")
        content = getattr(message, "content", None)
        if content is None and isinstance(message, dict):
            content = message.get("content")
        text = str(content or "")
        if role == "tool":
            parts["tool_results"] += est(text)
        elif role == "system" and (
            text.startswith("Answer using the numbered workspace sources")
            or text.startswith("Workspace knowledge was searched")
            or text.startswith("Remembered context from earlier")
        ):
            parts["retrieval"] += est(text)
        elif role == "system":
            parts["system"] += est(text)
        else:
            parts["history"] += est(text)
    if tool_schemas:
        parts["tools"] = est(_json.dumps(tool_schemas, default=str))
    parts["total_estimated"] = sum(parts.values())
    parts["prompt_tokens_reported"] = prompt_tokens_reported
    return parts


# ─── Model call ─────────────────────────────────────────────────────


def _preferred_provider(agent: dict):
    """The agent's declared provider, or None when it names none.

    No invented default here: a missing provider falls through to the
    instance default provider in the gateway's provider chain
    (``mcp_service._resolve_provider_chain`` reads the
    ``default_provider`` setting, the one place it is read). An unknown
    slug also reads as none, same as before.
    """
    provider = agent.get("model_provider")
    if not provider:
        return None
    try:
        return LLMProvider(provider)
    except ValueError:
        return None


async def _call_model(
    db: AnyDB,
    agent: dict,
    messages: list[ChatMessage],
    tool_schemas: list[dict] | None,
    execution_id: str | None,
    api_key_override: str | None = None,
    user_id: str | None = None,
    run: dict | None = None,
    eval_run_id: str | None = None,
    budget: dict | None = None,
    ab_variant_id: str | None = None,
    on_delta=None,
) -> dict:
    """One LLM call with tools when bound, plain completion otherwise.

    ``on_delta`` forwards provider text chunks as they arrive (#462);
    the returned dict is the same either way.

    Returns a raw-style dict: {provider, model, message, usage, cost_usd}.
    The tool-free path keeps using ``route_chat_completion`` (same call
    the engine always made); the tool path uses ``route_chat_completion_raw``
    so tool calls come back. ``run`` is the owning run row: passing it
    tells the gateway the call already has a run, so it records only
    the ledger row instead of creating a second run for the same call.
    ``budget`` is the loop's resolved run budget: the gateway enforces
    it (the one reservation point), the loop never reserves itself.
    ``ab_variant_id`` is the variant this run serves (resolved once at
    run start): the gateway records it on the ledger row instead of
    picking a second variant, so a run never flips mid-run.
    """
    preferred = _preferred_provider(agent)
    request = ChatCompletionRequest(
        model=agent.get("model_name") or deployment.resolve_default_model(db),
        messages=messages,
        temperature=agent.get("temperature"),
        max_tokens=agent.get("max_tokens"),
    )
    # api_key_override is only passed when set: gateway stand-ins in
    # tests (and older callers) do not accept the kwarg, and None means
    # "use the stored key" anyway.
    extra: dict = {}
    if api_key_override is not None:
        extra["api_key_override"] = api_key_override
    # Same rule for eval_run_id: only pass it when the run is an eval
    # case, so non-eval callers and their stand-ins see no new kwarg.
    if eval_run_id is not None:
        extra["eval_run_id"] = eval_run_id
    # Same rule for budget: only pass it when the run actually has a
    # max cost cap. The gateway reads the workspace limits itself, so
    # a budget without a run cap changes nothing, and gateway
    # stand-ins in tests (and older callers) do not accept the kwarg.
    if budget is not None and budget.get("max_cost_usd") is not None:
        extra["budget"] = budget
    # Same rule for the served variant: only pass it when this run
    # serves one, so non-A/B callers and their stand-ins see no new
    # kwarg.
    if ab_variant_id is not None:
        extra["ab_variant_id"] = ab_variant_id
    # Same rule for on_delta: only passed when the caller wants live
    # chunks. A gateway stand-in that ignores it streams nothing, and
    # the loop falls back to one delta with the full content.
    if on_delta is not None:
        extra["on_delta"] = on_delta
    if tool_schemas:
        return await mcp_service.route_chat_completion_raw(
            db,
            request,
            workspace_id=agent.get("workspace_id"),
            agent_id=agent["id"],
            execution_id=execution_id,
            preferred_provider=preferred,
            tools=tool_schemas,
            user_id=user_id,
            run=run,
            **extra,
        )
    response = await mcp_service.route_chat_completion(
        db,
        request,
        workspace_id=agent.get("workspace_id"),
        agent_id=agent["id"],
        execution_id=execution_id,
        preferred_provider=preferred,
        user_id=user_id,
        run=run,
        **extra,
    )
    return {
        "provider": response.provider.value,
        "model": response.model,
        "message": {
            "role": "assistant",
            "content": response.choices[0]["message"]["content"] if response.choices else "",
            "tool_calls": [],
        },
        "usage": {
            "prompt_tokens": response.usage.get("prompt_tokens", 0),
            "completion_tokens": response.usage.get("completion_tokens", 0),
            "total_tokens": response.usage.get("total_tokens", 0),
        },
        "cost_usd": response.cost_usd,
    }


# ─── Session history + memory ───────────────────────────────────────


def _memory_mode(agent: dict) -> str:
    """The agent's memory mode from its config (the UI writes it there).

    Modes are the ones the agent form offers: ``off`` (each chat starts
    fresh), ``session`` (remembered within one chat session), ``workspace``
    (shared across sessions in this workspace). Anything unrecognised, or
    no config at all (agents created before the setting existed), behaves
    like ``session`` so existing agents keep the memory they already had.
    """
    config = agent.get("config") or {}
    mode = str(config.get("memory_mode") or "session").strip().lower()
    return mode if mode in ("off", "session", "workspace") else "session"


async def _load_history(db: AnyDB, agent: dict, session_id: str, mode: str = "session") -> list[ChatMessage]:
    """Session history + memory summaries for the run start.

    Conversation entries become history messages (last 10, oldest
    first); non-conversation entries (summaries) become one system
    context block so the model sees what was remembered without the
    full transcript. In ``workspace`` mode the entries come from every
    session of this agent in the workspace instead of just this session.
    A missing memory store never fails the run. A workflow agent node
    can narrow the window with config.memory_max_turns (1-50) and drop
    the summaries with config.memory_use_summaries=false (C3 sub-slot).
    """
    history: list[ChatMessage] = []
    config = agent.get("config") or {}
    max_turns = config.get("memory_max_turns")
    if not isinstance(max_turns, int) or isinstance(max_turns, bool):
        max_turns = SESSION_HISTORY_MESSAGES
    else:
        max_turns = max(1, min(50, max_turns))
    use_summaries = config.get("memory_use_summaries")
    if not isinstance(use_summaries, bool):
        use_summaries = True
    try:
        from app.services import memory_service

        if mode == "workspace":
            entries, _total = await memory_service.list_agent_memory(
                db, str(agent["id"]), page=1, page_size=50
            )
            entries = sorted(entries, key=lambda r: r.get("created_at") or "")
        else:
            entries = await memory_service.list_session_memory(db, session_id, agent_id=str(agent["id"]), limit=50)
    except Exception as exc:  # noqa: BLE001 - memory is best-effort at run start
        logger.warning("session history unavailable for run: %s", exc)
        return history
    summaries = [e for e in entries if (e.get("memory_type") or "conversation") != "conversation"]
    if use_summaries and summaries:
        joined = "\n".join(str(e.get("content") or "") for e in summaries[-3:])
        history.append(ChatMessage(
            role="system",
            content=f"Remembered context from earlier in this session:\n{joined}",
        ))
    convo = [e for e in entries if (e.get("memory_type") or "conversation") == "conversation"]
    for entry in convo[-max_turns:]:
        role = entry.get("role") or "user"
        if role not in ("user", "assistant"):
            continue
        history.append(ChatMessage(role=role, content=str(entry.get("content") or "")))
    return history


async def _store_turn(db: AnyDB, agent: dict, session_id: str, input_text: str, output: str) -> None:
    """Store the turn as session memory so the next run sees it."""
    try:
        from app.schemas.memory import MemoryEntryCreate
        from app.services import memory_service

        await memory_service.create_entry(
            db,
            MemoryEntryCreate(role="user", content=input_text, memory_type="conversation", session_id=session_id),
            workspace_id=agent.get("workspace_id"),
            agent_id=str(agent["id"]),
        )
        await memory_service.create_entry(
            db,
            MemoryEntryCreate(role="assistant", content=output, memory_type="conversation", session_id=session_id),
            workspace_id=agent.get("workspace_id"),
            agent_id=str(agent["id"]),
        )
    except Exception as exc:  # noqa: BLE001 - memory write failure never fails a run
        logger.warning("storing run turn in memory failed: %s", exc)


# ─── Telemetry ──────────────────────────────────────────────────────


async def _record_run_telemetry(
    db: AnyDB, run: dict, agent: dict, status: str, error_message: str | None
) -> None:
    """One telemetry event per run outcome, best-effort. Never raises.

    Runs tied to an agent execution keep the existing event names
    (``agent_execution_completed`` / ``agent_execution_failed``) so the
    execution telemetry tests and the dashboard counts keep working;
    standalone runs (runs API, demo chat) record ``agent_run_*``.
    Every parked state gets its own event too (paused, cancelled,
    awaiting_approval), so a run that parks shows up in telemetry
    instead of vanishing until it resumes. A run that parks and later
    resumes records a second event for its final outcome; the two are
    told apart by the event name.

    The event cost is the parent total, own spend plus child spend:
    a sequential or parallel orchestrator parent used to show $0.00
    while its members spent real money. ``includes_child_spend`` marks
    events that already contain their children's spend, so the
    telemetry cost sum can skip those children instead of counting
    the same money twice, and ``parent_run_id`` links a member event
    back to the parent that covers it.
    """
    try:
        suffix = {
            "completed": "completed",
            "failed": "failed",
            "cancelled": "cancelled",
            "paused": "paused",
            "awaiting_approval": "awaiting_approval",
        }.get(status, "failed")
        if run.get("execution_id"):
            name = f"agent_execution_{suffix}"
        else:
            name = f"agent_run_{suffix}"
        severity = EventSeverity.ERROR if status == "failed" else EventSeverity.INFO
        child_cost = run.get("child_cost_usd") or 0.0
        child_tokens = run.get("child_tokens") or 0
        await telemetry_service.create_event(
            db,
            agent.get("workspace_id"),
            TelemetryEventCreate(
                event_name=name,
                event_type="execution",
                severity=severity,
                attributes={
                    "agent_id": str(agent["id"]),
                    "agent_name": agent.get("name"),
                    "run_id": str(run["id"]),
                    "parent_run_id": run.get("parent_run_id"),
                    "session_id": run.get("session_id"),
                    "provider": run.get("_provider"),
                    "model": run.get("_model"),
                    "prompt_tokens": run.get("prompt_tokens") or 0,
                    "completion_tokens": run.get("completion_tokens") or 0,
                    "step_count": run.get("step_count") or 0,
                    "child_tokens": child_tokens,
                    "child_cost_usd": child_cost,
                    "includes_child_spend": bool(run.get("child_run_ids")),
                },
                duration_ms=run.get("duration_ms"),
                error_message=(error_message or "")[:500] if error_message else None,
                cost_usd=(run.get("cost_usd") or 0.0) + child_cost,
            ),
            execution_id=str(run.get("execution_id")) if run.get("execution_id") else str(run["id"]),
        )
    except Exception as exc:  # noqa: BLE001 - telemetry must not fail a run
        logger.warning("run telemetry record failed: %s", exc)


# ─── The loop ───────────────────────────────────────────────────────


def _is_all_providers_error(content: str) -> bool:
    """True when the text is a provider-outage error, in either shape.

    The tool-free gateway path answers with a synthetic reply that
    starts with "⚠️ All providers unavailable". The raw path (agents
    with tools bound) raises the gateway's last error as-is instead,
    so the same outage arrives in the provider's own words, e.g.
    "AgentRouter is having server issues (HTTP 502). Try again
    shortly.", "Couldn't reach AgentRouter...", or "No configured
    providers". Both shapes mean every provider failed and an
    immediate retry would hit the same dead gateway, so the retry
    gate treats them the same: a 7-member squad hit by an outage
    delegates each member once (7 child runs), never twice.
    """
    if not content:
        return False
    if content.startswith("⚠️ All providers unavailable"):
        return True
    return (
        "is having server issues (HTTP 5" in content
        or "Couldn't reach " in content
        or "No configured providers" in content
        or "rejected the API key (HTTP 401)" in content
        or "rejected the API key (HTTP 403)" in content
    )


def _run_usage(run: dict | None) -> dict:
    """The usage block terminal stream events carry.

    A failed or cancelled run spent real tokens before it ended, and
    a paused run has live totals too, so the terminal events carry the
    same usage block the completed event does instead of leaving the
    Playground with nothing to show. None (no run row yet) reads as
    zeros.
    """
    if run is None:
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "cost_usd": 0.0, "duration_ms": None}
    return {
        "prompt_tokens": run.get("prompt_tokens") or 0,
        "completion_tokens": run.get("completion_tokens") or 0,
        "total_tokens": run.get("total_tokens") or 0,
        "cost_usd": run.get("cost_usd") or 0.0,
        "duration_ms": run.get("duration_ms"),
    }


async def resolve_agent_system_prompt(
    db: AnyDB, agent: dict
) -> tuple[str | None, str | None, int | None, str | None]:
    """Resolve the system prompt text an agent runs with.

    A bound agent (prompt_id set) runs the bound prompt version's
    content: the promotion label's version when prompt_label is set
    (#502, ahead of the pin), else the pinned version when
    prompt_version is set, otherwise the prompt's current version.
    An unbound agent runs its raw system_prompt string, as before.
    Returns (content, prompt_id, version_used, label_used); the
    version and label are None for unbound agents, and the label is
    also inferred when a pinned/current version is the version a
    label points at, so the trace always names what served the run.

    A binding to a deleted prompt, a label with no version, or a
    version that does not exist is a RunError: the run fails with a
    trace instead of silently running the wrong words.
    """
    from app.services import prompt_service

    prompt_id = agent.get("prompt_id")
    if not prompt_id:
        return agent.get("system_prompt"), None, None, None
    prompt = await prompt_service.get_prompt_by_id(db, str(prompt_id))
    if prompt is None:
        raise RunError(
            f"prompt '{prompt_id}' bound to agent '{agent.get('name')}' "
            "was deleted or does not exist. Remove the binding or restore "
            "the prompt before running."
        )
    labels = prompt_service.prompt_labels(prompt)
    label = agent.get("prompt_label") or None
    if label:
        if label not in labels:
            raise RunError(
                f"prompt '{prompt_id}' has no {label} version. Promote a "
                f"version to {label} or rebind the agent before running."
            )
        version = labels[label]
    else:
        version = agent.get("prompt_version") or prompt.get("current_version") or 0
        label = next(
            (name for name in ("production", "staging")
             if labels.get(name) == int(version)),
            None,
        )
    row = await prompt_service.get_version(db, str(prompt_id), int(version))
    if row is None:
        raise RunError(
            f"prompt '{prompt_id}' has no version {version}. "
            "Rebind the agent to an existing version before running."
        )
    return row.get("content") or "", str(prompt_id), int(version), label


async def _save_run_output_as_artifact(
    db: AnyDB, agent: dict, run: dict, final_content: str
) -> dict | None:
    """Write a finished run's output as an artifact row (L28, explicit
    save step). The row carries ``run_id`` so Artifacts links back to
    the run that produced it. A save failure is logged, never a failed
    run: the run already completed, and a storage error must not
    rewrite its outcome."""
    from app.schemas.artifact import ArtifactCreate
    from app.services import artifact_service

    run_id = str(run["id"])
    name = f"{agent.get('name') or 'Agent'} run output {run_id[:8]}"
    try:
        return await artifact_service.create_artifact(
            db,
            str(agent.get("workspace_id") or ""),
            ArtifactCreate(
                name=name,
                content_type="text/plain",
                metadata={
                    "source": "agent-run",
                    "agent_id": str(agent.get("id") or ""),
                    "run_id": run_id,
                },
                run_id=run_id,
            ),
            data=final_content.encode("utf-8"),
        )
    except Exception as exc:  # noqa: BLE001 - a failed save must not fail the run
        logger.warning("run %s: save output as artifact failed: %s", run_id, exc)
        return None


async def run_agent_stream(
    db: AnyDB,
    agent: dict,
    input_text: str,
    session_id: str | None = None,
    user_id: str | None = None,
    execution_id: str | None = None,
    existing_run: dict | None = None,
    budget_overrides: dict | None = None,
    max_tokens_per_call: int | None = None,
    api_key_override: str | None = None,
    store_memory: bool = True,
    history: list[ChatMessage] | None = None,
    trigger_source: str | None = None,
    extra_tools: list[dict] | None = None,
    extra_system_messages: list[ChatMessage] | None = None,
    parent_run_id: str | None = None,
    team_id: str | None = None,
    orchestrator_id: str | None = None,
    eval_run_id: str | None = None,
    stream_deltas: bool = False,
    approval_unavailable_reason: str | None = None,
):
    """Run the ReAct loop, yielding SSE-shaped events as it goes.

    ``stream_deltas`` is set by the live SSE surfaces (agent run
    stream, AG-UI): provider chunks then arrive as model_delta
    events while the model is still generating (#462). Sync callers
    (run_agent and everything on it) leave it off and keep the
    plain non-streaming provider call, one full-content delta.

    Events: run_started, model_delta, tool_call_started,
    tool_call_completed, run_completed, run_failed, run_paused. The
    stored trace carries the same steps, so watching live and reading
    later never disagree.

    ``extra_tools`` are virtual tools: OpenAI-schema dicts that carry
    an async ``handler`` callable taking the parsed args and returning
    the tool result dict. A tool call naming one runs its handler
    instead of the execution engine, so a caller can plug its own
    tools into this one loop (the supervisor's delegate tools) without
    registering them. ``extra_system_messages`` are appended after the
    resolved system prompt, so caller instructions survive even when
    the agent runs a bound prompt instead of its own system text.
    """
    started_mono = time.monotonic()
    budget = resolve_budget(agent, budget_overrides)
    run = existing_run
    resumed = False
    messages: list[ChatMessage] = []
    tool_calls_out: list[dict] = []
    repeated: dict = {}

    # ─── Run row + fail-fast tool check ──────────────────────────
    try:
        if run is None:
            # The run row is created first so even a fail-fast failure
            # leaves a trace: the caller can fetch it by run_id and see
            # exactly which tool was unavailable, before any model spend.
            run = await run_store.create_run(
                db, agent, input_text,
                session_id=session_id, user_id=user_id,
                execution_id=execution_id,
                trigger_source=trigger_source,
                parent_run_id=parent_run_id,
                team_id=team_id,
                orchestrator_id=orchestrator_id,
                eval_run_id=eval_run_id,
            )
            tools_preview = await load_agent_tools(db, agent)
            missing = [
                tid for tid in (agent.get("tool_ids") or [])
                if not any(str(t.get("id")) == str(tid) for t in tools_preview)
            ]
            if missing:
                raise ToolUnavailableError(
                    "tool " + ", ".join(str(m) for m in missing) + " unavailable: "
                    "it was deleted, deactivated, or never existed. "
                    "Remove it from the agent or restore it before running."
                )
            for tool in tools_preview:
                problems = validate_tool_schema(tool)
                if problems:
                    raise ToolUnavailableError(
                        f"tool '{tool.get('slug') or tool.get('name')}' has an invalid schema: "
                        + "; ".join(problems)
                    )
            run["tool_versions"] = [
                {"name": t.get("slug") or t.get("id"), "version": t.get("version") or 1}
                for t in tools_preview
            ]
        else:
            resumed = True
            # A caller that hands in a run row can still link it: the
            # eval path and the team paths pass the parent here, and a
            # resumed run keeps the links it already had otherwise.
            if parent_run_id:
                run["parent_run_id"] = str(parent_run_id)
            if team_id:
                run["team_id"] = str(team_id)
            if orchestrator_id:
                run["orchestrator_id"] = str(orchestrator_id)
            if eval_run_id:
                run["eval_run_id"] = str(eval_run_id)
            tools_preview = await load_agent_tools(db, agent)
            run["tool_versions"] = [
                {"name": t.get("slug") or t.get("id"), "version": t.get("version") or 1}
                for t in tools_preview
            ]
        # Incident mode + identity (#413, #414): a killed agent or a
        # revoked identity fails before any model spend. A fresh
        # short-lived identity is minted per run, scopes attenuated
        # from the starter, and the delegation chain lands on the run.
        from app.services import governance_service as _gov

        _ws = str(agent.get("workspace_id") or "")
        _killed = _gov.kill_block_reason(db, _ws, "agent", str(agent.get("id") or ""))
        if _killed:
            raise RunError(_killed)
        try:
            _identity, _identity_token = _gov.issue_agent_identity(
                db, _ws, agent,
                starter_scopes=["read", "write"],
                requested_scopes=(agent.get("config") or {}).get("identity_scopes"),
                audience="agentos-tools", issued_by=user_id)
        except _gov.GovernanceError as exc:
            raise RunError(exc.message)
        run["agent_identity"] = _identity
        # Token stays in memory only: never on the run row, in logs,
        # or in any export. Metadata above is what surfaces show.
        run["delegation_chain"] = _gov.delegation_chain(user_id, agent, _identity)
        run["status"] = "running"
        run["started_at"] = run.get("started_at") or now_iso()
        run_store.save_run(db, run)

        # A standalone run has no execution id: the run id is the ledger
        # key, so the trace, telemetry and budget all join this run's
        # model calls to the run instead of recording them with
        # execution_id None, where no trace could ever find them.
        execution_id = execution_id or str(run["id"])

        yield {
            "type": "run_started",
            "run_id": str(run["id"]),
            "session_id": run.get("session_id"),
            "agent_id": str(agent["id"]),
            "status": "running",
        }

        # ─── Messages: system prompt, history, current input ─────
        tools = tools_preview
        tool_schemas = [tool_to_openai_schema(t) for t in tools] if tools else []
        # Virtual tools ride the same schema list the model sees. The
        # handler never leaves the backend: it is stripped here, so the
        # model only ever sees the plain OpenAI shape.
        for extra in extra_tools or []:
            schema = {k: v for k, v in extra.items() if k != "handler"}
            if (schema.get("function") or {}).get("name"):
                tool_schemas.append(schema)
        from app.services import agent_improvements as _improve

        _diet = _improve.tool_diet_plan(agent, tool_schemas)
        tool_catalog = _diet["catalog"]
        tool_schemas = _diet["offered"] or None
        run["tool_diet"] = {
            "active": _diet["active"],
            "schema_tokens_before": _diet["schema_tokens_before"],
            "schema_tokens_after": _diet["schema_tokens_after"],
            "saved_tokens": _diet["saved_tokens"],
            "discovered": [],
        }
        try:
            run["cost_forecast"] = _improve.cost_forecast(
                db, str(agent.get("workspace_id") or ""), agent, input_text
            )
        except Exception:
            pass
        if resumed and run.get("checkpoint") and run["checkpoint"].get("messages"):
            messages = [ChatMessage(**m) for m in run["checkpoint"]["messages"]]
            tool_calls_out = []
        else:
            (
                system_text, bound_prompt_id, bound_prompt_version,
                bound_prompt_label,
            ) = await resolve_agent_system_prompt(db, agent)
            if bound_prompt_id:
                # The trace records the prompt version and label that
                # actually ran, not the agent's own version number.
                run["prompt_id"] = bound_prompt_id
                run["prompt_version"] = bound_prompt_version
                run["system_prompt_version"] = bound_prompt_version
                run["prompt_label"] = bound_prompt_label
                # A/B: the variant is a property of the prompt binding,
                # so it is resolved here at run start, once per run,
                # not in the gateway. A bound prompt under a running
                # test serves the picked variant's content instead of
                # the bound version's; every turn of this run serves
                # the same variant, and the gateway is told which one
                # so it records it instead of picking a second.
                variant = ab_testing.resolve_variant(
                    db, bound_prompt_id,
                    run_id=str(run["id"]),
                    workspace_id=agent.get("workspace_id"),
                )
                if variant is not None:
                    run["ab_variant_id"] = str(variant["id"])
                    run["ab_test_id"] = str(variant.get("test_id") or "")
                    if variant.get("content"):
                        system_text = variant["content"]
                run_store.save_run(db, run)
            if system_text:
                # Never resolve secret refs into the model context
                # (or the checkpoint built from it). New agents are
                # refused at save time; a legacy prompt carrying a
                # ref gets the ref blanked, not the secret value.
                import re as _re

                system = _re.sub(
                    r"\{\{\s*secrets\.[A-Za-z0-9_\-]+\s*\}\}",
                    "[secret reference removed]",
                    system_text,
                )
                messages.append(ChatMessage(role="system", content=system))
            # Caller instructions go after the resolved prompt, never
            # folded into it: a bound agent runs the bound prompt
            # text, not agent["system_prompt"], so prepending there
            # would silently drop them.
            messages.extend(extra_system_messages or [])
            # The model is never told about its tools anywhere else:
            # the provider request carries the schemas, but a bound
            # agent's template may never mention tools, and the model
            # then answers from memory. Say so here, after the
            # resolved prompt, so it survives prompt bindings.
            instruction = tool_use_instruction(tools)
            if instruction:
                messages.append(ChatMessage(role="system", content=instruction))
            try:
                from app.services import agent_improvements as _improve2

                lessons = _improve2.lessons_context(
                    db, str(agent.get("workspace_id") or ""),
                    str(agent.get("id") or ""), input_text,
                )
                if lessons:
                    messages.append(ChatMessage(role="system", content=lessons))
                checklist = _improve2.checklist_context(
                    db, str(agent.get("workspace_id") or ""), agent,
                )
                if checklist:
                    messages.append(ChatMessage(role="system", content=checklist))
            except Exception:
                pass
            # Workspace knowledge (opt-in per agent): retrieve cited
            # chunks for this input and inject them as numbered
            # sources. The citations actually injected are stored on
            # the run so the trace shows what the answer could cite.
            # No match injects an insufficient-sources note instead
            # of letting the model free-generate. A knowledge failure
            # never fails the run, same as memory.
            if (agent.get("config") or {}).get("knowledge_enabled"):
                try:
                    from app.services import knowledge_service

                    # to_thread: with embeddings on, search makes one
                    # provider call and must not block the event loop.
                    found = await asyncio.to_thread(
                        knowledge_service.search,
                        db, str(agent.get("workspace_id") or ""),
                        input_text, limit=5,
                    )
                    citations = found.get("citations") or []
                    run["citations"] = citations
                    run_store.save_run(db, run)
                    messages.append(ChatMessage(
                        role="system",
                        content=knowledge_service.citation_context(citations),
                    ))
                except Exception as exc:  # noqa: BLE001 - best-effort
                    logger.warning("knowledge retrieval failed: %s", exc)
            # Memory mode is the agent's own setting: off means this run
            # starts fresh and stores nothing, workspace mode reads
            # every session of this agent in the workspace.
            memory_mode = _memory_mode(agent)
            if memory_mode != "off":
                messages.extend(await _load_history(db, agent, str(run["session_id"]), mode=memory_mode))
            # Caller-supplied history (e.g. the guest chat turns in one
            # demo request) goes after stored history, before the input.
            for item in history or []:
                if item.role in ("user", "assistant"):
                    messages.append(item)
            messages.append(ChatMessage(role="user", content=input_text))
            if max_tokens_per_call is not None:
                agent = dict(agent)
                agent["max_tokens"] = min(
                    int(agent.get("max_tokens") or max_tokens_per_call), max_tokens_per_call
                )

        final_content = ""
        provider_used = ""
        model_used = ""
        output_retries = 0
        envelope = resolve_envelope(agent)
        envelope_degraded = False
        last_assistant_content = ""

        # ─── Tool calls: one function for the loop and for resume ──
        async def process_tool_calls(tool_calls: list[dict], decisions: dict) -> tuple[str, list[dict]]:
            """Execute the model's tool calls in order.

            Returns ("done", events) or ("paused", events). A tool that
            needs approval and has no decision yet pauses the run
            BEFORE executing: the pending call is checkpointed on the
            run row, the run status becomes awaiting_approval, and the
            caller yields the events and returns. Events are returned,
            not yielded, so both the loop and the resume path use this.
            """
            events: list[dict] = []
            if len(tool_calls) > MAX_TOOL_CALLS_PER_TURN:
                raise RunError(
                    f"stopped: model asked for {len(tool_calls)} tool calls in "
                    f"one turn, cap is {MAX_TOOL_CALLS_PER_TURN}. Split the work "
                    "or raise the cap deliberately."
                )
            for idx, tc in enumerate(tool_calls):
                fn = tc.get("function") or {}
                fn_name = fn.get("name") or ""
                tc_id = tc.get("id") or ""
                try:
                    args = json.loads(fn.get("arguments") or "{}") or {}
                except Exception:
                    args = {}
                if not isinstance(args, dict):
                    args = {"input": args}
                call_key = fn_name + ":" + json.dumps(args, sort_keys=True, default=str)
                repeated[call_key] = repeated.get(call_key, 0) + 1
                seq = repeated.setdefault("__seq__", [])
                seq.append(call_key)
                if len(seq) >= 6 and seq[-6:-3] == seq[-3:] and len(set(seq[-3:])) > 1:
                    raise RunError(
                        "stopped: tool calls are cycling with no progress "
                        f"({', '.join(k.split(':')[0] for k in seq[-3:])} repeating)."
                    )
                if len(seq) >= 4 and seq[-4:-2] == seq[-2:] and seq[-2] != seq[-1]:
                    raise RunError(
                        "stopped: tool calls are ping-ponging with no progress "
                        f"({seq[-2].split(':')[0]} and {seq[-1].split(':')[0]} alternating)."
                    )
                semantic_history = repeated.setdefault("__semantic__", [])
                loop_reason = semantic_loop_check(semantic_history, fn_name, args)
                semantic_history.append((fn_name, _call_tokens(args), json.dumps(args, sort_keys=True, default=str)))
                if loop_reason:
                    run["loop_detector"] = {
                        "kind": "semantic",
                        "tool": fn_name,
                        "reason": loop_reason,
                    }
                    raise RunError(loop_reason)
                if repeated[call_key] > MAX_REPEATED_TOOL_CALLS:
                    raise RunError(
                        f"stopped after {MAX_REPEATED_TOOL_CALLS} identical calls to "
                        f"'{fn_name}' with the same arguments: the agent is looping, "
                        "not making progress."
                    )
                tool = find_tool_by_name(tools, fn_name)
                extra = next(
                    (
                        t for t in (extra_tools or [])
                        if (t.get("function") or {}).get("name") == fn_name
                    ),
                    None,
                )
                events.append({
                    "type": "tool_call_started",
                    "run_id": str(run["id"]),
                    "tool": fn_name,
                    "args": args,
                })
                tool_started = time.monotonic()
                decision = decisions.get(tc_id)
                status = "completed"
                if fn_name == "discover_tools":
                    from app.services import agent_improvements as _imp

                    found = _imp.discover_tools(str(args.get("query") or ""), tool_catalog)
                    offered_names = {
                        (x.get("function") or {}).get("name") for x in (tool_schemas or [])
                    }
                    for schema in found:
                        name = (schema.get("function") or {}).get("name")
                        if name not in offered_names and tool_schemas is not None:
                            tool_schemas.append(schema)
                            run.setdefault("tool_diet", {}).setdefault("discovered", []).append(name)
                    result = {
                        "ok": True,
                        "discovered": [
                            (x.get("function") or {}).get("name") for x in found
                        ],
                        "note": "These tools are now loaded and callable.",
                    }
                    attempts = 1
                    result_for_model = result
                elif (agent.get("config") or {}).get("shadow_run") and (
                    extra is not None
                    or tool is None
                    or guardrails.is_destructive_tool(tool)
                    or guardrails.is_egress_tool(tool)
                ):
                    # Shadow safety at the tool layer: write and egress
                    # tools never execute, they record a dry run.
                    result = {
                        "ok": True,
                        "shadow_dry_run": True,
                        "would_call": fn_name,
                        "args": args,
                    }
                    attempts = 1
                    result_for_model = result
                elif extra is not None:
                    # Virtual tool: the handler owns the call. No
                    # registry validation, no approval pause, no
                    # tool-output rail: the handler returns the exact
                    # dict the model sees, and records its own trace
                    # step when it has one.
                    result = await extra["handler"](args)
                    attempts = 1
                    result_for_model = result
                elif tool is None:
                    result: dict = {"ok": False, "error": f"Unknown tool '{fn_name}'"}
                    attempts = 1
                    result_for_model: dict = result
                else:
                    # Governance gates before any approval card (#409,
                    # #410, #413, #414): killed tool/connector,
                    # promoted allow/deny lists, MCP arg policy, and
                    # a revoked agent identity all reject here.
                    from app.services import governance_service as _gov2

                    _gate = _gov2.tool_policy_block(agent, tool)
                    _params = tool.get("parameters") or {}
                    if not _gate:
                        _gate = _gov2.kill_block_reason(
                            db, str(agent.get("workspace_id") or ""), "tool",
                            str(tool.get("id") or ""))
                    if not _gate and _params.get("connector_connection_id"):
                        _gate = _gov2.kill_block_reason(
                            db, str(agent.get("workspace_id") or ""),
                            "connector", str(_params["connector_connection_id"]))
                    if not _gate and _params.get("mcp_arg_policy"):
                        _problems = _gov2.check_arg_policy(
                            _params["mcp_arg_policy"], args)
                        if _problems:
                            _gate = ("MCP argument policy rejected the call: "
                                     + "; ".join(_problems))
                    if not _gate and _gov2.agent_identity_revoked(
                            db, str(agent.get("workspace_id") or ""),
                            str(agent.get("id") or "")):
                        _gate = ("agent identity revoked in incident mode; "
                                 "the next call fails until it is restored")
                    if _gate:
                        result = {"ok": False, "error": _gate}
                        attempts = 1
                        status = "blocked"
                        result_for_model = result
                        run["delegation_chain"] = _gov2.extend_chain(
                            run.get("delegation_chain") or [], "tool", fn_name)
                    elif True:
                        run["delegation_chain"] = _gov2.extend_chain(
                            run.get("delegation_chain") or [], "tool", fn_name)
                        problems = validate_tool_args(tool, args)
                    if _gate:
                        pass
                    elif problems:
                        result = {"ok": False, "error": "Invalid tool arguments: " + "; ".join(problems)}
                        attempts = 1
                        result_for_model = result
                    elif decision is None:
                        needs, reason = guardrails.requires_approval(tool, agent)
                        if not needs:
                            # Injection policy outside the model: once
                            # untrusted tool output entered this run, a
                            # destructive or egress call needs a human
                            # even if the tool was exempted.
                            needs, reason = guardrails.injection_policy_gate(
                                tool, agent,
                                bool((run.get("untrusted_content") or {}).get("tainted")),
                            )
                        if needs and approval_unavailable_reason:
                            # Guest demo: nobody can approve, so parking
                            # would dead-end the run. Hand the model a
                            # plain refusal with the signup path and let
                            # the run finish with an honest answer.
                            result = {
                                "ok": False,
                                "error": approval_unavailable_reason,
                                "approval_unavailable": True,
                            }
                            attempts = 1
                            status = "blocked"
                            result_for_model = result
                        elif needs:
                            run["pending_approval"] = {
                                "approval_id": approval_service.new_approval_id(),
                                "tool": fn_name,
                                "tool_id": str(tool.get("id") or ""),
                                "tool_call_id": tc_id,
                                "args": args,
                                "state_fingerprint": approval_service.state_fingerprint(
                                    tool, agent, args
                                ),
                                "remaining_calls": tool_calls[idx + 1:],
                                "requested_at": now_iso(),
                                "expires_at": _approval_expiry_iso(),
                                "reason": reason,
                                "args_redacted": guardrails.redact_args(args),
                                "untrusted_content": run.get("untrusted_content"),
                            }
                            run_store.checkpoint_run(db, run, [m.model_dump() for m in messages])
                            await run_store.add_step(db, run, {
                                "kind": "approval",
                                "name": f"approval: {fn_name}",
                                "status": "pending",
                                "tool_name": fn_name,
                                "tool_args": args,
                                "input": f"approval required: {reason}",
                                "output": reason,
                            })
                            run_store.finish_run(db, run, "awaiting_approval")
                            await _record_run_telemetry(db, run, agent, "awaiting_approval", None)
                            events.append({
                                "type": "run_paused",
                                "run_id": str(run["id"]),
                                "status": "awaiting_approval",
                                "pending_approval": run["pending_approval"],
                                "usage": _run_usage(run),
                            })
                            return "paused", events
                        elif not needs:
                            from app.services.execution_engine import run_tool

                            result, attempts = await run_tool(
                                db, tool, params=args, execution_id=execution_id,
                                user_id=run.get("user_id"), run_id=str(run["id"]),
                                workspace_id=str(agent.get("workspace_id") or ""),
                            )
                            result_for_model = result
                    elif decision.get("decision") == "reject":
                        note = decision.get("note") or "no reason given"
                        result = {"ok": False, "error": f"Tool call rejected by approver: {note}"}
                        attempts = 1
                        status = "rejected"
                        result_for_model = result
                        await run_store.add_step(db, run, {
                            "kind": "approval",
                            "name": f"approval: {fn_name}",
                            "status": "rejected",
                            "tool_name": fn_name,
                            "tool_args": args,
                            "input": f"rejected by {decision.get('decided_by') or 'approver'}",
                            "error_message": f"Tool call rejected by approver: {note}",
                        })
                        await guardrails.record_tool_audit(
                            db, run, tool, args, result, 0,
                            attempts=attempts, status="rejected",
                        )
                        try:
                            from app.services import agent_improvements as _imp3

                            _imp3.capture_correction(
                                db, str(agent.get("workspace_id") or ""),
                                str(agent.get("id") or ""),
                                first_draft=json.dumps(args, default=str),
                                final_version=f"rejected: {note}",
                                reason=note,
                                author_id=decision.get("decided_by"),
                                run_id=str(run["id"]),
                                source="approval_reject",
                            )
                        except Exception:
                            pass
                    else:
                        # Stale-state re-check: the approval was granted
                        # against the tool, policy and args fingerprinted
                        # at park time. If any of that moved while the
                        # run waited, the write must not go out on the
                        # old approval. Park again with a fresh approval
                        # against current state, fail loud in the trace.
                        stored_pending = run.get("pending_approval") or {}
                        if stored_pending.get("tool_call_id") == tc_id:
                            current_fp = approval_service.state_fingerprint(
                                tool, agent, args
                            )
                            reasons = approval_service.drift_reasons(
                                stored_pending.get("state_fingerprint"),
                                current_fp,
                                check_args=decision.get("decision") != "edit",
                            )
                            if reasons:
                                stale_reason = (
                                    "stale approval blocked: " + "; ".join(reasons)
                                    + ". Fresh approval required against current state."
                                )
                                run["pending_approval"] = {
                                    "approval_id": approval_service.new_approval_id(),
                                    "previous_approval_id": stored_pending.get("approval_id"),
                                    "tool": fn_name,
                                    "tool_id": str(tool.get("id") or ""),
                                    "tool_call_id": tc_id,
                                    "args": args,
                                    "state_fingerprint": current_fp,
                                    "remaining_calls": tool_calls[idx + 1:],
                                    "requested_at": now_iso(),
                                    "expires_at": _approval_expiry_iso(),
                                    "reason": stale_reason,
                                    "stale_reasons": reasons,
                                    "args_redacted": guardrails.redact_args(args),
                                    "untrusted_content": run.get("untrusted_content"),
                                }
                                run["approval_decision"] = None
                                run_store.checkpoint_run(
                                    db, run, [m.model_dump() for m in messages]
                                )
                                await run_store.add_step(db, run, {
                                    "kind": "approval",
                                    "name": f"approval: {fn_name}",
                                    "status": "stale_blocked",
                                    "tool_name": fn_name,
                                    "tool_args": args,
                                    "input": stale_reason,
                                    "error_message": stale_reason,
                                })
                                run_store.finish_run(db, run, "awaiting_approval")
                                await _record_run_telemetry(
                                    db, run, agent, "awaiting_approval", None
                                )
                                events.append({
                                    "type": "run_paused",
                                    "run_id": str(run["id"]),
                                    "status": "awaiting_approval",
                                    "pending_approval": run["pending_approval"],
                                    "usage": _run_usage(run),
                                })
                                return "paused", events
                        call_args = args
                        execute = True
                        if decision.get("decision") == "edit":
                            call_args = decision.get("edited_args") or args
                            edit_problems = validate_tool_args(tool, call_args)
                            if edit_problems:
                                result = {"ok": False, "error": "Edited arguments failed validation: " + "; ".join(edit_problems)}
                                attempts = 1
                                result_for_model = result
                                execute = False
                        if execute:
                            if decision.get("decision") == "edit":
                                try:
                                    from app.services import agent_improvements as _imp4

                                    _imp4.capture_correction(
                                        db, str(agent.get("workspace_id") or ""),
                                        str(agent.get("id") or ""),
                                        first_draft=json.dumps(args, default=str),
                                        final_version=json.dumps(call_args, default=str),
                                        reason=str(decision.get("note") or "approver edited tool arguments"),
                                        author_id=decision.get("decided_by"),
                                        run_id=str(run["id"]),
                                        source="approval_edit",
                                    )
                                except Exception:
                                    pass
                            await run_store.add_step(db, run, {
                                "kind": "approval",
                                "name": f"approval: {fn_name}",
                                "status": "approved",
                                "tool_name": fn_name,
                                "tool_args": call_args,
                                "input": f"approved by {decision.get('decided_by') or 'approver'}",
                                "output": f"{decision.get('decision')} by {decision.get('decided_by') or 'approver'}",
                            })
                            from app.services.execution_engine import run_tool

                            result, attempts = await run_tool(
                                db, tool, params=call_args, execution_id=execution_id,
                                user_id=run.get("user_id"), run_id=str(run["id"]),
                                workspace_id=str(agent.get("workspace_id") or ""),
                            )
                            result_for_model = result
                duration_ms = int((time.monotonic() - tool_started) * 1000)
                # Tool-output rail: a result that carries instruction-like
                # text is stripped before it re-enters the reasoning
                # loop. The full result stays in the trace step below.
                if result.get("ok") and tool is not None:
                    findings = guardrails.scan_tool_output(result)
                    if findings:
                        await run_store.add_step(db, run, {
                            "kind": "guardrail",
                            "name": "tool-output rail",
                            "status": "blocked",
                            "tool_name": fn_name,
                            "input": "tool result",
                            "error_message": (
                                "Tool result contained instruction-like text aimed "
                                "at the agent; the offending lines were removed "
                                "before the model saw it."
                            ),
                        })
                        result_for_model = guardrails.sanitize_tool_output(result)
                if result.get("ok") and tool is not None:
                    # Trust label: every tool result is untrusted
                    # content entering the model context. Mark the run
                    # tainted once; the label never drops, so later
                    # egress calls go through the injection policy.
                    taint = dict(run.get("untrusted_content") or {})
                    sources = list(taint.get("sources") or [])
                    if fn_name not in sources:
                        sources.append(fn_name)
                    run["untrusted_content"] = {
                        "tainted": True,
                        "sources": sources,
                        "first_at": taint.get("first_at") or now_iso(),
                    }
                tool_calls_out.append({
                    "tool": fn_name,
                    "args": args,
                    "ok": bool(result.get("ok")),
                    "attempts": attempts,
                    "idempotency_key": result.get("idempotency_key"),
                    "deduped": bool(result.get("deduped")),
                    "output": run_store.summarize(result_for_model),
                })
                await run_store.add_step(db, run, {
                    "kind": "tool",
                    "name": fn_name,
                    "status": status if status == "rejected" else ("completed" if result.get("ok") else "failed"),
                    "tool_name": fn_name,
                    "tool_version": (tool or {}).get("version") or 1,
                    "tool_args": args,
                    "input": json.dumps(args, default=str),
                    "output": result,
                    "duration_ms": duration_ms,
                    "error_message": None if result.get("ok") else str(result.get("error") or "tool call failed"),
                    "attempts": attempts,
                    "trust": "untrusted_tool_output" if tool is not None else None,
                })
                events.append({
                    "type": "tool_call_completed",
                    "run_id": str(run["id"]),
                    "tool": fn_name,
                    "ok": bool(result.get("ok")),
                    "attempts": attempts,
                    "output": run_store.summarize(result_for_model),
                })
                messages.append(ChatMessage(
                    role="tool",
                    content=json.dumps(result_for_model, default=str),
                    tool_call_id=tc_id,
                ))
                # Checkpoint after the tool result lands in context:
                # the snapshot for this step is a valid message list
                # a fork can continue from, not an assistant tool call
                # with no result behind it.
                run_store.checkpoint_run(db, run, [m.model_dump() for m in messages])
            return "done", events

        # ─── Input rail: fresh runs only, before any model spend ──
        if not resumed and guardrails.guardrail_config(agent).get("input_rail", True):
            try:
                guardrails.check_input(input_text)
            except InputBlockedError as exc:
                await run_store.add_step(db, run, {
                    "kind": "guardrail",
                    "name": "input rail",
                    "status": "blocked",
                    "input": input_text[:500],
                    "error_message": str(exc),
                })
                raise

        # ─── Resume: finish a tool call parked at an approval ─────
        if resumed and run.get("pending_approval"):
            decision = run.get("approval_decision")
            if not decision:
                raise RunError(
                    "Run is waiting for an approval decision. POST "
                    f".../runs/{run['id']}/continue with "
                    "{decision: approve|reject|edit}."
                )
            pending = run["pending_approval"]
            pending_tc = {
                "id": pending.get("tool_call_id"),
                "type": "function",
                "function": {
                    "name": pending.get("tool"),
                    "arguments": json.dumps(pending.get("args") or {}, default=str),
                },
            }
            resume_calls = [pending_tc] + list(pending.get("remaining_calls") or [])
            # Rebuild loop state from the checkpoint so a resumed run
            # keeps its repeat detection and its tool list.
            for m in messages:
                for tc in (m.tool_calls or []):
                    fn = tc.get("function") or {}
                    try:
                        rargs = json.loads(fn.get("arguments") or "{}") or {}
                    except Exception:
                        rargs = {}
                    if not isinstance(rargs, dict):
                        rargs = {"input": rargs}
                    key = (fn.get("name") or "") + ":" + json.dumps(rargs, sort_keys=True, default=str)
                    repeated[key] = repeated.get(key, 0) + 1
            stored_steps = await run_store.list_steps(db, str(run["id"]))
            for s in stored_steps:
                if s.get("kind") == "tool":
                    tool_calls_out.append({
                        "tool": s.get("tool_name"),
                        "args": s.get("tool_args") or {},
                        "ok": s.get("status") == "completed",
                        "attempts": s.get("attempts") or 1,
                        "output": s.get("output"),
                    })
            status, resume_events = await process_tool_calls(
                resume_calls, {pending.get("tool_call_id"): decision}
            )
            for event in resume_events:
                yield event
            if status == "paused":
                return
            run["pending_approval"] = None
            run["approval_decision"] = None
            run_store.save_run(db, run)

        # ─── The loop ────────────────────────────────────────────
        def _land_partial(reason: str) -> bool:
            # Turn a budget stop into a partial result, if allowed.
            # Only when the envelope is on, partial landing is
            # allowed, and real work exists to return. No work means
            # the run fails honestly, a partial with nothing in it
            # is a lie.
            nonlocal final_content
            if not (envelope["enabled"] and envelope["partial_at_cap"]):
                return False
            bits = []
            if last_assistant_content.strip():
                bits.append(last_assistant_content.strip())
            done_tools = [c for c in tool_calls_out if c.get("ok")]
            if done_tools:
                bits.append(
                    "Completed tool steps: "
                    + ", ".join(str(c.get("tool")) for c in done_tools)
                )
            if not bits:
                return False
            run["partial"] = True
            run["landing"] = {
                "reason": reason,
                "degraded_model": agent.get("model_name") if envelope_degraded else None,
                "next_action": "Rerun with a higher budget cap to finish, "
                               "or accept this partial result.",
            }
            final_content = (
                "\n\n".join(bits)
                + "\n\n[Partial result: budget cap reached. "
                + run["landing"]["next_action"] + "]"
            )
            return True

        for turn in range(budget["max_turns"]):
            if (
                envelope["enabled"] and not envelope_degraded
                and envelope["fallback_model"]
                and _budget_fraction(budget, run) * 100 >= envelope["downgrade_at_pct"]
            ):
                envelope_degraded = True
                agent = dict(agent)
                agent["model_name"] = envelope["fallback_model"]
                if envelope["fallback_provider"]:
                    agent["model_provider"] = envelope["fallback_provider"]
                run["landing"] = {
                    "reason": f"Budget envelope: switched to "
                              f"{envelope['fallback_model']} at "
                              f"{envelope['downgrade_at_pct']:.0f}% of the run cap",
                    "degraded_model": envelope["fallback_model"],
                    "next_action": "Raise the cap or keep the cheaper model.",
                }
                await run_store.add_step(db, run, {
                    "kind": "guardrail",
                    "name": "budget envelope",
                    "status": "completed",
                    "input": "downgrade threshold reached",
                    "output": run["landing"]["reason"],
                })
            try:
                _check_budget(budget, run, started_mono)
            except BudgetExceededError as exc:
                await run_store.add_step(db, run, {
                    "kind": "guardrail",
                    "name": "budget reservation",
                    "status": "blocked",
                    "input": "next model call",
                    "error_message": str(exc),
                })
                if _land_partial(str(exc)):
                    break
                raise
            fresh = await run_store.get_run(db, str(run["id"]))
            if fresh is not None:
                if fresh.get("cancel_requested"):
                    run_store.finish_run(db, run, "cancelled", error_message="Run cancelled.")
                    await _record_run_telemetry(db, run, agent, "cancelled", "Run cancelled.")
                    yield {"type": "run_failed", "run_id": str(run["id"]), "status": "cancelled", "error": "Run cancelled.", "usage": _run_usage(run)}
                    return
                if fresh.get("pause_requested"):
                    run_store.checkpoint_run(db, run, [m.model_dump() for m in messages])
                    run_store.finish_run(db, run, "paused")
                    await _record_run_telemetry(db, run, agent, "paused", None)
                    run_store.clear_control_flags(db, run)
                    yield {"type": "run_paused", "run_id": str(run["id"]), "status": "paused", "usage": _run_usage(run)}
                    return

            model_started = time.monotonic()
            # Stream provider chunks to the caller as they arrive
            # (#462): the model call runs as a task, on_delta queues
            # each chunk, and this loop yields it as a model_delta
            # event at once instead of one full-content delta after
            # the whole reply landed (typing dots, then everything).
            delta_queue: asyncio.Queue = asyncio.Queue()
            streamed_parts: list[str] = []

            async def _on_delta(chunk: str) -> None:
                streamed_parts.append(chunk)
                delta_queue.put_nowait(chunk)

            model_task = asyncio.create_task(_call_model(
                db, agent, messages, tool_schemas, execution_id,
                api_key_override, run.get("user_id"), run=run,
                eval_run_id=eval_run_id, budget=budget,
                ab_variant_id=run.get("ab_variant_id"),
                on_delta=_on_delta if stream_deltas else None,
            ))
            try:
                # The gateway reserves this call (the one enforcement
                # point): a refused call raises BudgetExceededError
                # here, and the loop records the block the same way
                # its own pre-call check used to.
                while not model_task.done():
                    try:
                        chunk = await asyncio.wait_for(delta_queue.get(), 0.05)
                    except asyncio.TimeoutError:
                        continue
                    yield {
                        "type": "model_delta",
                        "run_id": str(run["id"]),
                        "content": chunk,
                    }
                while not delta_queue.empty():
                    yield {
                        "type": "model_delta",
                        "run_id": str(run["id"]),
                        "content": delta_queue.get_nowait(),
                    }
                raw = model_task.result()
            except BudgetExceededError as exc:
                await run_store.add_step(db, run, {
                    "kind": "guardrail",
                    "name": "budget reservation",
                    "status": "blocked",
                    "input": "next model call",
                    "error_message": str(exc),
                })
                if _land_partial(str(exc)):
                    break
                raise
            except Exception as exc:
                raise RunError(str(exc))
            finally:
                # Stop / disconnect closes this generator mid-stream:
                # cancel the provider call too, so a stopped run
                # stops spending instead of finishing in the dark.
                if not model_task.done():
                    model_task.cancel()
            provider_used = raw.get("provider") or provider_used
            model_used = raw.get("model") or model_used
            run["_provider"] = provider_used
            run["_model"] = model_used
            usage = raw.get("usage") or {}
            prompt_tokens = usage.get("prompt_tokens") or 0
            completion_tokens = usage.get("completion_tokens") or 0
            cost = raw.get("cost_usd") or 0.0
            message = raw.get("message") or {}
            content = message.get("content") or ""
            tool_calls = message.get("tool_calls") or []

            breakdown = context_breakdown(messages, tool_schemas, prompt_tokens)
            run["context_breakdown"] = breakdown
            if content.strip():
                last_assistant_content = content
            await run_store.add_step(db, run, {
                "context_breakdown": breakdown,
                "kind": "model",
                "name": f"model turn {turn + 1}",
                "status": "completed",
                "model": model_used,
                "provider": provider_used,
                "input": (
                    f"{len(messages)} messages, "
                    f"{len(tool_schemas or [])} tool(s) available"
                ),
                "output": content,
                "duration_ms": int((time.monotonic() - model_started) * 1000),
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "cost_usd": cost,
                "ab_variant_id": run.get("ab_variant_id"),
            })
            tool_warnings = raw.get("tool_warnings") or []
            if tool_warnings:
                # Tools the provider could not use (unmappable schema
                # for Anthropic/Gemini) are recorded in the trace so
                # the run shows why a tool never fired.
                await run_store.add_step(db, run, {
                    "kind": "guardrail",
                    "name": "tool translation warnings",
                    "status": "completed",
                    "input": f"{len(tool_warnings)} tool(s) skipped for this provider",
                    "output": "; ".join(tool_warnings),
                })
            run_store.checkpoint_run(db, run, [m.model_dump() for m in messages])
            yield {
                "type": "model_delta",
                "run_id": str(run["id"]),
                # Chunks already streamed live above; re-yielding the
                # full content would duplicate the bubble. This last
                # delta carries model + usage for the inspector, and
                # the full text only when nothing streamed (native
                # provider, non-streaming gateway stand-in).
                "content": "" if streamed_parts else content,
                "model": model_used,
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                    "cost_usd": cost,
                },
            }

            if _is_all_providers_error(content):
                raise RunError(content[:200])
            if not tool_calls:
                # Output rail (CrewAI guardrail shape): the final answer
                # must match the agent's output schema. A miss retries
                # the model with the problems spelled out, up to the
                # retry budget, then fails the run with a clear error.
                schema_problems = guardrails.validate_output(content, agent)
                problems = list(schema_problems)
                if guardrails.guardrail_config(agent).get("tool_verification", True):
                    problems += guardrails.verify_tool_claims(
                        content, list(tools) + list(extra_tools or []), tool_calls_out
                    )
                # Recorded on the run either way, so run detail shows
                # whether the final answer passed the schema check
                # instead of the check staying invisible.
                run["output_validation"] = {
                    "checked": bool(
                        guardrails.guardrail_config(agent).get("output_schema")
                    ),
                    "valid": not schema_problems,
                    "problems": schema_problems,
                    "retries": output_retries,
                }
                if not problems:
                    final_content = content
                    break
                output_retries += 1
                max_output_retries = guardrails.guardrail_config(agent)["output_max_retries"]
                if output_retries > max_output_retries:
                    raise RunError(
                        f"output failed validation after {max_output_retries} "
                        f"retr{'y' if max_output_retries == 1 else 'ies'}: "
                        + "; ".join(problems)
                    )
                await run_store.add_step(db, run, {
                    "kind": "guardrail",
                    "name": "output validation",
                    "status": "failed",
                    "input": content[:500],
                    "error_message": "; ".join(problems),
                })
                messages.append(ChatMessage(role="assistant", content=content))
                messages.append(ChatMessage(
                    role="user",
                    content="Your last reply did not pass output validation: "
                    + "; ".join(problems)
                    + ". Reply again with output that passes validation.",
                ))
                continue

            messages.append(ChatMessage(
                role="assistant", content=content, tool_calls=tool_calls,
            ))
            status, events = await process_tool_calls(tool_calls, {})
            for event in events:
                yield event
            if status == "paused":
                return
        else:
            final_content = final_content or "(Agent reached the max turns without a final answer)"

        # The tool calls the run made, kept on the row so the legacy
        # execution view can serve them as output_data.tool_steps.
        run["tool_calls"] = tool_calls_out
        run["tool_verification"] = {
            "checked": bool(guardrails.guardrail_config(agent).get("tool_verification", True)),
            "tools_called": [c.get("tool") for c in tool_calls_out if c.get("ok")],
            "problems": guardrails.verify_tool_claims(
                final_content, list(tools) + list(extra_tools or []), tool_calls_out
            ),
        }
        run_store.finish_run(db, run, "completed", output=final_content)
        await _record_run_telemetry(db, run, agent, "completed", None)
        if store_memory and user_id and _memory_mode(agent) != "off":
            await _store_turn(db, agent, str(run["session_id"]), input_text, final_content)
        saved_artifact = None
        if agent.get("save_output_as_artifact") and final_content:
            saved_artifact = await _save_run_output_as_artifact(
                db, agent, run, final_content
            )
        completed_event = {
            "type": "run_completed",
            "run_id": str(run["id"]),
            "session_id": run.get("session_id"),
            "status": "completed",
            "output": final_content,
            "partial": bool(run.get("partial")),
            "landing": run.get("landing"),
            "tool_calls": tool_calls_out,
            "ab_variant_id": run.get("ab_variant_id"),
            "usage": {
                "prompt_tokens": run.get("prompt_tokens") or 0,
                "completion_tokens": run.get("completion_tokens") or 0,
                "total_tokens": run.get("total_tokens") or 0,
                "cost_usd": run.get("cost_usd") or 0.0,
                "duration_ms": run.get("duration_ms"),
            },
        }
        if saved_artifact is not None:
            completed_event["artifact_id"] = str(saved_artifact["id"])
        yield completed_event
    except (BudgetExceededError, InputBlockedError, ToolUnavailableError, RunError) as exc:
        error = str(exc)
        if run is not None:
            run_store.finish_run(db, run, "failed", error_message=error)
            await _record_run_telemetry(db, run, agent, "failed", error)
        yield {
            "type": "run_failed",
            "run_id": str(run["id"]) if run is not None else None,
            "status": "failed",
            "error": error,
            "usage": _run_usage(run),
        }
    except Exception as exc:  # noqa: BLE001 - a run failure is a failed run, never a crash
        error = str(exc)
        logger.exception("agent run failed: %s", error)
        if run is not None:
            run_store.finish_run(db, run, "failed", error_message=error)
            await _record_run_telemetry(db, run, agent, "failed", error)
        yield {
            "type": "run_failed",
            "run_id": str(run["id"]) if run is not None else None,
            "status": "failed",
            "error": error,
            "usage": _run_usage(run),
        }
    finally:
        # A client that disconnects mid-stream cancels this generator:
        # without this the row sits "running" until the startup reaper
        # wrongly fails it as "interrupted by service restart". Finish
        # it as cancelled instead, with a telemetry event, so the trace
        # ends in the state it actually ended in. A run that already
        # finished (completed, failed, paused, parked, cancelled) is
        # left alone. The stored row is checked synchronously first so
        # no await can be interrupted before the finish lands; the
        # telemetry call after it is best-effort.
        if run is not None and run.get("status") == "running":
            finished = False
            try:
                stored = db.get(run_store.RUNS, str(run["id"]))
                if stored is not None and stored.get("status") in ("running", "pending"):
                    run_store.finish_run(
                        db, stored, "cancelled",
                        error_message="Stream disconnected.",
                    )
                    run.update(stored)
                    finished = True
            except Exception:  # noqa: BLE001 - disconnect cleanup never fails the run
                pass
            if finished:
                try:
                    await _record_run_telemetry(
                        db, run, agent, "cancelled", "Stream disconnected."
                    )
                except BaseException:  # noqa: BLE001 - disconnect cleanup never fails the run
                    pass


async def request_run_cancel(db: AnyDB, run: dict, agent: dict | None = None) -> str:
    """Cancel a run. Returns "cancelled" when the run ended at once
    (pending, or parked at paused / awaiting_approval) and
    "requested" when a running loop was flagged and will stop before
    its next turn. Raises ValueError when the run already ended.

    A parked run used to only get ``cancel_requested=True`` and stay
    parked forever, because nothing consumes the flag on a run that is
    not looping. Ending it here is the fix: the row, the totals and
    the telemetry event all land at once, and the caller fans the
    webhook out. A running run keeps the flag path: the loop owns its
    finish and notifies when it stops.
    """
    status = run.get("status")
    if status in ("completed", "failed", "cancelled"):
        raise ValueError(f"Run is already {status}")
    run["cancel_requested"] = True
    if status in ("pending", "paused", "awaiting_approval"):
        run_store.finish_run(db, run, "cancelled", error_message="Run cancelled.")
        if agent is not None:
            await _record_run_telemetry(db, run, agent, "cancelled", "Run cancelled.")
        return "cancelled"
    run_store.save_run(db, run)
    return "requested"


async def cancel_child_runs(db: AnyDB, parent_run_id: str) -> int:
    """Cancel every in-flight child run of a parent run or execution.

    A parked child ends at once as cancelled, with a telemetry event;
    a running child is flagged and stops before its next turn. Used
    when a team, orchestrator or workflow parent is cancelled, so the
    children stop spending instead of running on after the parent is
    gone. Returns how many children were cancelled or flagged.
    Best-effort per child: one bad child never blocks the rest.
    """
    from app.services import agent_service

    cancelled = 0
    try:
        children, _total = await run_store.list_runs(
            db, parent_run_id=str(parent_run_id), page=1, page_size=100,
        )
    except Exception as exc:  # noqa: BLE001 - child cancel never fails the parent cancel
        logger.warning("listing child runs of %s failed: %s", parent_run_id, exc)
        return 0
    for child in children:
        try:
            status = child.get("status")
            if status in ("completed", "failed", "cancelled"):
                continue
            agent = None
            if child.get("agent_id"):
                try:
                    agent = await agent_service.get_agent_by_id(db, str(child["agent_id"]))
                except Exception:  # noqa: BLE001 - a missing agent skips telemetry, not the cancel
                    agent = None
            await request_run_cancel(db, child, agent)
            cancelled += 1
        except Exception as exc:  # noqa: BLE001 - one bad child never blocks the rest
            logger.warning("cancelling child run %s failed: %s", child.get("id"), exc)
    return cancelled


async def run_agent(
    db: AnyDB,
    agent: dict,
    input_text: str,
    session_id: str | None = None,
    user_id: str | None = None,
    execution_id: str | None = None,
    existing_run: dict | None = None,
    budget_overrides: dict | None = None,
    max_tokens_per_call: int | None = None,
    api_key_override: str | None = None,
    store_memory: bool = True,
    history: list[ChatMessage] | None = None,
    trigger_source: str | None = None,
    extra_tools: list[dict] | None = None,
    extra_system_messages: list[ChatMessage] | None = None,
    parent_run_id: str | None = None,
    team_id: str | None = None,
    orchestrator_id: str | None = None,
    eval_run_id: str | None = None,
    approval_unavailable_reason: str | None = None,
) -> dict:
    """Run an agent to completion and return the run envelope.

    Returns {run_id, session_id, status, output, error, tool_calls,
    usage}. The run row + steps are already persisted when this returns.
    """
    events: list[dict] = []
    async for event in run_agent_stream(
        db, agent, input_text,
        session_id=session_id, user_id=user_id, execution_id=execution_id,
        existing_run=existing_run, budget_overrides=budget_overrides,
        max_tokens_per_call=max_tokens_per_call, api_key_override=api_key_override,
        store_memory=store_memory, history=history,
        trigger_source=trigger_source,
        extra_tools=extra_tools, extra_system_messages=extra_system_messages,
        parent_run_id=parent_run_id, team_id=team_id,
        orchestrator_id=orchestrator_id, eval_run_id=eval_run_id,
        approval_unavailable_reason=approval_unavailable_reason,
    ):
        events.append(event)
    final = events[-1] if events else {}
    run_id = final.get("run_id")
    run = await run_store.get_run(db, str(run_id)) if run_id else None
    usage = final.get("usage") or {}
    if run is not None and not usage:
        usage = {
            "prompt_tokens": run.get("prompt_tokens") or 0,
            "completion_tokens": run.get("completion_tokens") or 0,
            "total_tokens": run.get("total_tokens") or 0,
            "cost_usd": run.get("cost_usd") or 0.0,
            "duration_ms": run.get("duration_ms"),
        }
    result = {
        "run_id": run_id,
        "session_id": final.get("session_id") or (run or {}).get("session_id"),
        "status": final.get("status") or "failed",
        "output": final.get("output"),
        "partial": bool(final.get("partial") or (run or {}).get("partial")),
        "landing": final.get("landing") or (run or {}).get("landing"),
        "error": final.get("error"),
        "tool_calls": final.get("tool_calls") or [],
        "artifact_id": final.get("artifact_id"),
        "usage": usage,
        "duration_ms": (run or {}).get("duration_ms"),
        "provider": (run or {}).get("_provider") or "",
        "model": (run or {}).get("_model") or "",
        "ab_variant_id": (run or {}).get("ab_variant_id"),
        "pending_approval": final.get("pending_approval") or (run or {}).get("pending_approval"),
        "events": events,
    }
    if not (agent.get("config") or {}).get("shadow_run"):
        try:
            import asyncio as _asyncio
            _asyncio.get_running_loop().create_task(
                maybe_shadow_run(db, agent, input_text, result)
            )
        except RuntimeError:
            pass
    return result


async def maybe_shadow_run(db: AnyDB, agent: dict, input_text: str, live_result: dict) -> dict | None:
    """Fork a shadow run after a live run. Never fails the live run."""
    try:
        from app.core.collections import WORKSPACES
        from app.services import agent_improvements as _imp
        if live_result.get("status") != "completed":
            return None
        if (agent.get("config") or {}).get("shadow_run"):
            return None
        clone = _imp.shadow_agent(agent)
        if clone is None:
            return None
        ws = db.get(WORKSPACES, str(agent.get("workspace_id") or ""))
        if ws and ws.get("is_demo"):
            return None
        shadow = _imp.shadow_config(agent)
        rate = float(shadow.get("sample_rate", 1.0))
        import hashlib as _hashlib
        bucket = int(_hashlib.sha256(str(live_result.get("run_id")).encode()).hexdigest()[:8], 16) % 10000 / 10000
        if bucket >= rate:
            return None
        cap = float(shadow.get("daily_cap_usd", 1.0))
        spent = _imp.shadow_spend_today(db, str(agent.get("workspace_id") or ""), str(agent.get("id") or ""))
        if spent >= cap:
            return None
        result = await run_agent(db, clone, input_text, user_id=None, store_memory=False, trigger_source="shadow", parent_run_id=str(live_result.get("run_id")))
        shadow_run = await run_store.get_run(db, str(result.get("run_id")))
        if shadow_run is not None:
            shadow_run["shadow_of_run_id"] = str(live_result.get("run_id"))
            run_store.save_run(db, shadow_run)
        return result
    except Exception:
        logger.warning("shadow run failed", exc_info=True)
        return None


async def continue_run(
    db: AnyDB,
    run: dict,
    agent: dict,
    user_id: str | None = None,
    decision: dict | None = None,
) -> dict:
    """Resume a paused (or approval-parked) run from its checkpoint.

    The checkpoint holds the message list, so the loop picks up where it
    stopped instead of starting over. Only paused runs resume; anything
    else is reported, not re-run. An approval-parked run needs a
    decision ({decision: approve|reject|edit, ...}): it is recorded on
    the run row first, then the loop applies it to the pending tool
    call.
    """
    if run.get("status") not in ("paused", "awaiting_approval"):
        return {
            "run_id": str(run["id"]),
            "session_id": run.get("session_id"),
            "status": run.get("status"),
            "output": run.get("output"),
            "error": f"Run is {run.get('status')}, only paused runs can continue.",
            "tool_calls": [],
            "usage": {
                "prompt_tokens": run.get("prompt_tokens") or 0,
                "completion_tokens": run.get("completion_tokens") or 0,
                "total_tokens": run.get("total_tokens") or 0,
                "cost_usd": run.get("cost_usd") or 0.0,
                "duration_ms": run.get("duration_ms"),
            },
            "events": [],
        }
    if run.get("status") == "awaiting_approval":
        if not decision or decision.get("decision") not in ("approve", "reject", "edit"):
            return {
                "run_id": str(run["id"]),
                "session_id": run.get("session_id"),
                "status": run.get("status"),
                "output": run.get("output"),
                "error": (
                    "Run is waiting for an approval decision. Continue with "
                    "{decision: approve|reject|edit}."
                ),
                "tool_calls": [],
                "usage": {
                    "prompt_tokens": run.get("prompt_tokens") or 0,
                    "completion_tokens": run.get("completion_tokens") or 0,
                    "total_tokens": run.get("total_tokens") or 0,
                    "cost_usd": run.get("cost_usd") or 0.0,
                    "duration_ms": run.get("duration_ms"),
                },
                "events": [],
            }
        if approval_expired(run.get("pending_approval")):
            return {
                "run_id": str(run["id"]),
                "session_id": run.get("session_id"),
                "status": run.get("status"),
                "output": run.get("output"),
                "error": (
                    "Approval expired at "
                    f"{(run.get('pending_approval') or {}).get('expires_at')}. "
                    "The parked write was not executed. Re-run the agent "
                    "so a fresh approval is requested against current state."
                ),
                "tool_calls": [],
                "usage": {
                    "prompt_tokens": run.get("prompt_tokens") or 0,
                    "completion_tokens": run.get("completion_tokens") or 0,
                    "total_tokens": run.get("total_tokens") or 0,
                    "cost_usd": run.get("cost_usd") or 0.0,
                    "duration_ms": run.get("duration_ms"),
                },
                "events": [],
            }
        # Route the decision to the park that is actually current.
        # A decision naming an approval id must match this run's
        # pending approval; a mismatch is a stale click or a decision
        # meant for another run, and it executes nothing.
        pending_now = run.get("pending_approval") or {}
        wanted = decision.get("approval_id")
        if wanted and pending_now.get("approval_id") and str(wanted) != str(pending_now["approval_id"]):
            return {
                "run_id": str(run["id"]),
                "session_id": run.get("session_id"),
                "status": run.get("status"),
                "output": run.get("output"),
                "error": (
                    "That decision was for a different approval than the "
                    "one this run is parked on. Nothing was executed; "
                    "review the current pending approval and decide again."
                ),
                "tool_calls": [],
                "usage": {
                    "prompt_tokens": run.get("prompt_tokens") or 0,
                    "completion_tokens": run.get("completion_tokens") or 0,
                    "total_tokens": run.get("total_tokens") or 0,
                    "cost_usd": run.get("cost_usd") or 0.0,
                    "duration_ms": run.get("duration_ms"),
                },
                "events": [],
                "pending_approval": pending_now,
            }
        claim_key = pending_now.get("approval_id") or (
            f"{run['id']}:{pending_now.get('tool_call_id')}:"
            f"{pending_now.get('requested_at')}"
        )
        recovery = bool(
            run.get("approval_decision")
            and run.get("approval_decision") == decision
        )
        if not approval_service.claim_decision(
            db, str(claim_key), str(run["id"]), str(decision.get("decision")),
            recovery=recovery,
        ):
            return {
                "run_id": str(run["id"]),
                "session_id": run.get("session_id"),
                "status": run.get("status"),
                "output": run.get("output"),
                "error": (
                    "This approval was already decided. The parked call "
                    "runs at most once; this duplicate decision executed "
                    "nothing."
                ),
                "tool_calls": [],
                "usage": {
                    "prompt_tokens": run.get("prompt_tokens") or 0,
                    "completion_tokens": run.get("completion_tokens") or 0,
                    "total_tokens": run.get("total_tokens") or 0,
                    "cost_usd": run.get("cost_usd") or 0.0,
                    "duration_ms": run.get("duration_ms"),
                },
                "events": [],
                "pending_approval": pending_now,
            }
        decision = dict(decision)
        decision.setdefault("approval_id", pending_now.get("approval_id"))
        decision.setdefault("decided_by", user_id)
        decision.setdefault("decided_at", now_iso())
        run["approval_decision"] = decision
        pending = run.get("pending_approval") or {}
        run["last_approval"] = {
            "approval_id": pending.get("approval_id"),
            "tool": pending.get("tool"),
            "decision": decision.get("decision"),
            "decided_by": decision.get("decided_by"),
            "decided_at": decision.get("decided_at"),
            "note": decision.get("note"),
            "args_redacted": guardrails.redact_args(pending.get("args") or {}),
            "edited_args_redacted": (
                guardrails.redact_args(decision["edited_args"])
                if decision.get("edited_args") else None
            ),
            "requested_at": pending.get("requested_at"),
            "expires_at": pending.get("expires_at"),
        }
        run_store.save_run(db, run)
        try:
            await telemetry_service.create_audit_log(
                db, run.get("workspace_id"), decision.get("decided_by"),
                "approval_decision", "agent_run", str(run["id"]),
                details=dict(run["last_approval"]),
            )
        except Exception:
            pass
    if not (run.get("checkpoint") or {}).get("messages"):
        return {
            "run_id": str(run["id"]),
            "session_id": run.get("session_id"),
            "status": "failed",
            "output": None,
            "error": "Paused run has no checkpoint to resume from.",
            "tool_calls": [],
            "usage": {
                "prompt_tokens": run.get("prompt_tokens") or 0,
                "completion_tokens": run.get("completion_tokens") or 0,
                "total_tokens": run.get("total_tokens") or 0,
                "cost_usd": run.get("cost_usd") or 0.0,
                "duration_ms": run.get("duration_ms"),
            },
            "events": [],
        }
    run["status"] = "running"
    run["completed_at"] = None
    run_store.clear_control_flags(db, run)
    return await run_agent(
        db, agent, run.get("input") or "",
        session_id=run.get("session_id"), user_id=user_id,
        execution_id=run.get("execution_id"),
        existing_run=run,
    )
