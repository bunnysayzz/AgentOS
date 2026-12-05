"""Execution Engine - actually runs agents, tools, and workflow DAGs.

This is the runtime that turns execution *records* into real work:

- ``run_agent_execution`` loads the agent, calls the LLM through the MCP
  gateway (honoring the agent's configured provider + model), records an
  execution-graph node with tokens/cost, records a telemetry event, and
  completes/fails the execution.
- ``run_tool`` invokes a tool's HTTP endpoint with resolved params and auth,
  with per-tool retry and a circuit breaker, so chat, workflow nodes, MCP,
  and test-execute all get the same behaviour.
- ``run_workflow_execution`` walks a workflow's DAG in topological order,
  executing agent/tool nodes, recording a graph node per node, pausing at
  approval gates, and completing/failing the overall execution.

Executions are kicked off in-process via ``asyncio.create_task`` (single
service, no broker required). Every function is idempotent-guarded and
never raises out of the background task.
"""

import asyncio
import json
import logging
import random
import re
import time
from datetime import datetime, timezone

import httpx

from app.core.db import FirestoreDB
from app.models.agent import ExecutionStatus
from app.models.execution_graph import NodeStatus, NodeType
from app.models.telemetry import EventSeverity
from app.models.workflow import WorkflowExecutionStatus
from app.schemas.mcp import ChatMessage
from app.schemas.telemetry import TelemetryEventCreate
from app.services import (
    agent_runtime,
    agent_service,
    builtin_tools,
    circuit_breaker,
    custom_mcp_service,
    execution_graph_service,
    guardrails,
    mcp_service,  # kept: tests patch ee.mcp_service for the gateway
    run_store,
    telemetry_service,
    tool_service,
    workflow_service,
)
from app.services.ssrf_guard import SSRFBlockedError, check_url_allowed

# Tool resolution lives in agent_runtime now (single copy). These names
# stay available here so existing imports keep working.
_load_agent_tools = agent_runtime.load_agent_tools
_resolve_tool_secret_refs = agent_runtime.resolve_tool_secret_refs
_find_tool_by_name = agent_runtime.find_tool_by_name
_tool_to_openai_schema = agent_runtime.tool_to_openai_schema

logger = logging.getLogger(__name__)

# Default HTTP timeout for a single tool call (overridable per tool config).
TOOL_TIMEOUT_SECONDS = 60


async def _record_telemetry(
    db: FirestoreDB,
    workspace_id: str | None,
    execution_id: str | None,
    event_name: str,
    severity: EventSeverity,
    attributes: dict | None = None,
    duration_ms: int | None = None,
    error_message: str | None = None,
    cost_usd: float | None = None,
) -> None:
    """Record one telemetry event. Never raises: telemetry must not be able
    to fail an execution, so a recording failure is only logged."""
    try:
        await telemetry_service.create_event(
            db,
            workspace_id,
            TelemetryEventCreate(
                event_name=event_name,
                event_type="execution",
                severity=severity,
                attributes=attributes,
                duration_ms=duration_ms,
                error_message=error_message,
                cost_usd=cost_usd,
            ),
            execution_id=execution_id,
        )
    except Exception as exc:  # noqa: BLE001 - telemetry is best-effort by design
        logger.warning("telemetry record failed for %s: %s", event_name, exc)


# ─── Scheduling ───────────────────────────────────────


def schedule(db: FirestoreDB, coro_factory) -> asyncio.Task:
    """Create an in-process background task, swallowing startup issues."""

    async def _runner():
        try:
            await coro_factory()
        except Exception:
            # Never let a background task take the process down.
            import traceback
            traceback.print_exc()

    try:
        return asyncio.get_running_loop().create_task(_runner())
    except RuntimeError:
        # No running loop (e.g. during tests/import) - run inline instead.
        try:
            asyncio.run(_runner())
        except Exception:
            pass
        return None


# ─── Agent execution ──────────────────────────────────


def _user_text_from_input(input_data: dict | None) -> str:
    """Extract a user message from an agent execution's input_data."""
    data = input_data or {}
    for key in ("input", "message", "task", "prompt"):
        if data.get(key):
            return str(data[key])
    if data:
        return json.dumps(data, default=str)
    return "Run the agent."


# ─── Agent execution (driven by the shared runtime) ────────────


async def _run_agent_with_tools(
    db: FirestoreDB,
    agent: dict,
    messages: list[ChatMessage],
    execution_id: str,
    tool_schemas: list[dict],
    tools: list[dict],
    preferred,
) -> tuple[str, str, str, int, int, float, list[dict]]:
    """Back-compat wrapper around the runtime loop.

    Kept so older callers keep the old tuple shape; new code calls
    ``agent_runtime.run_agent`` directly. Returns (content, provider,
    model, prompt_tokens, completion_tokens, cost, tool_steps).
    """
    user_text = next(
        (m.content for m in messages if m.role == "user"), "Run the agent."
    )
    result = await agent_runtime.run_agent(
        db, agent, user_text,
        session_id=None, execution_id=execution_id,
    )
    usage = result.get("usage") or {}
    if result.get("status") != "completed":
        raise RuntimeError(result.get("error") or "agent run failed")
    return (
        result.get("output") or "",
        result.get("provider") or "",
        result.get("model") or "",
        usage.get("prompt_tokens") or 0,
        usage.get("completion_tokens") or 0,
        usage.get("cost_usd") or 0.0,
        result.get("tool_calls") or [],
    )


async def _transition_execution_best_effort(db: FirestoreDB, execution: dict, target: str) -> dict | None:
    """Reload an execution and move it to ``target`` when the move is legal.

    Pause/cancel can land while the background task is still running, so
    the row the task holds may be stale. Reload first, and skip the move
    when the state machine no longer allows it instead of raising.
    """
    fresh = await agent_service.get_execution_by_id(db, execution["id"])
    if fresh is None:
        return None
    try:
        if target == "completed":
            return fresh
        if target == "failed":
            return await agent_service.fail_execution(db, fresh, execution.get("_error") or "run failed")
        if target == "paused":
            return await agent_service.pause_execution(db, fresh)
        if target == "cancelled":
            return await agent_service.cancel_execution(db, fresh)
    except Exception as exc:  # noqa: BLE001 - stale transitions are skipped, not fatal
        logger.warning("execution transition to %s skipped: %s", target, exc)
    return fresh


async def run_agent_execution(db: FirestoreDB, execution_id: str) -> None:
    """Execute a single agent through the shared runtime, record graph node, finish.

    The runtime records the run + trace + telemetry; this function only
    maps the run result onto the execution row and its graph node.
    """
    execution = await agent_service.get_execution_by_id(db, execution_id)
    if execution is None or execution.get("status") != ExecutionStatus.RUNNING.value:
        return

    agent = await agent_service.get_agent_by_id(db, execution["agent_id"])
    if agent is None:
        await agent_service.fail_execution(db, execution, "Agent not found")
        return

    node = await execution_graph_service.create_node(
        db,
        execution_id,
        NodeType.AGENT_CALL,
        node_name=agent.get("name"),
        model_provider=agent.get("model_provider"),
        model_name=agent.get("model_name"),
    )
    await execution_graph_service.update_node_status(db, node, NodeStatus.RUNNING)
    started = time.monotonic()

    try:
        existing_run = await run_store.get_run_by_execution(db, execution_id)
        result = await agent_runtime.run_agent(
            db,
            agent,
            _user_text_from_input(execution.get("input_data")),
            session_id=execution.get("session_id"),
            execution_id=execution_id,
            existing_run=existing_run,
        )
        usage = result.get("usage") or {}
        prompt_tokens = usage.get("prompt_tokens") or 0
        completion_tokens = usage.get("completion_tokens") or 0
        cost_usd = usage.get("cost_usd") or 0.0
        status = result.get("status")

        if status == "completed":
            output_data: dict = {
                "response": result.get("output") or "",
                "provider": result.get("provider") or "",
                "model": result.get("model") or "",
                "run_id": result.get("run_id"),
            }
            if result.get("tool_calls"):
                output_data["tool_steps"] = result["tool_calls"]
            await agent_service.complete_execution(
                db,
                execution,
                output_data=output_data,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=cost_usd,
            )
            await execution_graph_service.update_node_status(
                db,
                node,
                NodeStatus.COMPLETED,
                output_data=output_data,
                duration_ms=int((time.monotonic() - started) * 1000),
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=cost_usd,
            )
        elif status == "paused":
            await _transition_execution_best_effort(db, execution, "paused")
            await execution_graph_service.update_node_status(
                db,
                node,
                NodeStatus.AWAITING_INPUT,
                output_data={"run_id": result.get("run_id"), "status": "paused"},
                duration_ms=int((time.monotonic() - started) * 1000),
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=cost_usd,
            )
        elif status == "cancelled":
            await _transition_execution_best_effort(db, execution, "cancelled")
            await execution_graph_service.update_node_status(
                db,
                node,
                NodeStatus.CANCELLED,
                output_data={"run_id": result.get("run_id"), "status": "cancelled"},
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        else:
            error = result.get("error") or "agent run failed"
            execution["_error"] = error
            await _transition_execution_best_effort(db, execution, "failed")
            await execution_graph_service.update_node_status(
                db,
                node,
                NodeStatus.FAILED,
                error_message=error,
                duration_ms=int((time.monotonic() - started) * 1000),
            )
    except Exception as exc:
        error = str(exc)
        execution["_error"] = error
        await _transition_execution_best_effort(db, execution, "failed")
        await execution_graph_service.update_node_status(
            db,
            node,
            NodeStatus.FAILED,
            error_message=error,
            duration_ms=int((time.monotonic() - started) * 1000),
        )


# ─── Tool execution ───────────────────────────────────


def _build_tool_url(tool: dict, params: dict) -> str:
    """Build the full tool URL from source + url_template with {param} fills."""
    source = (tool.get("source") or "").strip()
    parameters = tool.get("parameters") or {}
    url_template = parameters.get("url_template") or ""

    try:
        if url_template:
            filled = url_template.format(**params)
            base = source.rstrip("/") if source else ""
            return f"{base}{filled}" if base else filled
        return source.format(**params)
    except (KeyError, IndexError):
        return source or ""


def _build_tool_headers(tool: dict) -> dict:
    """Resolve auth headers from the tool's auth config."""
    auth_type = (tool.get("auth_type") or "none").lower()
    auth_config = tool.get("auth_config") or {}
    headers = {"Content-Type": "application/json"}

    if auth_type in ("bearer", "api_key"):
        token = auth_config.get("api_key") or auth_config.get("token") or auth_config.get("value")
        if token:
            header_name = auth_config.get("header", "Authorization")
            if header_name.lower() == "authorization":
                scheme = auth_config.get("scheme", "Bearer")
                headers[header_name] = f"{scheme} {token}"
            else:
                headers[header_name] = token
    return headers


_TRANSIENT_HTTP = {429, 500, 502, 503, 504}
_HTTP_CODE_RE = re.compile(r"HTTP (\d{3})")


def _is_transient_tool_error(result: dict) -> bool:
    """True when a failed tool call is worth one retry.

    Transient is 429/5xx and transport errors (timeouts, connect
    failures). 4xx auth errors (400/401/403/404) are never retried:
    retrying a bad credential or a bad request just burns the budget.
    """
    if result.get("ok"):
        return False
    if result.get("retryable"):
        return True
    error = str(result.get("error") or "")
    match = _HTTP_CODE_RE.search(error)
    if match:
        return int(match.group(1)) in _TRANSIENT_HTTP
    lowered = error.lower()
    return any(
        token in lowered
        for token in ("timed out", "timeout", "connecterror", "connection", "temporarily")
    )


def _retry_config(tool: dict) -> tuple[int, float, float]:
    """Per-tool retry config: (max_retries, backoff_seconds, max_backoff).

    Read from ``parameters.retry_config`` (or a top-level
    ``retry_config`` field). Defaults keep the old behavior: 1 retry
    (2 attempts total) with 1s base backoff, capped at 30s. The plan
    draft said default 2 retries, but the Phase 1 test pins "retried
    exactly once", so the default stays 1; set max_retries on the tool
    to raise it.
    """
    cfg = (tool.get("parameters") or {}).get("retry_config") or tool.get("retry_config") or {}
    if not isinstance(cfg, dict):
        cfg = {}
    try:
        max_retries = int(cfg.get("max_retries", 1))
    except (TypeError, ValueError):
        max_retries = 1
    max_retries = max(0, min(max_retries, 5))
    try:
        backoff = float(cfg.get("backoff_seconds", 1.0))
    except (TypeError, ValueError):
        backoff = 1.0
    backoff = max(0.0, backoff)
    try:
        max_backoff = float(cfg.get("max_backoff_seconds", 30.0))
    except (TypeError, ValueError):
        max_backoff = 30.0
    max_backoff = max(backoff, max_backoff)
    return max_retries, backoff, max_backoff


async def run_tool(
    db: FirestoreDB,
    tool: dict,
    params: dict | None = None,
    execution_id: str | None = None,
    user_id: str | None = None,
    run_id: str | None = None,
) -> tuple[dict, int]:
    """Execute one tool call with per-tool retry and a circuit breaker.

    Returns (result, attempts). This is the one execution path for
    every caller (agent runs, workflow tool nodes, MCP execute_tool,
    the test-execute endpoint): the builtin branch and the HTTP path
    both live in :func:`_run_tool_recorded`, this only adds the retry
    policy and the breaker around it. ``user_id``/``run_id`` are only
    for the tool-call audit trail. A tool whose breaker is open fails
    fast with 0 attempts and no outbound call.
    """
    tool_id = str(tool.get("id") or tool.get("slug") or "unknown")
    blocked = circuit_breaker.check_breaker(tool_id)
    if blocked:
        return {"ok": False, "error": blocked}, 0
    max_retries, backoff, max_backoff = _retry_config(tool)
    attempts = 0
    result: dict = {"ok": False, "error": "tool was not attempted"}
    while attempts <= max_retries:
        attempts += 1
        result = await _run_tool_recorded(
            db, tool, params=params, execution_id=execution_id,
            user_id=user_id, run_id=run_id,
        )
        if result.get("ok") or not _is_transient_tool_error(result):
            break
        if attempts <= max_retries:
            delay = min(max_backoff, backoff * (2 ** (attempts - 1))) + random.uniform(0, 0.5)
            await asyncio.sleep(delay)
    if result.get("ok"):
        circuit_breaker.record_success(tool_id)
    else:
        circuit_breaker.record_failure(tool_id)
    return result, attempts


async def _run_tool_recorded(
    db: FirestoreDB,
    tool: dict,
    params: dict | None = None,
    execution_id: str | None = None,
    user_id: str | None = None,
    run_id: str | None = None,
) -> dict:
    """Invoke a tool once and record the tool execution.

    The call itself is unchanged; this only adds the audit-log entry
    (who called what, when, with what args) so every tool call, from
    any caller, lands in the audit trail. ``user_id``/``run_id`` come
    from the agent runtime; other callers leave them blank. Each
    retry attempt is a separate recorded call.
    """
    started = time.monotonic()
    output = await _run_tool_once(db, tool, params=params, execution_id=execution_id)
    await guardrails.record_tool_audit(
        db,
        {
            "id": run_id,
            "user_id": user_id,
            "execution_id": execution_id,
            "workspace_id": tool.get("workspace_id"),
        },
        tool, params or {}, output,
        int((time.monotonic() - started) * 1000),
    )
    return output


async def _run_tool_once(
    db: FirestoreDB,
    tool: dict,
    params: dict | None = None,
    execution_id: str | None = None,
) -> dict:
    """Invoke a tool's HTTP endpoint and record the tool execution."""
    params = params or {}
    tool_exec = await tool_service.create_tool_execution(
        db, tool["id"], input_params=params, execution_id=execution_id
    )
    tool_exec["started_at"] = datetime.now(timezone.utc).isoformat()
    started = time.monotonic()

    try:
        # Seeded builtin tools run locally in-process. They used to fall
        # through to the HTTP path and fail with "no resolvable source
        # URL" because source is the literal string "builtin".
        if builtin_tools.is_builtin_tool(tool):
            output = await builtin_tools.execute_builtin(tool, params)
            if output.get("ok"):
                tool_exec = await tool_service.complete_tool_execution(db, tool_exec, output_data=output)
            else:
                tool_exec = await tool_service.fail_tool_execution(
                    db, tool_exec, output.get("error") or "Builtin tool call failed"
                )
            return output

        tool = await _resolve_tool_secret_refs(db, tool)
        mcp_params = tool.get("parameters") or {}
        if mcp_params.get("mcp_server_id"):
            # Synthetic tool row from an enabled custom MCP server: call
            # back through the MCP client instead of an HTTP endpoint.
            output = await custom_mcp_service.call_custom_mcp_tool(
                db,
                tool.get("workspace_id"),
                mcp_params["mcp_server_id"],
                mcp_params.get("mcp_tool_name") or "",
                params,
            )
            if output.get("ok"):
                tool_exec = await tool_service.complete_tool_execution(db, tool_exec, output_data=output)
            else:
                tool_exec = await tool_service.fail_tool_execution(
                    db, tool_exec, output.get("error") or "MCP tool call failed"
                )
            return output

        url = _build_tool_url(tool, params)
        if not url:
            raise ValueError(f"Tool '{tool.get('name')}' has no resolvable source URL")

        # SSRF guard: the resolved URL is user-supplied, so it is
        # checked like provider and MCP URLs before any request goes
        # out. Builtin and MCP tools never reach this line.
        try:
            check_url_allowed(url)
        except SSRFBlockedError as exc:
            raise ValueError(f"Blocked by the SSRF guard: {exc}")

        method = ((tool.get("parameters") or {}).get("method") or "GET").upper()
        headers = _build_tool_headers(tool)
        timeout = min(
            (tool.get("parameters") or {}).get("timeout_seconds") or TOOL_TIMEOUT_SECONDS,
            TOOL_TIMEOUT_SECONDS,
        )

        body = None
        query_params = None
        if method in ("POST", "PUT", "PATCH"):
            body = params
            # Strip path placeholders that don't belong in the JSON body.
            body = {k: v for k, v in body.items() if "{" not in str(k)}
        else:
            # GET/DELETE/HEAD: send unconsumed params as a query string.
            query_params = {k: v for k, v in params.items() if "{" not in str(k)} or None

        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.request(method, url, json=body or None, headers=headers, params=query_params)

        output: dict = {
            "status_code": response.status_code,
            "ok": response.status_code < 400,
        }
        try:
            output["data"] = response.json()
        except Exception:
            output["data"] = response.text[:2000]

        if response.status_code >= 400:
            raise ValueError(f"HTTP {response.status_code}: {output.get('data')}")

        tool_exec = await tool_service.complete_tool_execution(db, tool_exec, output_data=output)
        return output

    except Exception as exc:
        error = str(exc)
        tool_exec = await tool_service.fail_tool_execution(db, tool_exec, error)
        return {"ok": False, "error": error}


# ─── Workflow DAG execution ───────────────────────────


def _topological_order(nodes: list[dict], edges: list[dict]) -> list[dict]:
    """Return nodes in a valid execution order (Kahn's algorithm)."""
    node_ids = [n.get("id") for n in nodes if n.get("id")]
    adj: dict[str, list[str]] = {nid: [] for nid in node_ids}
    indegree: dict[str, int] = {nid: 0 for nid in node_ids}

    for edge in edges:
        src, tgt = edge.get("source"), edge.get("target")
        if src in adj and tgt in adj:
            adj[src].append(tgt)
            indegree[tgt] += 1

    queue = [nid for nid in node_ids if indegree[nid] == 0]
    order: list[dict] = []
    by_id = {n.get("id"): n for n in nodes}

    while queue:
        queue.sort()
        nid = queue.pop(0)
        if nid in by_id:
            order.append(by_id[nid])
        for neighbor in adj.get(nid, []):
            indegree[neighbor] -= 1
            if indegree[neighbor] == 0:
                queue.append(neighbor)

    # Fall back to definition order if the graph is cyclic/partial.
    if len(order) < len(node_ids):
        return [n for n in nodes if n not in order]
    return order


def _node_input(node: dict, context: dict) -> dict:
    """Resolve a node's input params from its config and upstream context."""
    config = node.get("config") or {}
    raw = config.get("input") or config.get("params") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = {"value": raw}
    result: dict = {}
    for key, value in (raw or {}).items():
        if isinstance(value, str) and value.startswith("{{") and value.endswith("}}"):
            ref = value[2:-2].strip()
            # {{ node_id.output }} or {{ node_id }}
            parts = ref.split(".")
            upstream = context.get(parts[0])
            if isinstance(upstream, dict):
                result[key] = upstream.get(parts[1]) if len(parts) > 1 else upstream
            else:
                result[key] = upstream
        else:
            result[key] = value
    return result


async def _resolve_agent_by_name(db: FirestoreDB, workspace_id: str, name: str) -> dict | None:
    agents, _ = await agent_service.list_workspace_agents(db, workspace_id)
    return next((a for a in agents if (a.get("name") or "").lower() == (name or "").lower()), None)


async def _resolve_agent(
    db: FirestoreDB, workspace_id: str, name: str | None = None, agent_id: str | None = None
) -> dict | None:
    """Resolve a workflow agent node: id binding first, name fallback.

    A node that carries ``config.agent_id`` survives the agent being
    renamed; old workflows without the id still resolve by name.
    """
    if agent_id:
        agent = await agent_service.get_agent_by_id(db, str(agent_id))
        if agent is not None and str(agent.get("workspace_id") or "") == str(workspace_id):
            return agent
    if name:
        return await _resolve_agent_by_name(db, workspace_id, name)
    return None


def _tool_matches(tool: dict, name: str) -> bool:
    """Match a tool row by id, slug, then name (case-insensitive names)."""
    wanted = (name or "").lower()
    return (
        str(tool.get("id") or "") == name
        or (tool.get("slug") or "").lower() == wanted
        or (tool.get("name") or "").lower() == wanted
    )


async def _resolve_tool_by_name(db: FirestoreDB, workspace_id: str, name: str) -> dict | None:
    """Resolve a tool by id, slug, or name across registered tools AND
    enabled MCP server tools (T-3).

    The old resolver only searched registered workspace tools, so a
    workflow tool node naming an MCP tool always failed with "not
    found" even though the same tool worked inside an agent run. MCP
    synthetic rows carry ids like ``mcp:{server}:{name}``.
    """
    tools, _ = await tool_service.list_workspace_tools(db, workspace_id)
    hit = next((t for t in tools if _tool_matches(t, name)), None)
    if hit is not None:
        return hit
    mcp_tools, _unavailable = await custom_mcp_service.list_enabled_mcp_tools(db, workspace_id)
    return next((t for t in mcp_tools if _tool_matches(t, name)), None)


async def _resolve_tool(
    db: FirestoreDB, workspace_id: str, name: str | None = None, tool_id: str | None = None
) -> dict | None:
    """Resolve a workflow tool node: id binding first, name fallback."""
    if tool_id:
        tool = await tool_service.get_tool_by_id(db, str(tool_id))
        if tool is not None and (
            str(tool.get("workspace_id") or "") == str(workspace_id) or tool.get("is_public")
        ):
            return tool
        mcp_tools, _unavailable = await custom_mcp_service.list_enabled_mcp_tools(db, workspace_id)
        hit = next((t for t in mcp_tools if str(t.get("id")) == str(tool_id)), None)
        if hit is not None:
            return hit
    if name:
        return await _resolve_tool_by_name(db, workspace_id, name)
    return None


async def _execute_workflow_node(
    db: FirestoreDB,
    workflow: dict,
    execution: dict,
    node: dict,
    context: dict,
    graph_nodes: dict,
) -> dict:
    """Execute a single DAG node; returns its output dict."""
    ntype = (node.get("type") or "").lower()
    nname = node.get("name") or node.get("id")
    ws_id = workflow["workspace_id"]
    node_input = _node_input(node, context)
    config = node.get("config") or {}

    if ntype in ("agent", "agent_call"):
        agent = await _resolve_agent(db, ws_id, name=nname, agent_id=config.get("agent_id"))
        if agent is None:
            raise ValueError(f"Agent '{nname}' not found in workspace")
        return await _run_workflow_agent(db, workflow, execution, node, agent, node_input, graph_nodes)

    if ntype == "team":
        team = None
        team_id = node.get("team_id") or (node.get("config") or {}).get("team_id")
        if team_id:
            from app.services import agent_team_service

            team = await agent_team_service.get_team_by_id(db, str(team_id))
        if team is None:
            from app.services import agent_team_service

            team = await agent_team_service.get_team_by_name(db, ws_id, nname)
        if team is None:
            raise ValueError(f"Team '{nname}' not found in workspace")
        return await _run_workflow_team(db, workflow, execution, node, team, node_input, graph_nodes)

    if ntype in ("tool", "tool_call", "webhook"):
        tool = await _resolve_tool(db, ws_id, name=nname, tool_id=config.get("tool_id"))
        if tool is None:
            raise ValueError(f"Tool '{nname}' not found in workspace")
        return await _run_workflow_tool(db, workflow, execution, node, tool, node_input, graph_nodes)

    if ntype in ("approval_gate", "approval", "human_input"):
        return {"status": "awaiting_approval"}

    # Unknown/pass-through node types: mark skipped and pass input through.
    gnode = await execution_graph_service.create_node(
        db, execution["id"], NodeType.FUNCTION, node_name=nname
    )
    await execution_graph_service.update_node_status(
        db, gnode, NodeStatus.SKIPPED, output_data={"type": ntype or "unknown"}
    )
    graph_nodes[node.get("id")] = gnode
    return {"type": ntype or "unknown", "input": node_input}


async def _run_workflow_agent(
    db: FirestoreDB,
    workflow: dict,
    execution: dict,
    node: dict,
    agent: dict,
    node_input: dict,
    graph_nodes: dict,
) -> dict:
    gnode = await execution_graph_service.create_node(
        db,
        execution["id"],
        NodeType.AGENT_CALL,
        node_name=agent.get("name"),
        model_provider=agent.get("model_provider"),
        model_name=agent.get("model_name"),
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()

    try:
        # Workflow agent nodes run through the same runtime loop as
        # standalone runs, so the agent keeps its tools inside a workflow.
        # The run is standalone (no agent execution id) so its telemetry
        # is recorded as agent_run_* and the workflow's own completion
        # event stays the single workflow-level record.
        result = await agent_runtime.run_agent(
            db,
            agent,
            _user_text_from_input(node_input),
            session_id=f"workflow-{execution['id']}",
        )
        if result.get("status") != "completed":
            raise RuntimeError(result.get("error") or "agent run failed")
        content = result.get("output") or ""
        usage = result.get("usage") or {}
    except Exception as exc:
        # Mirror _run_workflow_tool: a failed LLM call must surface as a
        # FAILED graph node, never a node left stuck in RUNNING.
        await execution_graph_service.update_node_status(
            db,
            gnode,
            NodeStatus.FAILED,
            error_message=str(exc),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise

    await execution_graph_service.update_node_status(
        db,
        gnode,
        NodeStatus.COMPLETED,
        output_data={
            "response": content,
            "provider": result.get("provider") or "",
            "model": result.get("model") or "",
            "run_id": result.get("run_id"),
        },
        duration_ms=int((time.monotonic() - started) * 1000),
        prompt_tokens=usage.get("prompt_tokens", 0),
        completion_tokens=usage.get("completion_tokens", 0),
        cost_usd=usage.get("cost_usd") or 0.0,
    )
    return {
        "response": content,
        "provider": result.get("provider") or "",
        "model": result.get("model") or "",
        "run_id": result.get("run_id"),
    }


async def _run_workflow_team(
    db: FirestoreDB,
    workflow: dict,
    execution: dict,
    node: dict,
    team: dict,
    node_input: dict,
    graph_nodes: dict,
) -> dict:
    """Run a team as one workflow node (Phase 5 supervisor).

    The node output is the supervisor synthesis plus the child run ids
    with their own usage, so the workflow trace shows which sub-agent
    did what. A failed team run fails the node, same as a failed agent
    node, and the workflow execution records it.
    """
    from app.services import supervisor_service

    gnode = await execution_graph_service.create_node(
        db,
        execution["id"],
        NodeType.AGENT_CALL,
        node_name=team.get("name"),
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()

    try:
        result = await supervisor_service.run_team(
            db,
            team,
            _user_text_from_input(node_input),
            session_id=f"workflow-{execution['id']}",
        )
        if result.get("status") != "completed":
            raise RuntimeError(result.get("error") or "team run failed")
        content = result.get("output") or ""
        total_usage = result.get("total_usage") or {}
    except Exception as exc:
        await execution_graph_service.update_node_status(
            db,
            gnode,
            NodeStatus.FAILED,
            error_message=str(exc),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise

    await execution_graph_service.update_node_status(
        db,
        gnode,
        NodeStatus.COMPLETED,
        output_data={
            "response": content,
            "team_id": str(team["id"]),
            "team_run_id": result.get("run_id"),
            "child_runs": result.get("child_runs") or [],
        },
        duration_ms=int((time.monotonic() - started) * 1000),
        prompt_tokens=total_usage.get("prompt_tokens", 0),
        completion_tokens=total_usage.get("completion_tokens", 0),
        cost_usd=total_usage.get("cost_usd") or 0.0,
    )
    return {
        "response": content,
        "team_id": str(team["id"]),
        "team_run_id": result.get("run_id"),
        "child_runs": result.get("child_runs") or [],
    }


async def _run_workflow_tool(
    db: FirestoreDB,
    workflow: dict,
    execution: dict,
    node: dict,
    tool: dict,
    node_input: dict,
    graph_nodes: dict,
) -> dict:
    gnode = await execution_graph_service.create_node(
        db, execution["id"], NodeType.TOOL_CALL, node_name=tool.get("name")
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()

    try:
        output, _attempts = await run_tool(db, tool, params=node_input, execution_id=execution["id"])
        if not output.get("ok"):
            raise ValueError(str(output.get("error") or "Tool call failed"))
        await execution_graph_service.update_node_status(
            db,
            gnode,
            NodeStatus.COMPLETED,
            output_data=output,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        return output
    except Exception as exc:
        await execution_graph_service.update_node_status(
            db,
            gnode,
            NodeStatus.FAILED,
            error_message=str(exc),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise


async def run_workflow_execution(db: FirestoreDB, execution_id: str) -> None:
    """Walk a workflow DAG in topological order, executing each node."""
    execution = await workflow_service.get_execution(db, execution_id)
    if execution is None or execution.get("status") not in (
        WorkflowExecutionStatus.RUNNING.value,
        WorkflowExecutionStatus.AWAITING_APPROVAL.value,
    ):
        return

    workflow = await workflow_service.get_workflow_by_id(db, execution["workflow_id"])
    if workflow is None:
        await workflow_service.fail_execution(db, execution, "Workflow not found")
        return

    dag = workflow.get("dag_definition") or {}
    nodes = dag.get("nodes") or []
    edges = dag.get("edges") or []
    order = _topological_order(nodes, edges)
    snapshot = execution.get("snapshot") or {}
    context = dict(snapshot.get("context") or {})
    graph_nodes: dict = {}

    # On resume after an approval gate, skip everything up to and including
    # the parked gate (its upstream nodes already ran; context is preserved).
    pending_node = snapshot.get("pending_node")
    if pending_node:
        seen_gate = False
        remaining = []
        for node in order:
            if not seen_gate:
                if node.get("id") == pending_node:
                    seen_gate = True
                continue  # drop nodes already executed before the gate
            remaining.append(node)
        order = remaining

    # The parked approval gate's graph node should read as passed on resume.
    approval_node_id = snapshot.get("approval_node_id")
    gate_marked = False

    try:
        for node in order:
            nid = node.get("id")
            if not nid:
                continue

            # Mark the previously parked approval gate as passed once we resume.
            if approval_node_id and not gate_marked:
                gate_node = await execution_graph_service.get_node_by_id(db, approval_node_id)
                if gate_node is not None:
                    await execution_graph_service.update_node_status(
                        db, gate_node, NodeStatus.COMPLETED, output_data={"approved": True}
                    )
                gate_marked = True

            ntype = (node.get("type") or "").lower()
            # Stop at approval gates: request approval and park execution.
            if ntype in ("approval_gate", "approval", "human_input"):
                gnode = await execution_graph_service.create_node(
                    db, execution["id"], NodeType.APPROVAL_GATE, node_name=node.get("name") or nid
                )
                await execution_graph_service.update_node_status(
                    db, gnode, NodeStatus.AWAITING_INPUT
                )
                await workflow_service.request_approval(db, execution)
                execution["snapshot"] = {
                    "context": context,
                    "pending_node": nid,
                    "approval_node_id": gnode["id"],
                }
                db.set(workflow_service.WORKFLOW_EXECUTIONS, execution["id"], execution)
                return

            output = await _execute_workflow_node(
                db, workflow, execution, node, context, graph_nodes
            )
            context[nid] = output

            # Heartbeat: persist progress so resume/cancel can see where we are.
            execution["snapshot"] = {"context": context}
            db.set(workflow_service.WORKFLOW_EXECUTIONS, execution["id"], execution)

        await workflow_service.complete_execution(
            db, execution, output_data={"results": {k: v for k, v in context.items()}}
        )
        await _record_telemetry(
            db,
            workflow.get("workspace_id"),
            str(execution["id"]),
            "workflow_execution_completed",
            EventSeverity.INFO,
            attributes={
                "workflow_id": str(workflow["id"]),
                "workflow_name": workflow.get("name"),
                "node_count": len(order),
            },
            duration_ms=None,
        )
    except Exception as exc:
        await workflow_service.fail_execution(db, execution, str(exc))
        await _record_telemetry(
            db,
            workflow.get("workspace_id") if workflow else None,
            str(execution["id"]),
            "workflow_execution_failed",
            EventSeverity.ERROR,
            attributes={
                "workflow_id": str(workflow["id"]) if workflow else None,
                "workflow_name": workflow.get("name") if workflow else None,
            },
            error_message=str(exc)[:500],
        )
