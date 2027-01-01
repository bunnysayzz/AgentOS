"""Execution Engine - actually runs agents, tools, and workflow DAGs.

This is the runtime that turns execution *records* into real work:

- ``run_agent_execution`` loads the agent, runs it through the shared
  runtime (which owns the run row), and records one execution-graph
  node with tokens/cost for the run.
- ``run_tool`` invokes a tool's HTTP endpoint with resolved params and auth,
  with per-tool retry and a circuit breaker, so chat, workflow nodes, MCP,
  and test-execute all get the same behaviour.
- ``run_workflow_execution`` walks a workflow's DAG in topological order,
  executing agent/tool nodes, recording a graph node per node, pausing at
  approval gates, and completing/failing the overall execution.

Executions are kicked off via ``schedule``: persisted as durable
queue jobs first (see ``app.services.run_queue``), then run in-process
under a lease and a concurrency cap, no broker required. Every
function is idempotent-guarded and never raises out of the task.
"""

import asyncio
import hashlib
import json
import logging
import random
import re
import time
from datetime import datetime, timedelta, timezone

import httpx

from app.core.collections import IDEMPOTENCY_KEYS
from app.core.db import AnyDB, now_iso, stamp
from app.core.enums import (
    EventSeverity,
    ExecutionStatus,
    NodeStatus,
    NodeType,
    WorkflowExecutionStatus,
)
from app.schemas.mcp import ChatMessage
from app.schemas.telemetry import TelemetryEventCreate
from app.services import (
    agent_runtime,
    agent_service,
    approval_service,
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
from app.services.ssrf_guard import SSRFBlockedError, check_url_allowed, pinned_target

# Tool resolution lives in agent_runtime and tool_registry now (single
# copy). These names stay available here so existing imports keep working.
_resolve_tool_secret_refs = agent_runtime.resolve_tool_secret_refs
_find_tool_by_name = agent_runtime.find_tool_by_name
_tool_to_openai_schema = agent_runtime.tool_to_openai_schema

logger = logging.getLogger(__name__)

# Default HTTP timeout for a single tool call (overridable per tool config).
TOOL_TIMEOUT_SECONDS = 60

# DAG node type string -> graph NodeType, for pinned-output rows
# (canvas C7, plan section 7.5). A pinned node gets a completed graph
# row so the canvas shows the reuse; unknown types fall back to
# FUNCTION.
_PINNED_NODE_TYPE = {
    "agent": NodeType.AGENT_CALL,
    "agent_call": NodeType.AGENT_CALL,
    "tool": NodeType.TOOL_CALL,
    "prompt": NodeType.PROMPT,
    "condition": NodeType.CONDITION,
    "switch": NodeType.SWITCH,
    "merge": NodeType.MERGE,
    "loop": NodeType.LOOP,
    "orchestrator": NodeType.ORCHESTRATOR,
    "guardrail": NodeType.GUARDRAIL,
    "transform": NodeType.TRANSFORM,
    "wait": NodeType.WAIT,
    "deliver": NodeType.DELIVER,
    "artifact": NodeType.ARTIFACT,
}


async def _record_telemetry(
    db: AnyDB,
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


def schedule(db: AnyDB, coro_factory, job: dict | None = None) -> asyncio.Task:
    """Create a background task for a run, durably when ``job`` is given.

    With a job descriptor (see ``app.services.run_queue``) the work is
    persisted as a queue job before the task starts, claimed under a
    lease with a heartbeat, and bounded by the concurrency cap: a
    deploy mid-run requeues it from its checkpoint/snapshot instead
    of losing it. Without one the task still runs under the cap, but
    only the run row itself is durable (legacy orphan recovery picks
    it up). Either way startup issues are swallowed.

    The task keeps using the request's handle after the response is
    sent, so the handle is borrowed here (see ``app.core.database``):
    the request-end close skips it and the task closes it when done.
    Without the borrow, per-request closing would shut the connection
    under the task and every scheduled run would stall in RUNNING.
    """
    from app.core.database import borrow_db, release_db
    from app.services import run_queue

    borrow_db(db)
    queued_job = None
    if job is not None:
        try:
            queued_job = run_queue.enqueue(db, job)
        except Exception as exc:  # noqa: BLE001 - queue down must not block the run
            logger.warning("run queue enqueue failed, running in-process: %s", exc)
            queued_job = None

    async def _runner():
        try:
            if queued_job is not None:
                await run_queue.execute_job(db, queued_job, coro_factory)
            else:
                async with run_queue.slot():
                    await coro_factory()
        except Exception:
            # Never let a background task take the process down.
            import traceback

            traceback.print_exc()
        finally:
            release_db(db)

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
    """Extract a user message from an agent execution's input_data.

    ``"value"`` is the plain-text case: ``_node_input`` wraps a bare
    string input as ``{"value": raw}``, so a team or agent node fed
    plain text used to see the JSON ``'{"value": "Research this"}'``
    instead of the text itself.
    """
    data = input_data or {}
    for key in ("input", "message", "task", "prompt", "value"):
        if data.get(key):
            return str(data[key])
    if data:
        return json.dumps(data, default=str)
    return "Run the agent."


def _snapshot_with_waits(base_snapshot: dict | None, **fields) -> dict:
    """Build a new run snapshot, carrying persisted wait deadlines over.

    Wait nodes store their resume deadline under ``snapshot["waits"]``;
    every snapshot rewrite in the engine must keep it, or a restart
    mid-wait loses the deadline and re-waits from zero.
    """
    snapshot = dict(fields)
    waits = (base_snapshot or {}).get("waits")
    if waits:
        snapshot["waits"] = waits
    return snapshot


# ─── Agent execution (driven by the shared runtime) ────────────


async def run_agent_execution(db: AnyDB, execution_id: str) -> None:
    """Execute a single agent run through the shared runtime.

    T7: the execution id is the run id, so there is no second record
    to map onto. The runtime owns the run row (status, tokens, cost,
    output, telemetry); this function only records the graph node for
    it. A run that is not RUNNING yet (pending, cancelled, already
    finished) is left alone, as before.
    """
    run = await run_store.get_run(db, str(execution_id))
    if run is None or run.get("status") != ExecutionStatus.RUNNING.value:
        return

    agent = await agent_service.get_agent_by_id(db, run["agent_id"])
    if agent is None:
        run_store.finish_run(db, run, "failed", error_message="Agent not found")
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
        result = await agent_runtime.run_agent(
            db,
            agent,
            run.get("input") or "Run the agent.",
            session_id=run.get("session_id"),
            execution_id=str(execution_id),
            user_id=run.get("user_id"),
            existing_run=run,
        )
        usage = result.get("usage") or {}
        prompt_tokens = usage.get("prompt_tokens") or 0
        completion_tokens = usage.get("completion_tokens") or 0
        cost_usd = usage.get("cost_usd") or 0.0
        status = result.get("status")
        duration_ms = int((time.monotonic() - started) * 1000)

        if status == "completed":
            output_data: dict = {
                "response": result.get("output") or "",
                "provider": result.get("provider") or "",
                "model": result.get("model") or "",
                "run_id": result.get("run_id"),
            }
            if result.get("tool_calls"):
                output_data["tool_steps"] = result["tool_calls"]
            await execution_graph_service.update_node_status(
                db,
                node,
                NodeStatus.COMPLETED,
                output_data=output_data,
                duration_ms=duration_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=cost_usd,
            )
        elif status == "awaiting_approval":
            await execution_graph_service.update_node_status(
                db,
                node,
                NodeStatus.AWAITING_INPUT,
                output_data={"run_id": result.get("run_id"), "status": "awaiting_approval"},
                duration_ms=duration_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=cost_usd,
            )
        elif status == "paused":
            await execution_graph_service.update_node_status(
                db,
                node,
                NodeStatus.AWAITING_INPUT,
                output_data={"run_id": result.get("run_id"), "status": "paused"},
                duration_ms=duration_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=cost_usd,
            )
        elif status == "cancelled":
            await execution_graph_service.update_node_status(
                db,
                node,
                NodeStatus.CANCELLED,
                output_data={"run_id": result.get("run_id"), "status": "cancelled"},
                duration_ms=duration_ms,
            )
        else:
            error = result.get("error") or "agent run failed"
            await execution_graph_service.update_node_status(
                db,
                node,
                NodeStatus.FAILED,
                error_message=error,
                duration_ms=duration_ms,
            )
    except Exception as exc:
        error = str(exc)
        fresh = await run_store.get_run(db, str(execution_id))
        if fresh is not None and fresh.get("status") == ExecutionStatus.RUNNING.value:
            run_store.finish_run(db, fresh, "failed", error_message=error)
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
    """Resolve auth headers from the tool's auth config.

    Extra static headers from ``parameters.headers`` are merged on top:
    a tool author can send an ``X-Tenant`` or ``Accept`` header without
    touching auth. Values may be ``{{secrets.NAME}}`` refs; they are
    resolved by :func:`_resolve_tool_secret_refs` before this runs.
    """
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
    for key, value in ((tool.get("parameters") or {}).get("headers") or {}).items():
        if key and value is not None:
            headers[str(key)] = str(value)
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


def _is_write_tool(tool: dict) -> bool:
    if str(tool.get("tool_type") or "") == "python":
        return True
    params = tool.get("parameters") or {}
    if params.get("connector_write"):
        return True
    return str(params.get("method") or "").upper() in ("POST", "PUT", "PATCH", "DELETE")


def idempotency_key_for(tool: dict, params, run_id=None, execution_id=None) -> str:
    raw = json.dumps(
        {
            "run": str(run_id or execution_id or ""),
            "tool": str(tool.get("id") or tool.get("slug") or ""),
            "params": params or {},
        },
        sort_keys=True, default=str,
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


async def run_tool(
    db: AnyDB,
    tool: dict,
    params: dict | None = None,
    execution_id: str | None = None,
    user_id: str | None = None,
    run_id: str | None = None,
    workspace_id: str | None = None,
    max_retries: int | None = None,
    idempotency_key: str | None = None,
) -> tuple[dict, int]:
    """Execute one tool call with per-tool retry and a circuit breaker.

    Returns (result, attempts). This is the one execution path for
    every caller (agent runs, workflow tool nodes, MCP execute_tool,
    the test-execute endpoint): the builtin branch and the HTTP path
    both live in :func:`_run_tool_recorded`, this only adds the retry
    policy and the breaker around it. ``user_id``/``run_id`` are only
    for the tool-call audit trail. A tool whose breaker is open fails
    fast with 0 attempts and no outbound call.

    ``workspace_id`` is the workspace the call runs in (the agent
    run's, the workflow's, or the API caller's); builtin tools that
    read workspace secrets or write workspace artifacts need it, and
    public tools carry no workspace of their own, so it defaults to
    the tool row's.

    ``max_retries`` overrides the tool's own retry config when given.
    Workflow tool nodes pass 0: the node retry policy owns retries
    there, and letting this layer retry too would double-count attempts
    (a node with max_attempts 3 would make up to 6 calls). Agent runs,
    MCP, and the test-execute endpoint use the default, which retries
    a transient failure once.
    """
    tool_id = str(tool.get("id") or tool.get("slug") or "unknown")
    # Hosted free tier volume cap (demo/hosted mode, switches on,
    # signed-in non-operator only; inert everywhere else). No tool
    # is locked, only daily calls per tool class are bounded.
    from app.services import hosted_service as _hosted

    _cap_error = _hosted.check_and_record_tool_call(db, tool, user_id)
    if _cap_error is not None:
        return _cap_error, 0
    # Send-email verified-own-first rule, same gate.
    _slug = str(tool.get("slug") or "")
    if _slug == "send-email" or _slug.startswith("send-email-"):
        _email_error = _hosted.email_send_allowed(
            db, user_id, str((params or {}).get("to") or "")
        )
        if _email_error is not None:
            return _email_error, 0
    is_write = _is_write_tool(tool)
    # Writes never auto-retry, whatever the stored retry config says:
    # a timeout after commit would double-send.
    if is_write:
        max_retries = 0
    idem_key = None
    if is_write and (run_id or execution_id or idempotency_key):
        idem_key = idempotency_key or idempotency_key_for(
            tool, params, run_id=run_id, execution_id=execution_id
        )
        claimed = db.set_if_absent(IDEMPOTENCY_KEYS, idem_key, stamp({
            "id": idem_key, "tool_id": tool_id, "run_id": run_id,
            "execution_id": execution_id, "status": "started",
            "workspace_id": workspace_id or tool.get("workspace_id"),
        }))
        if not claimed:
            prior = db.get(IDEMPOTENCY_KEYS, idem_key) or {}
            if prior.get("status") == "completed" and isinstance(prior.get("result"), dict):
                return {**prior["result"], "idempotency_key": idem_key, "deduped": True}, 0
            return {
                "ok": False,
                "error": (
                    "This write may already have been sent (same "
                    "idempotency key, outcome unknown). Not resending. "
                    "Check the target system before retrying."
                ),
                "idempotency_key": idem_key, "deduped": True,
            }, 0
    blocked = circuit_breaker.check_breaker(tool_id)
    if blocked:
        return {"ok": False, "error": blocked}, 0
    config_max, backoff, max_backoff = _retry_config(tool)
    if max_retries is not None:
        config_max = max(0, min(int(max_retries), 5))
    max_retries = config_max
    attempts = 0
    result: dict = {"ok": False, "error": "tool was not attempted"}
    while attempts <= max_retries:
        attempts += 1
        result = await _run_tool_recorded(
            db, tool, params=params, execution_id=execution_id,
            user_id=user_id, run_id=run_id, workspace_id=workspace_id,
        )
        if result.get("ok") or not _is_transient_tool_error(result):
            break
        if attempts <= max_retries:
            # Retry-After wins over the formula: the server just told
            # us when to come back. Otherwise exponential backoff
            # with full jitter so clients that failed together do
            # not retry together. Both capped by max_backoff.
            retry_after = result.get("retry_after_seconds") or result.get("retry_after")
            try:
                retry_after = float(retry_after) if retry_after is not None else None
            except (TypeError, ValueError):
                retry_after = None
            if retry_after is not None and retry_after >= 0:
                delay = min(max_backoff, retry_after) + random.uniform(0, 0.25)
            else:
                ceiling = min(max_backoff, backoff * (2 ** (attempts - 1)))
                delay = random.uniform(0, ceiling) if ceiling > 0 else 0.0
            await asyncio.sleep(delay)
    if result.get("ok"):
        circuit_breaker.record_success(tool_id)
    else:
        circuit_breaker.record_failure(tool_id)
    if not result.get("ok"):
        # Standard error shape for the model and the UI: a stable
        # code, whether a retry could help, and what to do next.
        # The visible retry policy rides along so a failure never
        # hides how many attempts were allowed or why it stopped.
        from app.services import function_design

        result = function_design.classify_tool_error(result)
        result = {
            **result,
            "attempts_made": attempts,
            "retry_policy": function_design.retry_policy(tool, effective_max=max_retries)["summary"],
        }
    if idem_key:
        result = {**result, "idempotency_key": idem_key, "deduped": False}
        row = db.get(IDEMPOTENCY_KEYS, idem_key) or {"id": idem_key}
        row.update({
            "status": "completed" if result.get("ok") else "failed",
            "result": result if result.get("ok") else None,
            "completed_at": now_iso(),
        })
        # Failed writes keep the claim: outcome may be ambiguous
        # (timeout after commit), so a same-key retry must not resend.
        db.set(IDEMPOTENCY_KEYS, idem_key, row)
    return result, attempts


async def _run_tool_recorded(
    db: AnyDB,
    tool: dict,
    params: dict | None = None,
    execution_id: str | None = None,
    user_id: str | None = None,
    run_id: str | None = None,
    workspace_id: str | None = None,
) -> dict:
    """Invoke a tool once and record the tool execution.

    The call itself is unchanged; this only adds the audit-log entry
    (who called what, when, with what args) so every tool call, from
    any caller, lands in the audit trail. ``user_id``/``run_id`` come
    from the agent runtime; other callers leave them blank. Each
    retry attempt is a separate recorded call. ``workspace_id`` is the
    workspace the call runs in; builtin tools that read workspace
    secrets or write workspace artifacts need it, and public tools
    carry no workspace of their own, so it defaults to the tool row's.
    """
    started = time.monotonic()
    output = await _run_tool_once(
        db, tool, params=params, execution_id=execution_id,
        workspace_id=workspace_id, user_id=user_id,
    )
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
    db: AnyDB,
    tool: dict,
    params: dict | None = None,
    execution_id: str | None = None,
    workspace_id: str | None = None,
    user_id: str | None = None,
) -> dict:
    """Invoke a tool's HTTP endpoint and record the tool execution."""
    params = params or {}
    workspace_id = workspace_id or tool.get("workspace_id")
    tool_exec = await tool_service.create_tool_execution(
        db, tool["id"], input_params=params, execution_id=execution_id
    )
    tool_exec["started_at"] = datetime.now(timezone.utc).isoformat()
    started = time.monotonic()

    try:
        # Seeded builtin tools run locally in-process. They used to fall
        # through to the HTTP path and fail with "no resolvable source
        # URL" because source is the literal string "builtin".
        if str(tool.get("tool_type") or "") == "python":
            from app.services import sandbox_service

            try:
                output = await sandbox_service.execute_python_tool(tool, params, db=db)
            except sandbox_service.SandboxError as exc:
                output = {"ok": False, "error": exc.message,
                          "error_code": "sandbox_unavailable"
                          if exc.status_code == 503 else "sandbox_refused",
                          "provider": None,
                          "code_hash": sandbox_service.code_hash(
                              str((tool.get("parameters") or {}).get("code") or ""))}
            if output.get("ok"):
                tool_exec = await tool_service.complete_tool_execution(db, tool_exec, output_data=output)
            else:
                tool_exec = await tool_service.fail_tool_execution(
                    db, tool_exec, output.get("error") or "Python tool failed"
                )
            return output

        if builtin_tools.is_builtin_tool(tool):
            output = await builtin_tools.execute_builtin(
                tool, params, db=db, workspace_id=workspace_id,
                execution_id=execution_id, user_id=user_id,
            )
            if output.get("ok"):
                tool_exec = await tool_service.complete_tool_execution(db, tool_exec, output_data=output)
            else:
                tool_exec = await tool_service.fail_tool_execution(
                    db, tool_exec, output.get("error") or "Builtin tool call failed"
                )
            return output

        # Connector action tools (one per connected action) dispatch
        # to the connector service, which re-checks the connection
        # against this workspace and decrypts credentials in memory.
        # The tool row itself carries only ids, never secrets.
        from app.services import connector_service

        if connector_service.is_connector_tool(tool):
            output = await connector_service.execute_connector_tool(
                db, tool, params, workspace_id
            )
            if output.get("ok"):
                tool_exec = await tool_service.complete_tool_execution(db, tool_exec, output_data=output)
            else:
                tool_exec = await tool_service.fail_tool_execution(
                    db, tool_exec, output.get("error") or "Connector tool call failed"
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

        if query_params:
            # Merge the call-time params into the URL instead of
            # passing them as httpx `params`: httpx replaces a URL's
            # own query string with `params`, so a tool whose source
            # URL carries baked-in query params silently lost them.
            # That is what happened to the Open-Meteo tool: its source
            # URL ends in `current=temperature_2m,...`, the test run
            # passed latitude/longitude as `params`, httpx dropped the
            # `current` param, and the API answered with metadata
            # only (latitude, longitude, elevation, timezone) and no
            # `current` object. Merging keeps the baked-in params; a
            # call-time value wins on a duplicate key. Nothing is
            # passed as `params` afterwards, so the merged query
            # survives the request untouched.
            url = str(httpx.URL(url).copy_merge_params(query_params))
            query_params = None

        # Pin to the checked IP so DNS cannot rebind between the
        # guard above and the connection. Host/SNI keep the name.
        try:
            target = pinned_target(url)
        except SSRFBlockedError as exc:
            raise ValueError(f"Blocked by the SSRF guard: {exc}")
        send_headers = {**(headers or {}), **target.headers}
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.request(
                method, target.url, json=body or None, headers=send_headers,
                params=query_params, extensions=target.extensions or None,
            )

        output: dict = {
            "status_code": response.status_code,
            "ok": response.status_code < 400,
        }
        try:
            output["data"] = response.json()
        except Exception:
            output["data"] = response.text[:2000]

        if response.status_code >= 400:
            error = f"HTTP {response.status_code}: {output.get('data')}"
            tool_exec = await tool_service.fail_tool_execution(db, tool_exec, error)
            result = {"ok": False, "error": error, "status_code": response.status_code}
            retry_after = (getattr(response, "headers", None) or {}).get("retry-after")
            if retry_after:
                try:
                    result["retry_after_seconds"] = max(0.0, float(retry_after))
                except (TypeError, ValueError):
                    pass  # HTTP-date form: backoff policy still applies
            return result

        tool_exec = await tool_service.complete_tool_execution(db, tool_exec, output_data=output)
        return output

    except Exception as exc:
        error = str(exc)
        tool_exec = await tool_service.fail_tool_execution(db, tool_exec, error)
        return {"ok": False, "error": error}


# ─── Workflow DAG execution ───────────────────────────


def _topological_order(nodes: list[dict], edges: list[dict]) -> list[dict]:
    """Return nodes in a valid execution order (Kahn's algorithm).

    Ties break by canvas order (the order nodes were defined in the
    DAG), not by node id: branches run in the order the user laid
    them out, so a merge appends branch outputs in canvas order.
    """
    node_ids = [n.get("id") for n in nodes if n.get("id")]
    definition_index = {nid: i for i, nid in enumerate(node_ids)}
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
        queue.sort(key=lambda nid: definition_index.get(nid, 0))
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


def _order_early_merges(nodes: list[dict], edges: list[dict], order: list[dict]) -> list[dict]:
    """Move ``wait_for_all=false`` merges to just after their first input.

    The walker is sequential, so without this a merge is only reached
    once every branch has run, and ``wait_for_all=false`` behaves
    exactly like ``wait_for_all=true``. Sitting right after its
    earliest source, the merge fires on the first branch that arrives
    and later branches are ignored. A merge whose first branch was
    skipped is deferred by the walker until a later branch arrives.
    """
    order = list(order)

    def _positions() -> dict:
        return {n.get("id"): i for i, n in enumerate(order)}

    for node in nodes:
        if (node.get("type") or "").lower() != "merge":
            continue
        if (node.get("config") or {}).get("wait_for_all", True) is not False:
            continue
        if node not in order:
            continue
        sources = [e.get("source") for e in edges if e.get("target") == node.get("id")]
        pos = _positions()
        source_positions = [pos[s] for s in sources if s in pos]
        if not source_positions:
            continue
        first_source_pos = min(source_positions)
        merge_pos = pos[node.get("id")]
        if merge_pos < first_source_pos:
            continue  # cyclic fallback order; leave it alone
        if merge_pos == first_source_pos + 1:
            continue
        order.remove(node)
        pos = _positions()
        source_positions = [pos[s] for s in sources if s in pos]
        if not source_positions:
            order.append(node)
            continue
        order.insert(min(source_positions) + 1, node)
    return order


def _undecided_merge_sources(node_id: str, edges: list[dict], context: dict) -> list[str]:
    """Incoming sources of a merge that have not resolved yet.

    A source counts as decided when the run context holds its output
    (executed nodes and skipped nodes both land there) or when it is
    the trigger, which is always live. Anything else has not run yet.
    """
    return [
        e.get("source")
        for e in edges
        if e.get("target") == node_id
        and e.get("source") not in context
        and e.get("source") != "trigger"
    ]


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
            # {{ node_id.output }} or {{ node_id }}; nested paths walk
            # through dicts ({{trigger.form.name}}, {{static.key}}).
            parts = ref.split(".")
            upstream = context.get(parts[0])
            if isinstance(upstream, dict):
                cur: object = upstream
                for part in parts[1:]:
                    if not isinstance(cur, dict):
                        cur = None
                        break
                    cur = cur.get(part)
                result[key] = cur
            else:
                result[key] = upstream
        else:
            result[key] = value
    return result


def _flatten_template_vars(context: dict, execution_input: dict | None) -> dict:
    """Flatten run context into string vars for ``{{node.field}}`` templates.

    Each upstream node contributes its id (whole output as JSON) and one
    var per scalar field of a dict output. Nested dicts flatten to dotted
    paths (``{{trigger.form.name}}``, ``{{node.a.b}}``), so a template can
    read into a nested output. The workflow input contributes
    ``input`` and ``input.<field>``. Unknown refs are left untouched by
    the renderer so a typo shows up in the output instead of silently
    becoming an empty string.
    """
    variables: dict[str, str] = {}

    def _flatten(prefix: str, value: object) -> None:
        if isinstance(value, dict):
            for field, field_value in value.items():
                _flatten(f"{prefix}.{field}" if prefix else str(field), field_value)
            variables[prefix] = json.dumps(value, default=str)
        elif isinstance(value, (str, int, float, bool)) or value is None:
            variables[prefix] = "" if value is None else str(value)
        else:
            variables[prefix] = json.dumps(value, default=str)

    for key, value in (context or {}).items():
        _flatten(str(key), value)
    data = execution_input or {}
    if isinstance(data, dict):
        variables["input"] = str(data.get("input") or "") if data.get("input") else json.dumps(data, default=str)
        for field, field_value in data.items():
            _flatten(f"input.{field}", field_value)
    return variables


def _render_template(text: str, context: dict, execution_input: dict | None = None) -> str:
    """Render ``{{node.field}}``, ``{{node}}`` and ``{{input}}`` refs in a string."""
    if not isinstance(text, str) or "{{" not in text:
        return text
    variables = _flatten_template_vars(context, execution_input)
    rendered = text
    for key in sorted(variables.keys(), key=len, reverse=True):
        value = variables[key]
        rendered = rendered.replace("{{" + key + "}}", value)
        rendered = rendered.replace("{{ " + key + " }}", value)
        rendered = rendered.replace("{" + key + "}", value)
    return rendered


_CONDITION_OPERATORS = (
    "equals", "not_equals", "contains", "not_contains",
    "starts_with", "ends_with", "greater_than", "less_than",
    "greater_or_equal", "less_or_equal", "is_empty", "is_not_empty",
)


def _eval_condition(expr, context: dict, execution_input: dict | None = None) -> tuple[bool, dict]:
    """Evaluate a condition node expression over the run context.

    Accepts a dict ``{left, operator, right}`` (left/right are templates)
    or a bare template string, which is truthy unless it renders to an
    empty string, "false", "no" or "0". Returns (result, detail) where
    detail records what was compared, so the graph node shows its work.
    """
    if isinstance(expr, str):
        rendered = _render_template(expr, context, execution_input).strip()
        result = rendered.lower() not in ("", "false", "no", "0", "none", "null")
        return result, {"left": rendered, "operator": "truthy", "right": ""}
    if not isinstance(expr, dict):
        raise ValueError("Condition node needs an expression object or a template string")
    operator = str(expr.get("operator") or "equals").lower()
    if operator not in _CONDITION_OPERATORS:
        raise ValueError(f"Unknown condition operator '{operator}'")
    left = _render_template(str(expr.get("left") or ""), context, execution_input)
    right = _render_template(str(expr.get("right") or ""), context, execution_input)
    if operator == "is_empty":
        result = left.strip() == ""
    elif operator == "is_not_empty":
        result = left.strip() != ""
    elif operator == "equals":
        result = left == right
    elif operator == "not_equals":
        result = left != right
    elif operator == "contains":
        result = right in left
    elif operator == "not_contains":
        result = right not in left
    elif operator == "starts_with":
        result = left.startswith(right)
    elif operator == "ends_with":
        result = left.endswith(right)
    else:
        try:
            left_num, right_num = float(left), float(right)
            numeric = True
        except (TypeError, ValueError):
            numeric = False
        if numeric:
            result = {
                "greater_than": left_num > right_num,
                "less_than": left_num < right_num,
                "greater_or_equal": left_num >= right_num,
                "less_or_equal": left_num <= right_num,
            }[operator]
        else:
            result = {
                "greater_than": left > right,
                "less_than": left < right,
                "greater_or_equal": left >= right,
                "less_or_equal": left <= right,
            }[operator]
    return result, {"left": left, "operator": operator, "right": right}


def _node_active(
    node_id: str,
    edges: list[dict],
    skipped: set,
    condition_results: dict,
    branch_results: dict | None = None,
    node: dict | None = None,
    context: dict | None = None,
) -> bool:
    """Decide whether a node runs, from its incoming edges.

    A node with no incoming edges always runs. Otherwise it runs when at
    least one incoming edge is live: its source ran, and the edge either
    carries no condition label or its label matches the source condition
    node's result. A join after a branch therefore runs when any branch
    reached it, and the untaken branch stays skipped.

    Labelled edges (``label``) come from switch nodes and router-mode
    agent nodes: the edge is live only when the source node's chosen
    label equals the edge label. An edge from the trigger is always
    live: the trigger payload is only seeded into the context when the
    run carries input, so a context check must not gate on it.

    A merge node with ``wait_for_all`` true is the exception to the
    any-live-edge rule: it runs once every wired branch has resolved,
    and a branch that was skipped counts as arrived empty (the merge
    runner already tolerates partial input), instead of holding the
    merge back forever. A branch whose source has not been decided
    yet still holds it back. With ``wait_for_all`` false the merge
    runs on the first live branch; the walker places it right after
    its first input, so later branches have not run yet when it fires.

    ``context`` (run outputs so far) is only consulted for plain
    edges: a source that has not produced output yet is not live.
    Callers that do not pass it keep the old behaviour.
    """
    branch_results = branch_results or {}
    incoming = [e for e in edges if e.get("target") == node_id]
    if not incoming:
        return True
    config = (node or {}).get("config") or {}
    if (node or {}).get("type") in ("merge",) and config.get("wait_for_all", True):
        # Synchronisation point: every wired branch must have resolved.
        # A skipped branch, or one whose condition/label did not match,
        # arrived empty; only a source that has not been decided yet
        # holds the merge back.
        for edge in incoming:
            source = edge.get("source")
            if source in skipped:
                continue
            label = edge.get("condition")
            if label is not None:
                if str(label).lower() in ("true", "false"):
                    if source not in condition_results:
                        return False
                    if condition_results.get(source) != (str(label).lower() == "true"):
                        continue
                continue
            edge_label = edge.get("label")
            if edge_label is not None:
                if source not in branch_results:
                    return False
                if branch_results.get(source) != str(edge_label):
                    continue
                continue
        return True
    for edge in incoming:
        source = edge.get("source")
        if source in skipped:
            continue
        if source == "trigger":
            return True
        label = edge.get("condition")
        if label is not None:
            if str(label).lower() in ("true", "false"):
                if condition_results.get(source) == (str(label).lower() == "true"):
                    return True
            continue
        edge_label = edge.get("label")
        if edge_label is not None:
            if branch_results.get(source) == str(edge_label):
                return True
            continue
        if context is not None and source not in context:
            continue
        return True
    return False


# Max sub-workflow nesting: A calling B calling A is caught by the chain
# check below, but a long chain still needs a hard stop.
MAX_SUB_WORKFLOW_DEPTH = 3
# Call-depth guard (plan section 6.3): one counter for orchestrator and
# sub-workflow calls, starting at 0 on the execution row. A call that
# would exceed the cap fails the node with this message.
MAX_CALL_DEPTH = 3
CALL_DEPTH_EXCEEDED_MESSAGE = (
    "call depth exceeded: a workflow cannot call a workflow that calls "
    "a workflow that calls an orchestrator"
)
# Max items a loop node iterates over in one run.
MAX_LOOP_ITEMS = 100
DEFAULT_LOOP_ITEMS = 10


async def _resolve_agent_by_name(db: AnyDB, workspace_id: str, name: str) -> dict | None:
    agents, _ = await agent_service.list_workspace_agents(db, workspace_id)
    return next((a for a in agents if (a.get("name") or "").lower() == (name or "").lower()), None)


async def _resolve_agent(
    db: AnyDB, workspace_id: str, name: str | None = None, agent_id: str | None = None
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


async def _resolve_tool(
    db: AnyDB, workspace_id: str, name: str | None = None, tool_id: str | None = None
) -> dict | None:
    """Resolve a workflow tool node through the one registry.

    ``tool_id`` first, then the node name as the migration fallback
    for workflows saved before nodes carried a ``tool_id``. Both refs
    go through ``tool_registry.resolve_tool``, so a renamed tool
    resolves by id and stops resolving by its old name, and a deleted
    tool resolves nowhere, identically in chat, workflow, and MCP.
    """
    from app.services import tool_registry

    if tool_id:
        tool = await tool_registry.resolve_tool(db, workspace_id, str(tool_id))
        if tool is not None:
            return tool
    if name:
        return await tool_registry.resolve_tool(db, workspace_id, name)
    return None


async def _execute_node_with_policy(
    db: AnyDB,
    workflow: dict,
    execution: dict,
    node: dict,
    context: dict,
    graph_nodes: dict,
    parent_node_id: str | None = None,
    depth: int = 0,
    workflow_chain: tuple = (),
    call_depth: int = 0,
    edges: list[dict] | None = None,
) -> dict:
    """Run one node with its retry and error policy.

    ``config.retry`` is ``{max_attempts, backoff_ms, backoff_factor}``
    (max_attempts 1 means no retry, the default). ``config.on_error``
    is ``stop`` (default: the failure fails the run),
    ``continue`` (the run carries on with ``{"error": ...}`` as the node
    output), or ``continue_with_default`` (the run carries on with
    ``config.default_output``). The attempt count lands on the node
    output and the graph node, so a retried node shows its work.
    """
    config = node.get("config") or {}
    retry = config.get("retry") or {}
    try:
        max_attempts = int(retry.get("max_attempts", 1))
    except (TypeError, ValueError):
        max_attempts = 1
    max_attempts = max(1, min(max_attempts, 5))
    try:
        backoff_ms = int(retry.get("backoff_ms", 500))
    except (TypeError, ValueError):
        backoff_ms = 500
    backoff_ms = max(0, min(backoff_ms, 60000))
    try:
        backoff_factor = float(retry.get("backoff_factor", 2.0))
    except (TypeError, ValueError):
        backoff_factor = 2.0
    backoff_factor = max(1.0, min(backoff_factor, 10.0))
    on_error = str(config.get("on_error") or "stop").lower()
    if on_error not in ("stop", "continue", "continue_with_default"):
        on_error = "stop"

    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            output = await _execute_workflow_node(
                db, workflow, execution, node, context, graph_nodes,
                parent_node_id=parent_node_id, depth=depth,
                workflow_chain=workflow_chain, call_depth=call_depth,
                edges=edges,
            )
            if attempt > 1:
                output["attempts"] = attempt
                await _annotate_node_attempts(db, graph_nodes.get(node.get("id")), output, attempt)
            return output
        except Exception as exc:  # noqa: BLE001 - policy decides, not the type
            last_exc = exc
            if attempt < max_attempts:
                await asyncio.sleep(backoff_ms * (backoff_factor ** (attempt - 1)) / 1000.0)

    error_text = str(last_exc) if last_exc is not None else "node failed"
    if on_error == "continue":
        output = {"error": error_text, "continued": True, "attempts": max_attempts}
        await _annotate_node_attempts(db, graph_nodes.get(node.get("id")), output, max_attempts)
        return output
    if on_error == "continue_with_default":
        output = dict(config.get("default_output") or {})
        output["continued"] = True
        output["attempts"] = max_attempts
        await _annotate_node_attempts(db, graph_nodes.get(node.get("id")), output, max_attempts)
        return output
    raise last_exc  # type: ignore[misc]


async def _annotate_node_attempts(
    db: AnyDB, gnode: dict | None, output: dict, attempts: int
) -> None:
    """Record the attempt count on a graph node without dropping its output."""
    if gnode is None:
        return
    merged = dict(gnode.get("output_data") or {})
    merged.update(output)
    merged["attempts"] = attempts
    try:
        await execution_graph_service.update_node_status(
            db, gnode, gnode.get("status") or NodeStatus.COMPLETED, output_data=merged
        )
    except Exception:  # noqa: BLE001 - annotation is best-effort
        logger.warning("could not annotate node attempts for %s", gnode.get("id"))


async def _execute_workflow_node(
    db: AnyDB,
    workflow: dict,
    execution: dict,
    node: dict,
    context: dict,
    graph_nodes: dict,
    parent_node_id: str | None = None,
    depth: int = 0,
    workflow_chain: tuple = (),
    call_depth: int = 0,
    edges: list[dict] | None = None,
) -> dict:
    """Execute a single DAG node; returns its output dict.

    ``parent_node_id`` links body nodes of a loop to the loop graph node.
    ``depth``/``workflow_chain`` bound sub-workflow nesting.
    ``call_depth`` counts orchestrator and sub-workflow calls on this
    chain (plan section 6.3); ``edges`` is the DAG's edge list, which
    router agents and transform nodes read.
    """
    ntype = (node.get("type") or "").lower()
    nname = node.get("name") or node.get("id")
    ws_id = workflow["workspace_id"]
    node_input = _node_input(node, context)
    config = node.get("config") or {}

    async def _fail_unresolved(node_type: NodeType, message: str) -> None:
        """A node whose agent/team/tool cannot be resolved still gets a
        graph row, marked failed with the reason, so the canvas and the
        trace show WHICH node failed instead of a run with no nodes.
        Without the row the run fails with an empty graph and the debug
        flow has nothing to point at (canvas C7)."""
        gnode = await execution_graph_service.create_node(
            db,
            execution["id"],
            node_type,
            node_name=nname,
            node_id=node.get("id"),
            parent_node_id=parent_node_id,
            input_data=node_input,
        )
        graph_nodes[node.get("id")] = gnode
        await execution_graph_service.update_node_status(
            db, gnode, NodeStatus.FAILED, error_message=message
        )

    if ntype in ("agent", "agent_call"):
        snap = ((execution.get("run_definition") or {}).get("agents") or {}).get(node.get("id"))
        if snap:
            # Frozen at run start: the agent as it was when the run began,
            # even if it was renamed or edited since.
            agent = dict(snap)
        else:
            agent = await _resolve_agent(db, ws_id, name=nname, agent_id=config.get("agent_id"))
        if agent is None:
            message = f"Agent '{nname}' not found in workspace"
            await _fail_unresolved(NodeType.AGENT_CALL, message)
            raise ValueError(message)
        from app.services import agent_service as _agent_service

        status_error = _agent_service.agent_status_error(agent)
        if status_error:
            await _fail_unresolved(NodeType.AGENT_CALL, status_error)
            raise ValueError(status_error)
        return await _run_workflow_agent(
            db, workflow, execution, node, agent, node_input, graph_nodes,
            context=context, parent_node_id=parent_node_id, edges=edges,
        )

    if ntype == "team":
        team = None
        team_id = node.get("team_id") or (node.get("config") or {}).get("team_id")
        if team_id:
            from app.services import agent_team_service

            team = await agent_team_service.get_team_by_id(db, str(team_id))
            if team is not None and str(team.get("workspace_id") or "") != str(ws_id):
                team = None
        if team is None:
            from app.services import agent_team_service

            team = await agent_team_service.get_team_by_name(db, ws_id, nname)
        if team is None:
            message = f"Team '{nname}' not found in workspace"
            await _fail_unresolved(NodeType.AGENT_CALL, message)
            raise ValueError(message)
        return await _run_workflow_team(
            db, workflow, execution, node, team, node_input, graph_nodes,
            parent_node_id=parent_node_id,
        )

    if ntype in ("tool", "tool_call", "webhook"):
        tool = await _resolve_tool(db, ws_id, name=nname, tool_id=config.get("tool_id"))
        if tool is None:
            message = f"Tool '{nname}' not found in workspace"
            await _fail_unresolved(NodeType.TOOL_CALL, message)
            raise ValueError(message)
        return await _run_workflow_tool(
            db, workflow, execution, node, tool, node_input, graph_nodes,
            parent_node_id=parent_node_id, context=context,
        )

    if ntype in ("approval_gate", "approval", "human_input"):
        return {"status": "awaiting_approval"}

    if ntype == "condition":
        return await _run_workflow_condition(
            db, execution, node, context, graph_nodes,
            parent_node_id=parent_node_id,
        )

    if ntype == "switch":
        return await _run_workflow_switch(
            db, execution, node, context, graph_nodes,
            parent_node_id=parent_node_id,
        )

    if ntype == "merge":
        return await _run_workflow_merge(
            db, execution, node, context, graph_nodes,
            parent_node_id=parent_node_id, edges=edges,
        )

    if ntype == "orchestrator":
        return await _run_workflow_orchestrator(
            db, workflow, execution, node, node_input, graph_nodes,
            parent_node_id=parent_node_id, call_depth=call_depth,
            context=context,
        )

    if ntype == "guardrail":
        return await _run_workflow_guardrail(
            db, execution, node, node_input, graph_nodes,
            parent_node_id=parent_node_id,
        )

    if ntype == "transform":
        return await _run_workflow_transform(
            db, execution, node, context, graph_nodes,
            parent_node_id=parent_node_id, edges=edges, workflow=workflow,
        )

    if ntype == "wait":
        return await _run_workflow_wait(
            db, execution, node, graph_nodes,
            parent_node_id=parent_node_id,
        )

    if ntype == "deliver":
        return await _run_workflow_deliver(
            db, workflow, execution, node, context, graph_nodes,
            parent_node_id=parent_node_id,
        )

    if ntype == "artifact":
        return await _run_workflow_artifact(
            db, workflow, execution, node, context, graph_nodes,
            parent_node_id=parent_node_id,
        )

    if ntype in ("loop", "iteration"):
        return await _run_workflow_loop(
            db, workflow, execution, node, context, graph_nodes,
            parent_node_id=parent_node_id, depth=depth,
            call_depth=call_depth,
        )

    if ntype in ("sub_workflow", "subworkflow", "workflow"):
        return await _run_workflow_sub_workflow(
            db, workflow, execution, node, node_input, graph_nodes,
            parent_node_id=parent_node_id, depth=depth,
            workflow_chain=workflow_chain, call_depth=call_depth,
        )

    if ntype == "prompt":
        return await _run_workflow_prompt(
            db, execution, node, context, graph_nodes,
            parent_node_id=parent_node_id, workspace_id=str(ws_id),
        )

    # Unknown/pass-through node types: mark skipped and pass input through.
    gnode = await execution_graph_service.create_node(
        db, execution["id"], NodeType.FUNCTION, node_name=nname,
        node_id=node.get("id"),
        parent_node_id=parent_node_id, input_data=node_input,
    )
    await execution_graph_service.update_node_status(
        db, gnode, NodeStatus.SKIPPED, output_data={"type": ntype or "unknown"}
    )
    graph_nodes[node.get("id")] = gnode
    return {"type": ntype or "unknown", "input": node_input}


async def _run_workflow_condition(
    db: AnyDB,
    execution: dict,
    node: dict,
    context: dict,
    graph_nodes: dict,
    parent_node_id: str | None = None,
) -> dict:
    """Evaluate a condition node and record its branch decision."""
    config = node.get("config") or {}
    expression = config.get("expression", config.get("condition", ""))
    gnode = await execution_graph_service.create_node(
        db,
        execution["id"],
        NodeType.CONDITION,
        node_name=node.get("name") or node.get("id"),
        node_id=node.get("id"),
        parent_node_id=parent_node_id,
        input_data={"expression": expression},
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()
    try:
        result, detail = _eval_condition(expression, context, execution.get("input_data"))
    except Exception as exc:
        await execution_graph_service.update_node_status(
            db, gnode, NodeStatus.FAILED, error_message=str(exc),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise
    output = {"result": result, **detail}
    await execution_graph_service.update_node_status(
        db, gnode, NodeStatus.COMPLETED, output_data=output,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return output


async def _run_workflow_switch(
    db: AnyDB,
    execution: dict,
    node: dict,
    context: dict,
    graph_nodes: dict,
    parent_node_id: str | None = None,
) -> dict:
    """Evaluate a switch node: first case whose expression is true wins.

    The chosen label is stored on the output (and in the run context),
    so the walker follows the edge carrying that label; no case
    matching means the ``default`` edge. Each case is evaluated with
    the same expression language as condition nodes.
    """
    config = node.get("config") or {}
    cases = config.get("cases") or []
    gnode = await execution_graph_service.create_node(
        db,
        execution["id"],
        NodeType.SWITCH,
        node_name=node.get("name") or node.get("id"),
        node_id=node.get("id"),
        parent_node_id=parent_node_id,
        input_data={"cases": [str(c.get("label")) for c in cases if isinstance(c, dict)]},
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()
    try:
        matched: str | None = None
        evaluated: list[dict] = []
        for case in cases:
            if not isinstance(case, dict):
                continue
            label = str(case.get("label") or "")
            result, detail = _eval_condition(
                case.get("expression"), context, execution.get("input_data")
            )
            evaluated.append({"label": label, "result": result, **detail})
            if result and matched is None:
                matched = label
        label = matched if matched is not None else str(config.get("default") or "default")
    except Exception as exc:
        await execution_graph_service.update_node_status(
            db, gnode, NodeStatus.FAILED, error_message=str(exc),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise
    output = {"label": label, "matched_case": matched, "cases": evaluated}
    await execution_graph_service.update_node_status(
        db, gnode, NodeStatus.COMPLETED, output_data=output,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return output


async def _run_workflow_merge(
    db: AnyDB,
    execution: dict,
    node: dict,
    context: dict,
    graph_nodes: dict,
    parent_node_id: str | None = None,
    edges: list[dict] | None = None,
) -> dict:
    """Combine branch outputs: append stacks, zip pairs by position,
    join matches on a field. Which branches are present is decided by
    the walker (``wait_for_all``); this runner merges what arrived.
    """
    config = node.get("config") or {}
    mode = str(config.get("mode") or "append").lower()
    gnode = await execution_graph_service.create_node(
        db,
        execution["id"],
        NodeType.MERGE,
        node_name=node.get("name") or node.get("id"),
        node_id=node.get("id"),
        parent_node_id=parent_node_id,
        input_data={"mode": mode},
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()
    try:
        sources = [e.get("source") for e in (edges or []) if e.get("target") == node.get("id")]
        inputs = []
        for source in sources:
            output = context.get(source)
            if not isinstance(output, dict) or output.get("skipped"):
                continue
            items = output.get("items") if isinstance(output.get("items"), list) else None
            inputs.append(items if items is not None else output)
        if mode == "append":
            items: list = []
            for value in inputs:
                if isinstance(value, list):
                    items.extend(value)
                else:
                    items.append(value)
            output = {"mode": "append", "items": items, "count": len(items)}
        elif mode == "zip":
            lists = [v if isinstance(v, list) else [v] for v in inputs]
            zipped = [list(row) for row in zip(*lists)] if lists else []
            output = {"mode": "zip", "items": zipped, "count": len(zipped)}
        elif mode == "join":
            join_key = str(config.get("join_key") or "")
            if not join_key:
                raise ValueError("Merge node in join mode needs config.join_key")
            joined: list = []
            for value in inputs:
                rows = value if isinstance(value, list) else [value]
                if not joined:
                    joined = [{join_key: r.get(join_key) if isinstance(r, dict) else None, "left": r} for r in rows]
                    continue
                by_key = {}
                for row in rows:
                    key = row.get(join_key) if isinstance(row, dict) else None
                    by_key.setdefault(key, []).append(row)
                next_joined = []
                for entry in joined:
                    for match in by_key.get(entry.get(join_key), []):
                        merged = dict(entry)
                        merged["right"] = match
                        next_joined.append(merged)
                joined = next_joined
            output = {"mode": "join", "join_key": join_key, "items": joined, "count": len(joined)}
        else:
            raise ValueError(f"Unknown merge mode '{mode}'")
    except Exception as exc:
        await execution_graph_service.update_node_status(
            db, gnode, NodeStatus.FAILED, error_message=str(exc),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise
    await execution_graph_service.update_node_status(
        db, gnode, NodeStatus.COMPLETED, output_data=output,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return output


async def _run_workflow_orchestrator(
    db: AnyDB,
    workflow: dict,
    execution: dict,
    node: dict,
    node_input: dict,
    graph_nodes: dict,
    parent_node_id: str | None = None,
    call_depth: int = 0,
    context: dict | None = None,
) -> dict:
    """Run an orchestrator as one node, with the call-depth guard.

    The parent run row is created first (background-mode pattern) and
    passed as ``existing_run``, so the run id is known before the run
    starts and the child runs carry it as ``parent_run_id``. Until T7
    lands its one run record, the parent row is the orchestrator's own
    run row, not the workflow execution row.
    """
    from app.services import orchestrator_runner, orchestrator_service

    config = node.get("config") or {}
    orchestrator_id = config.get("orchestrator_id")
    if not orchestrator_id:
        raise ValueError("Orchestrator node needs config.orchestrator_id")
    if call_depth >= MAX_CALL_DEPTH:
        raise ValueError(CALL_DEPTH_EXCEEDED_MESSAGE)
    orchestrator = await orchestrator_service.get_orchestrator_by_id(db, str(orchestrator_id))
    if orchestrator is None or str(orchestrator.get("workspace_id") or "") != str(workflow["workspace_id"]):
        raise ValueError(f"Orchestrator '{orchestrator_id}' not found in workspace")
    # Input templates render against the run context, like agent node
    # prompts do: {{upstream.output}} and {{trigger.form.name}} resolve
    # instead of reaching the orchestrator as literal braces.
    input_text = _render_template(
        str(config.get("input") or ""), context or {}, execution.get("input_data")
    ) if config.get("input") else _user_text_from_input(node_input)
    gnode = await execution_graph_service.create_node(
        db,
        execution["id"],
        NodeType.ORCHESTRATOR,
        node_name=orchestrator.get("name") or node.get("name") or node.get("id"),
        node_id=node.get("id"),
        parent_node_id=parent_node_id,
        input_data=node_input,
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()
    try:
        supervisor, members = await orchestrator_runner._load_orchestrator_agents(db, orchestrator)
        # The parent run row's agent is the supervisor when one is set,
        # else the first member, same as run_orchestrator picks it.
        run_agent = supervisor or (members[0]["agent"] if members else None)
        if run_agent is None:
            raise ValueError("Orchestrator has no supervisor agent and no members")
        parent_run = await run_store.create_run(
            db, run_agent, input_text,
            session_id=f"workflow-{execution['id']}",
            execution_id=str(execution["id"]),
            # The parent run links back to this workflow execution,
            # like agent-node child runs do, so the finish totals
            # find it (and its members) instead of losing the whole
            # node spend.
            parent_run_id=str(execution["id"]),
            orchestrator_id=str(orchestrator["id"]),
            trigger_source="workflow",
        )
        result = await orchestrator_runner.run_orchestrator(
            db, orchestrator, input_text,
            session_id=f"workflow-{execution['id']}",
            existing_run=parent_run,
            trigger_source="workflow",
            max_handoffs=config.get("max_handoffs"),
        )
        if result.get("status") != "completed":
            raise ValueError(result.get("error") or "orchestrator run failed")
    except Exception as exc:
        await execution_graph_service.update_node_status(
            db, gnode, NodeStatus.FAILED, error_message=str(exc),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise
    total_usage = result.get("total_usage") or result.get("usage") or {}
    output = {
        "orchestrator_run_id": result.get("orchestrator_run_id") or result.get("run_id"),
        "run_id": result.get("run_id"),
        "orchestrator_id": str(orchestrator["id"]),
        "strategy": result.get("strategy"),
        "status": result.get("status"),
        "output": result.get("output"),
        "handoffs": result.get("handoffs"),
        "usage": total_usage,
    }
    # The graph node carries the node spend (parent plus members),
    # like agent and team nodes do, so the trace shows it. The
    # finish totals count this spend once via the linked parent run
    # below, never via this row (see _workflow_finish_totals).
    await execution_graph_service.update_node_status(
        db, gnode, NodeStatus.COMPLETED, output_data=output,
        duration_ms=int((time.monotonic() - started) * 1000),
        prompt_tokens=total_usage.get("prompt_tokens", 0),
        completion_tokens=total_usage.get("completion_tokens", 0),
        cost_usd=total_usage.get("cost_usd") or 0.0,
    )
    return output


async def _workflow_linked_run_ids(db: AnyDB, execution: dict) -> set[str]:
    """Run ids whose ledger spend belongs to one workflow execution.

    Agent-node child runs link by ``parent_run_id``, and an
    orchestrator parent run lists its members in ``child_run_ids``,
    but the members' ledger rows carry ``execution_id`` equal to
    their own run id, not the workflow execution id. Team node
    parents are not linked by ``parent_run_id`` at all, so their ids
    come from the graph node outputs instead. Any caller summing
    ledger rows by ``execution_id`` alone misses all of that spend.
    """
    run_ids: set[str] = set()
    try:
        page = 1
        while True:
            children, _total = await run_store.list_runs(
                db, parent_run_id=str(execution["id"]), page=page, page_size=100,
            )
            if not children:
                break
            for child in children:
                run_ids.add(str(child["id"]))
                for member_id in child.get("child_run_ids") or []:
                    run_ids.add(str(member_id))
            if len(children) < 100:
                break
            page += 1
    except Exception:  # noqa: BLE001 - a failed lookup leaves the ids empty
        pass
    try:
        nodes = await execution_graph_service.list_execution_nodes(db, execution["id"])
    except Exception:  # noqa: BLE001 - a failed lookup leaves the ids empty
        nodes = []
    for gnode in nodes:
        output = gnode.get("output_data") or {}
        for key in ("team_run_id", "orchestrator_run_id", "run_id"):
            node_run_id = output.get(key)
            if not node_run_id:
                continue
            run_ids.add(str(node_run_id))
            try:
                node_run = await run_store.get_run(db, str(node_run_id))
            except Exception:  # noqa: BLE001 - a missing run row adds no members
                node_run = None
            if node_run is not None:
                for member_id in node_run.get("child_run_ids") or []:
                    run_ids.add(str(member_id))
    return run_ids


async def _workflow_ledger_spend(db: AnyDB, execution: dict) -> tuple[float, int]:
    """(cost, tokens) for one workflow execution from the one ledger.

    Rows stamped with the workflow execution id plus rows stamped
    with any linked run id (see :func:`_workflow_linked_run_ids`),
    each row counted once: an orchestrator parent row matches both
    joins, and a member row matches only its own trace id.
    """
    seen: set = set()
    cost = 0.0
    tokens = 0

    def _add(rows) -> None:
        nonlocal cost, tokens
        for row in rows:
            key = row.get("id") if row.get("id") is not None else id(row)
            if key in seen:
                continue
            seen.add(key)
            # Failed provider attempts are not spend: their rows carry
            # estimated tokens for a call that never happened.
            if row.get("is_error"):
                continue
            cost += float(row.get("cost_usd") or 0.0)
            tokens += int(row.get("total_tokens") or 0)

    _add(db.query(mcp_service.LLM_CALLS, "execution_id", str(execution["id"])))
    for run_id in await _workflow_linked_run_ids(db, execution):
        _add(db.query(mcp_service.LLM_CALLS, "trace_id", run_id))
    return round(cost, 8), tokens


async def _run_workflow_guardrail(
    db: AnyDB,
    execution: dict,
    node: dict,
    node_input: dict,
    graph_nodes: dict,
    parent_node_id: str | None = None,
) -> dict:
    """Check the run's spend so far (and its input) against the caps.

    The spend comes from the one ledger: rows stamped with this
    execution id plus rows stamped with any run linked to it
    (orchestrator and team node parents and their members, whose
    rows carry their own run id), so the node and the Dashboard
    always agree. A hit fails the node with a clear status, which
    fails the run.
    """
    config = node.get("config") or {}
    gnode = await execution_graph_service.create_node(
        db,
        execution["id"],
        NodeType.GUARDRAIL,
        node_name=node.get("name") or node.get("id"),
        node_id=node.get("id"),
        parent_node_id=parent_node_id,
        input_data=node_input,
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()
    try:
        cost_so_far, tokens_so_far = await _workflow_ledger_spend(db, execution)
        max_cost = config.get("max_cost_usd")
        if max_cost is not None and cost_so_far > float(max_cost):
            raise ValueError(
                f"Guardrail stopped the run: spend ${cost_so_far:.4f} exceeds "
                f"the ${float(max_cost):.4f} cap on node '{node.get('name') or node.get('id')}'"
            )
        max_tokens = config.get("max_tokens")
        if max_tokens is not None and tokens_so_far > int(max_tokens):
            raise ValueError(
                f"Guardrail stopped the run: {tokens_so_far} tokens exceed "
                f"the {int(max_tokens)} cap on node '{node.get('name') or node.get('id')}'"
            )
        if config.get("block_on_pii"):
            findings = [
                f for f in guardrails.scan_text(json.dumps(node_input, default=str))
                if f.get("kind") == "pii"
            ]
            if findings:
                details = "; ".join(sorted({f.get("detail") or "pii" for f in findings}))
                raise ValueError(
                    "Guardrail stopped the run: input contains blocked "
                    f"personal data ({details})"
                )
    except Exception as exc:
        await execution_graph_service.update_node_status(
            db, gnode, NodeStatus.FAILED, error_message=str(exc),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise
    output = {
        "passed": True,
        "cost_usd_so_far": cost_so_far,
        "tokens_so_far": tokens_so_far,
    }
    await execution_graph_service.update_node_status(
        db, gnode, NodeStatus.COMPLETED, output_data=output,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return output


async def _run_workflow_transform(
    db: AnyDB,
    execution: dict,
    node: dict,
    context: dict,
    graph_nodes: dict,
    parent_node_id: str | None = None,
    edges: list[dict] | None = None,
    workflow: dict | None = None,
) -> dict:
    """Set fields from templates. ``drop_others`` drops the rest of the
    input; otherwise the new fields merge over it. The input is the
    node's configured input, or the single upstream node's output when
    the node has no input config.

    C8 (plan 6.2): the fields this node sets are the only writes to flow
    state and workflow static state. A field whose key is declared in
    ``dag_definition.state_keys`` updates the run context, so downstream
    nodes read it as ``{{state.key}}``. With ``write_static`` the same
    fields persist across runs as ``{{static.key}}``. Only the fields
    the node sets are written, never the passthrough input.
    """
    config = node.get("config") or {}
    fields = config.get("fields") or []
    if isinstance(fields, dict):
        # The inspector JSON box invites {"qa": "ok"} (#488); the
        # stored shape is a key/value list. Accept the object form
        # instead of silently setting nothing.
        fields = [{"key": k, "value": v} for k, v in fields.items()]
    base: dict = {}
    raw_input = config.get("input") or config.get("params")
    if raw_input:
        base = dict(_node_input(node, context))
    else:
        sources = [e.get("source") for e in (edges or []) if e.get("target") == node.get("id")]
        for source in sources:
            upstream = context.get(source)
            if isinstance(upstream, dict) and not upstream.get("skipped"):
                base = dict(upstream)
                break
    gnode = await execution_graph_service.create_node(
        db,
        execution["id"],
        NodeType.TRANSFORM,
        node_name=node.get("name") or node.get("id"),
        node_id=node.get("id"),
        parent_node_id=parent_node_id,
        input_data=base,
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()
    try:
        output: dict = {} if config.get("drop_others") else dict(base)
        written: dict = {}
        for field in fields:
            if not isinstance(field, dict) or not field.get("key"):
                continue
            value = field.get("value")
            if isinstance(value, str):
                value = _render_template(value, context, execution.get("input_data"))
            output[str(field["key"])] = value
            written[str(field["key"])] = value
        dag = (execution.get("run_definition") or {}).get("dag_definition") or (
            (workflow or {}).get("dag_definition") or {}
        )
        declared = workflow_service.declared_state_types(dag)
        if declared:
            state = context.setdefault("state", {})
            if isinstance(state, dict):
                for key, value in written.items():
                    if key in declared:
                        ok, stored, error = workflow_service.coerce_state_value(
                            key, declared[key], value
                        )
                        if not ok:
                            raise ValueError(error)
                        state[key] = stored
                        written[key] = stored
                        output[key] = stored
        if config.get("write_static") and workflow is not None:
            # A failed write fails the node: the run must not claim the
            # value persisted when it did not. Fields already written
            # stay written; the error names the key that refused. A
            # write is visible to later nodes in the same run through
            # the context copy, and to later runs through the store.
            for key, value in written.items():
                workflow_service.set_workflow_static(
                    db, str(workflow.get("id")), key, value
                )
                static = context.setdefault("static", {})
                if isinstance(static, dict):
                    static[key] = value
    except Exception as exc:
        await execution_graph_service.update_node_status(
            db, gnode, NodeStatus.FAILED, error_message=str(exc),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise
    await execution_graph_service.update_node_status(
        db, gnode, NodeStatus.COMPLETED, output_data=output,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return output


async def _run_workflow_wait(
    db: AnyDB,
    execution: dict,
    node: dict,
    graph_nodes: dict,
    parent_node_id: str | None = None,
) -> dict:
    """Pause the run for ``seconds`` (max 3600) or until ``until``.

    The deadline is persisted on the execution snapshot before
    sleeping, so a deploy or restart mid-wait resumes from the
    remaining time instead of re-waiting the full duration. The
    deadline is cleared when the wait completes, so a loop that
    re-enters the node waits the full duration again.
    """
    config = node.get("config") or {}
    seconds = config.get("seconds")
    delay: float | None = None
    if seconds is not None:
        delay = float(seconds)
    elif config.get("until"):
        try:
            until = datetime.fromisoformat(str(config["until"]).replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("Wait node until must be an ISO time")
        if until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)
        delay = max(0.0, (until - datetime.now(timezone.utc)).total_seconds())
    if delay is None:
        raise ValueError("Wait node needs config.seconds or config.until")
    delay = min(delay, 3600.0)
    # Key includes the parent graph node so two loops with a same-id
    # wait node in their bodies do not share one deadline.
    wait_key = f"{parent_node_id}:{node.get('id')}" if parent_node_id else str(node.get("id"))
    fresh = await workflow_service.get_execution(db, execution["id"])
    if fresh is not None:
        execution = fresh
    snapshot = dict(execution.get("snapshot") or {})
    waits = dict(snapshot.get("waits") or {})
    stored_deadline = waits.get(wait_key)
    if stored_deadline:
        try:
            deadline = datetime.fromisoformat(str(stored_deadline).replace("Z", "+00:00"))
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=timezone.utc)
            delay = max(0.0, (deadline - datetime.now(timezone.utc)).total_seconds())
        except ValueError:
            # Corrupt stored deadline: fall through to a fresh full wait.
            stored_deadline = None
    if not stored_deadline:
        deadline = datetime.now(timezone.utc) + timedelta(seconds=delay)
        waits[wait_key] = deadline.isoformat()
        snapshot["waits"] = waits
        execution["snapshot"] = snapshot
        db.set(workflow_service.WORKFLOW_EXECUTIONS, execution["id"], execution)
    gnode = await execution_graph_service.create_node(
        db,
        execution["id"],
        NodeType.WAIT,
        node_name=node.get("name") or node.get("id"),
        node_id=node.get("id"),
        parent_node_id=parent_node_id,
        input_data={"seconds": delay},
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()
    await asyncio.sleep(delay)
    output = {"waited_seconds": round(delay, 3)}
    await execution_graph_service.update_node_status(
        db, gnode, NodeStatus.COMPLETED, output_data=output,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    # Wait done: drop the deadline so a later re-entry (next loop
    # iteration) starts a fresh wait instead of reusing an expired one.
    fresh = await workflow_service.get_execution(db, execution["id"])
    if fresh is not None:
        snapshot = dict(fresh.get("snapshot") or {})
        waits = dict(snapshot.get("waits") or {})
        if wait_key in waits:
            del waits[wait_key]
            snapshot["waits"] = waits
            fresh["snapshot"] = snapshot
            db.set(workflow_service.WORKFLOW_EXECUTIONS, fresh["id"], fresh)
    return output


async def _run_workflow_deliver(
    db: AnyDB,
    workflow: dict,
    execution: dict,
    node: dict,
    context: dict,
    graph_nodes: dict,
    parent_node_id: str | None = None,
) -> dict:
    """Deliver the run's output: Slack, email, webhook, artifact, reply.

    Slack reuses the slack-notify builtin, email the send-email
    builtin (refused at validation when SMTP is not configured),
    webhook posts once with HMAC signing when the workspace has a
    webhook subscription for the target URL, artifact writes a row
    carrying the run id, reply sets the node's output for the caller.
    """
    from app.schemas.artifact import ArtifactCreate
    from app.services import artifact_service, outbound_webhooks
    from app.services.webhook_debugger import _is_safe_url

    config = node.get("config") or {}
    channel = str(config.get("channel") or "").lower()
    target = str(config.get("target") or "").strip()
    message = _render_template(
        str(config.get("message") or ""), context, execution.get("input_data")
    )
    is_test = bool(execution.get("is_test"))
    gnode = await execution_graph_service.create_node(
        db,
        execution["id"],
        NodeType.DELIVER,
        node_name=node.get("name") or node.get("id"),
        node_id=node.get("id"),
        parent_node_id=parent_node_id,
        input_data={"channel": channel, "target": target},
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()
    try:
        ws_id = str(workflow.get("workspace_id") or "")
        # Test runs (plan 7.3): a delivery goes to the node's test_target
        # when one is set; otherwise the node is skipped and marked so -
        # a test run never delivers to the real target. The one exception
        # is the per-run override from the test drawer (canvas C7):
        # deliver_for_real sends slack/webhook to the real target, and
        # email only to the address the user typed in the drawer.
        via_test_target = False
        skipped = None
        if is_test and channel in ("slack", "webhook", "email"):
            if bool(execution.get("deliver_for_real")):
                if channel == "email":
                    override_to = str(execution.get("deliver_email_to") or "").strip()
                    if override_to:
                        target = override_to
                    else:
                        skipped = {
                            "channel": channel,
                            "target": target,
                            "delivered": False,
                            "skipped_in_test": True,
                            "reason": "No override address typed in the test drawer; skipped in test run",
                        }
            else:
                test_target = str(config.get("test_target") or "").strip()
                if test_target:
                    target = test_target
                    via_test_target = True
                else:
                    skipped = {
                        "channel": channel,
                        "target": target,
                        "delivered": False,
                        "skipped_in_test": True,
                        "reason": "No test target set on this node; skipped in test run",
                    }
        if skipped is not None:
            output = skipped
        elif channel == "slack":
            if not _is_safe_url(target):
                raise ValueError(f"Deliver target URL is not safe: {target}")
            result = await builtin_tools.execute_builtin(
                {"slug": "slack-notify", "parameters": {"webhook_url": target}},
                {"message": message}, db, ws_id,
            )
            if not result.get("ok"):
                raise ValueError(str(result.get("error") or "Slack delivery failed"))
            output = {"channel": "slack", "target": target, "delivered": True, "status_code": (result.get("data") or {}).get("status_code")}
        elif channel == "email":
            result = await builtin_tools.execute_builtin(
                {"slug": "send-email"},
                {"to": target, "subject": str(config.get("subject") or "AgentOS workflow delivery"), "message": message},
                db, ws_id,
            )
            if not result.get("ok"):
                raise ValueError(str(result.get("error") or "Email delivery failed"))
            output = {"channel": "email", "target": target, "delivered": True}
        elif channel == "webhook":
            if not _is_safe_url(target):
                raise ValueError(f"Deliver target URL is not safe: {target}")
            payload = {
                "message": message,
                "workflow_id": str(workflow.get("id") or ""),
                "execution_id": str(execution["id"]),
                "node_id": str(node.get("id") or ""),
            }
            body = json.dumps(payload).encode()
            headers = {"Content-Type": "application/json"}
            secret = None
            for sub in db.query(outbound_webhooks.SUBSCRIPTIONS, "workspace_id", ws_id):
                if sub.get("active") and str(sub.get("url") or "") == target and sub.get("secret"):
                    secret = sub["secret"]
                    break
            if secret:
                import time as _time

                headers["X-AgentOS-Signature"] = outbound_webhooks.sign_payload(
                    secret, int(_time.time()), body
                )
            pinned = pinned_target(target)
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                resp = await client.post(
                    pinned.url, content=body,
                    headers={**headers, **pinned.headers},
                    extensions=pinned.extensions or None,
                )
            if resp.status_code >= 400:
                raise ValueError(f"Webhook delivery answered {resp.status_code}")
            output = {"channel": "webhook", "target": target, "delivered": True, "status_code": resp.status_code}
        elif channel == "artifact":
            artifact = await artifact_service.create_artifact(
                db, ws_id,
                ArtifactCreate(
                    name=target,
                    content_type="text/plain",
                    metadata={
                        "run_id": str(execution["id"]),
                        "execution_id": str(execution["id"]),
                        "node_id": str(node.get("id") or ""),
                        "workflow_id": str(workflow.get("id") or ""),
                        "test": bool(is_test),
                    },
                ),
                data=message.encode(),
            )
            output = {"channel": "artifact", "target": target, "delivered": True, "artifact_id": str(artifact["id"])}
        elif channel == "reply":
            output = {"channel": "reply", "reply": message, "delivered": True}
        else:
            raise ValueError(f"Unknown deliver channel '{channel}'")
        if via_test_target:
            output["delivered_via_test_target"] = True
    except Exception as exc:
        await execution_graph_service.update_node_status(
            db, gnode, NodeStatus.FAILED, error_message=str(exc),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise
    await execution_graph_service.update_node_status(
        db, gnode, NodeStatus.COMPLETED, output_data=output,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return output


async def _run_workflow_artifact(
    db: AnyDB,
    workflow: dict,
    execution: dict,
    node: dict,
    context: dict,
    graph_nodes: dict,
    parent_node_id: str | None = None,
) -> dict:
    """Save a chosen value as an artifact row (L28, explicit save step).

    The ``value`` config is a template over the run context, so a node
    can save an upstream node's output (``{{a1.output}}``) or a literal.
    A non-string value is JSON-encoded. The row carries ``run_id`` set
    to the execution id, the same link the deliver channel's artifact
    rows use, so Artifacts traces back to the workflow run.
    """
    from app.schemas.artifact import ArtifactCreate
    from app.services import artifact_service

    config = node.get("config") or {}
    name = _render_template(
        str(config.get("name") or "workflow-output"),
        context, execution.get("input_data"),
    ).strip() or "workflow-output"
    raw_value = config.get("value")
    if isinstance(raw_value, str):
        value = _render_template(raw_value, context, execution.get("input_data"))
    elif raw_value is None:
        value = ""
    else:
        value = json.dumps(raw_value, default=str)
    content_type = str(config.get("content_type") or "text/plain").strip() or "text/plain"
    gnode = await execution_graph_service.create_node(
        db,
        execution["id"],
        NodeType.ARTIFACT,
        node_name=node.get("name") or node.get("id"),
        node_id=node.get("id"),
        parent_node_id=parent_node_id,
        input_data={"name": name, "content_type": content_type},
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()
    try:
        ws_id = str(workflow.get("workspace_id") or "")
        if value == "":
            raise ValueError("Artifact node needs a value to save")
        data = value.encode("utf-8")
        artifact = await artifact_service.create_artifact(
            db, ws_id,
            ArtifactCreate(
                name=name,
                content_type=content_type,
                metadata={
                    "source": "workflow-artifact-node",
                    "run_id": str(execution["id"]),
                    "execution_id": str(execution["id"]),
                    "node_id": str(node.get("id") or ""),
                    "workflow_id": str(workflow.get("id") or ""),
                },
                run_id=str(execution["id"]),
            ),
            data=data,
        )
        output = {
            "artifact_id": str(artifact["id"]),
            "name": name,
            "content_type": content_type,
            "size_bytes": len(data),
        }
    except Exception as exc:
        await execution_graph_service.update_node_status(
            db, gnode, NodeStatus.FAILED, error_message=str(exc),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise
    await execution_graph_service.update_node_status(
        db, gnode, NodeStatus.COMPLETED, output_data=output,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return output


async def _run_workflow_prompt(
    db: AnyDB,
    execution: dict,
    node: dict,
    context: dict,
    graph_nodes: dict,
    parent_node_id: str | None = None,
    workspace_id: str | None = None,
) -> dict:
    """Render a prompt node: a stored prompt version, or an inline template.

    The version used is recorded on the output and the graph node, so the
    run shows exactly which prompt version produced its text.
    """
    from app.services import prompt_service

    config = node.get("config") or {}
    gnode = await execution_graph_service.create_node(
        db,
        execution["id"],
        NodeType.PROMPT,
        node_name=node.get("name") or node.get("id"),
        node_id=node.get("id"),
        parent_node_id=parent_node_id,
        input_data={"prompt_id": config.get("prompt_id"), "version": config.get("version")},
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()
    try:
        prompt_id = config.get("prompt_id")
        if prompt_id:
            snap = ((execution.get("run_definition") or {}).get("prompts") or {}).get(node.get("id"))
            if snap and snap.get("content") is not None and not config.get("version"):
                # Frozen at run start: the current version then, not now.
                text = _render_template(
                    snap["content"], context, execution.get("input_data")
                )
                used_version = snap.get("version") or 0
                output = {
                    "text": text,
                    "prompt_id": str(snap.get("prompt_id") or prompt_id),
                    "prompt_name": snap.get("name"),
                    "version": used_version,
                }
            else:
                prompt = await prompt_service.get_prompt_by_id(db, str(prompt_id))
                if prompt is None or not (
                    str(prompt.get("workspace_id") or "") == str(workspace_id or "")
                    or prompt.get("is_public")
                ):
                    raise ValueError(f"Prompt '{prompt_id}' not found")
                version = config.get("version")
                variables = {
                    key: value
                    for key, value in _flatten_template_vars(context, execution.get("input_data")).items()
                }
                text = await prompt_service.render_prompt(db, prompt, variables, version=version)
                used_version = version or prompt.get("current_version") or 0
                output = {
                    "text": text,
                    "prompt_id": str(prompt["id"]),
                    "prompt_name": prompt.get("name"),
                    "version": used_version,
                }
        elif config.get("prompt"):
            text = _render_template(str(config["prompt"]), context, execution.get("input_data"))
            output = {"text": text, "prompt_id": None, "version": None}
        else:
            raise ValueError("Prompt node needs config.prompt_id or an inline config.prompt")
    except Exception as exc:
        await execution_graph_service.update_node_status(
            db, gnode, NodeStatus.FAILED, error_message=str(exc),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise
    await execution_graph_service.update_node_status(
        db, gnode, NodeStatus.COMPLETED, output_data=output,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return output


async def _run_workflow_loop(
    db: AnyDB,
    workflow: dict,
    execution: dict,
    node: dict,
    context: dict,
    graph_nodes: dict,
    parent_node_id: str | None = None,
    depth: int = 0,
    call_depth: int = 0,
) -> dict:
    """Run a loop node: its body DAG once per item, with a hard item cap.

    Body nodes attach to this run's trace with this node as parent, so the
    trace reads as one loop with one row per iteration step.
    """
    config = node.get("config") or {}
    body_nodes = config.get("nodes") or []
    body_edges = config.get("edges") or []
    if not body_nodes:
        raise ValueError("Loop node needs a body: config.nodes with at least one node")
    items_ref = config.get("items")
    if items_ref is None:
        raise ValueError("Loop node needs config.items: a {{node.field}} ref or a list")
    if isinstance(items_ref, str):
        resolved = _render_template(items_ref, context, execution.get("input_data"))
        try:
            items = json.loads(resolved)
        except Exception:
            items = [resolved]
    else:
        items = items_ref
    if not isinstance(items, list):
        items = [items]
    max_items = config.get("max_items", DEFAULT_LOOP_ITEMS)
    try:
        max_items = int(max_items)
    except (TypeError, ValueError):
        raise ValueError("Loop node max_items must be a number")
    if max_items < 1 or max_items > MAX_LOOP_ITEMS:
        raise ValueError(f"Loop node max_items must be between 1 and {MAX_LOOP_ITEMS}")
    if len(items) > max_items:
        raise ValueError(
            f"Loop node has {len(items)} items, over the max_items cap of {max_items}"
        )
    item_var = config.get("item_var") or "item"

    gnode = await execution_graph_service.create_node(
        db,
        execution["id"],
        NodeType.LOOP,
        node_name=node.get("name") or node.get("id"),
        node_id=node.get("id"),
        parent_node_id=parent_node_id,
        input_data={"items": items_ref, "item_var": item_var, "item_count": len(items)},
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()
    results: list = []
    try:
        for index, item in enumerate(items):
            iteration_context = dict(context)
            iteration_context[item_var] = item
            iteration_context["index"] = index
            _iteration_context, parked = await _walk_dag(
                db, workflow, execution, body_nodes, body_edges,
                iteration_context, graph_nodes,
                depth=depth + 1, parent_node_id=gnode["id"],
                persist_heartbeat=False, call_depth=call_depth,
            )
            if parked:
                raise RuntimeError(
                    "Loop body parked at an approval gate, which is not "
                    "supported inside a loop body"
                )
            iteration_context = _iteration_context
            results.append(
                {nid: iteration_context.get(nid) for nid in [n.get("id") for n in body_nodes if n.get("id")]}
            )
    except Exception as exc:
        await execution_graph_service.update_node_status(
            db, gnode, NodeStatus.FAILED, error_message=str(exc),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise
    output = {"results": results, "count": len(results), "item_var": item_var}
    await execution_graph_service.update_node_status(
        db, gnode, NodeStatus.COMPLETED, output_data=output,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return output


async def _run_workflow_sub_workflow(
    db: AnyDB,
    workflow: dict,
    execution: dict,
    node: dict,
    node_input: dict,
    graph_nodes: dict,
    parent_node_id: str | None = None,
    depth: int = 0,
    workflow_chain: tuple = (),
    call_depth: int = 0,
) -> dict:
    """Run another workflow as one node, with its own execution id.

    The child run is a real execution row (own trace, own cost), linked
    from this node's output and graph node by child_execution_id.
    """
    config = node.get("config") or {}
    child_id = config.get("workflow_id") or node.get("workflow_id")
    if not child_id:
        raise ValueError("Sub-workflow node needs config.workflow_id")
    child = await workflow_service.get_workflow_by_id(db, str(child_id))
    if child is None:
        raise ValueError(f"Sub-workflow '{child_id}' not found")
    if str(child["id"]) == str(workflow["id"]):
        raise ValueError("Sub-workflow node cannot call its own workflow")
    if call_depth >= MAX_CALL_DEPTH:
        raise ValueError(CALL_DEPTH_EXCEEDED_MESSAGE)
    if depth >= MAX_SUB_WORKFLOW_DEPTH:
        raise ValueError(
            f"Sub-workflow nesting too deep (max {MAX_SUB_WORKFLOW_DEPTH})"
        )
    if str(child_id) in [str(w) for w in workflow_chain]:
        raise ValueError(f"Sub-workflow cycle: workflow '{child_id}' already runs above this node")

    gnode = await execution_graph_service.create_node(
        db,
        execution["id"],
        NodeType.SUB_WORKFLOW,
        node_name=node.get("name") or child.get("name") or node.get("id"),
        node_id=node.get("id"),
        parent_node_id=parent_node_id,
        input_data=node_input,
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()
    child_execution = await workflow_service.create_execution(
        db, child, input_data=node_input or execution.get("input_data"),
        triggered_by=f"sub-workflow:{execution['id']}",
        # The child inherits the parent's trigger: a test parent's
        # sub-workflow is a test run too, so its deliveries stay stubbed.
        trigger_source=execution.get("trigger_source") or "manual",
        is_test=bool(execution.get("is_test")),
    )
    try:
        child_execution = await workflow_service.start_execution(db, child_execution)
        child_dag = child.get("dag_definition") or {}
        child_context: dict = {}
        _child_context, parked = await _walk_dag(
            db, child, child_execution,
            child_dag.get("nodes") or [], child_dag.get("edges") or [],
            child_context, {},
            depth=depth + 1,
            workflow_chain=workflow_chain + (str(workflow["id"]),),
            persist_heartbeat=False,
            call_depth=call_depth + 1,
        )
        if parked:
            raise RuntimeError(
                "Sub-workflow parked at an approval gate, which is not "
                "supported inside a sub-workflow body"
            )
        child_execution = await workflow_service.complete_execution(
            db, child_execution,
            output_data={"results": {k: v for k, v in _child_context.items()}},
        )
    except Exception as exc:
        child_execution = await workflow_service.get_execution(db, child_execution["id"])
        if child_execution is not None and child_execution.get("status") == WorkflowExecutionStatus.RUNNING.value:
            await workflow_service.fail_execution(db, child_execution, str(exc))
        await execution_graph_service.update_node_status(
            db, gnode, NodeStatus.FAILED, error_message=str(exc),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise
    output = {
        "child_execution_id": str(child_execution["id"]),
        "child_workflow_id": str(child["id"]),
        "results": (child_execution.get("output_data") or {}).get("results") or {},
    }
    await execution_graph_service.update_node_status(
        db, gnode, NodeStatus.COMPLETED, output_data=output,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return output


async def _trigger_source_for_execution(execution: dict) -> str:
    """Map a workflow execution's trigger to the run-store trigger_source.

    A scheduled workflow used to trace its agent runs as manual, so the
    trace never said the run came from a schedule. Anything that is not
    a schedule or a webhook is a manual run.
    """
    triggered_by = str(execution.get("triggered_by") or "")
    if triggered_by == "scheduler":
        return "schedule"
    if triggered_by == "webhook":
        return "webhook"
    return "manual"


def _effective_agent_for_node(
    agent: dict, config: dict, subslots: dict | None = None
) -> tuple[dict, dict]:
    """Apply a workflow agent node's C3 sub-slots to its agent row.

    Returns ``(effective_agent, memory)``. The override is a per-node
    pass-through, not an edit of the agent row: the model override
    replaces provider/model, the tool override replaces the tool list
    (an empty list means the agent runs with no tools in this node),
    and the memory slot sets the mode plus history limits on the
    agent config the runtime reads. ``subslots`` is the frozen snapshot
    copy; ``config`` is the fallback for rows created before snapshots
    carried sub-slots.
    """
    subslots = subslots or {}
    effective = dict(agent)
    override = subslots.get("model_override") or config.get("model_override") or {}
    if isinstance(override, dict):
        if override.get("provider"):
            effective["model_provider"] = override["provider"]
        if override.get("model"):
            effective["model_name"] = override["model"]
    tool_ids = subslots.get("tool_ids", config.get("tool_ids"))
    if tool_ids is not None:
        effective["tool_ids"] = [str(t) for t in tool_ids]
    memory = subslots.get("memory") or config.get("memory") or {}
    if not isinstance(memory, dict):
        memory = {}
    mode = str(memory.get("mode") or "session").strip().lower()
    if mode not in ("session", "workspace", "off"):
        mode = "session"
    cfg = dict(agent.get("config") or {})
    cfg["memory_mode"] = mode
    if memory.get("max_turns") is not None:
        cfg["memory_max_turns"] = memory["max_turns"]
    if memory.get("use_summaries") is not None:
        cfg["memory_use_summaries"] = memory["use_summaries"]
    # C4 tool-level approval: the node's gated-tool list rides on the
    # effective agent config, where guardrails.requires_approval reads
    # it before every tool call.
    gated = config.get("tools_requiring_approval")
    if gated is not None:
        cfg["tools_requiring_approval"] = [str(t) for t in gated]
    if tool_ids is not None:
        # An explicit override list is the whole tool set for this
        # node: bound mcp: ids in it still resolve, but the workspace
        # MCP sweep must not add the rest back. An empty list means
        # no tools at all, MCP included.
        cfg["mcp_tools_enabled"] = False
    effective["config"] = cfg
    return effective, {"mode": mode}


async def _run_workflow_agent(
    db: AnyDB,
    workflow: dict,
    execution: dict,
    node: dict,
    agent: dict,
    node_input: dict,
    graph_nodes: dict,
    context: dict | None = None,
    parent_node_id: str | None = None,
    edges: list[dict] | None = None,
) -> dict:
    config = node.get("config") or {}
    # Frozen sub-slots first (the snapshot took them at run start), the
    # node config second. The graph row records the model that actually
    # runs, so the override is visible on the trace, not just in the
    # config.
    subslots = (
        ((execution.get("run_definition") or {}).get("agent_subslots") or {}).get(
            node.get("id")
        )
        or {}
    )
    effective_agent, memory = _effective_agent_for_node(agent, config, subslots)
    gnode = await execution_graph_service.create_node(
        db,
        execution["id"],
        NodeType.AGENT_CALL,
        node_name=agent.get("name"),
        node_id=node.get("id"),
        model_provider=effective_agent.get("model_provider"),
        model_name=effective_agent.get("model_name"),
        parent_node_id=parent_node_id,
        input_data=node_input,
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()

    try:
        # Workflow agent nodes run through the same runtime loop as
        # standalone runs, so the agent keeps its tools inside a workflow.
        # The sub-run links to this workflow execution id, so the workflow
        # trace and the agent trace are one story, not two. A node-level
        # prompt template (config.prompt, as the demo DAG carries) renders
        # against upstream outputs and the workflow input; without one the
        # node input decides the message, as before.
        if config.get("prompt"):
            user_text = _render_template(
                str(config["prompt"]), context or {}, execution.get("input_data")
            )
        else:
            user_text = _user_text_from_input(node_input)
        # C4 router mode: the agent returns one scenario label, and the
        # engine follows the edge carrying it. The instruction goes in
        # the user text so any agent can follow it.
        scenarios = []
        if config.get("router"):
            scenarios = [str(s) for s in (config.get("scenarios") or []) if str(s).strip()]
            if scenarios:
                user_text += (
                    "\n\nReply with exactly one scenario label, and nothing else. "
                    f"Scenarios: {', '.join(scenarios)}."
                )
        # Resume after a tool-level approval park: the agent run is
        # parked with its pending tool call, and the approver's
        # decision is already on the run row (set by the approve
        # endpoint). Continue it instead of starting a new run.
        snapshot = execution.get("snapshot") or {}
        pending_run_id = snapshot.get("pending_agent_run_id")
        if pending_run_id and snapshot.get("pending_node") == node.get("id"):
            parked_run = await run_store.get_run(db, str(pending_run_id))
            if parked_run is not None and parked_run.get("status") in (
                "paused", "awaiting_approval",
            ):
                decision = parked_run.get("approval_decision") or {"decision": "approve"}
                result = await agent_runtime.continue_run(
                    db, parked_run, effective_agent, decision=decision,
                )
            else:
                result = await _start_workflow_agent_run(
                    db, effective_agent, user_text, execution, memory, config,
                )
        else:
            result = await _start_workflow_agent_run(
                db, effective_agent, user_text, execution, memory, config,
            )
        if result.get("status") in ("paused", "awaiting_approval"):
            # Tool-level approval: park the execution on the existing
            # approval-gate path. The approver sees the exact tool
            # parameters on the parked run row; Approve runs the tool
            # once with those parameters, Deny feeds the denial back.
            # The walker sees the _parked sentinel and stops the walk.
            pending = result.get("pending_approval") or {}
            await execution_graph_service.update_node_status(
                db, gnode, NodeStatus.AWAITING_INPUT,
                output_data={"pending_approval": pending, "run_id": result.get("run_id")},
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            await workflow_service.request_approval(db, execution)
            execution["snapshot"] = _snapshot_with_waits(
                execution.get("snapshot"),
                context=context or {},
                completed_nodes=sorted(
                    ((execution.get("snapshot") or {}).get("completed_nodes") or [])
                ),
                pending_node=node.get("id"),
                approval_node_id=gnode["id"],
                pending_agent_run_id=result.get("run_id"),
                call_depth=(execution.get("snapshot") or {}).get("call_depth", 0),
            )
            db.set(workflow_service.WORKFLOW_EXECUTIONS, execution["id"], execution)
            return {
                "_parked": True,
                "pending_approval": pending,
                "run_id": result.get("run_id"),
            }
        if result.get("status") != "completed":
            raise RuntimeError(result.get("error") or "agent run failed")
        content = result.get("output") or ""
        usage = result.get("usage") or {}
    except Exception as exc:
        # Mirror _run_workflow_tool: a failed LLM call must surface as a
        # FAILED graph node, never a node left stuck in RUNNING.
        await execution_graph_service.update_node_status(
            db, gnode,
            NodeStatus.FAILED,
            error_message=str(exc),
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        raise

    output = {
        "response": content,
        "provider": result.get("provider") or "",
        "model": result.get("model") or "",
        "run_id": result.get("run_id"),
    }
    if scenarios:
        label = _parse_router_label(content, scenarios)
        if label is None:
            await execution_graph_service.update_node_status(
                db, gnode, NodeStatus.FAILED,
                error_message=(
                    f"Router agent returned '{content.strip()[:200]}', which "
                    "matches no scenario"
                ),
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            raise ValueError(
                f"Router agent returned '{content.strip()[:200]}', which matches no scenario"
            )
        if edges is not None:
            labels = {
                str(e.get("label"))
                for e in edges
                if e.get("source") == node.get("id") and e.get("label") is not None
            }
            if label not in labels:
                await execution_graph_service.update_node_status(
                    db, gnode, NodeStatus.FAILED,
                    error_message=(
                        f"Router label '{label}' has no matching edge from "
                        f"node '{node.get('name') or node.get('id')}'"
                    ),
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
                raise ValueError(
                    f"Router label '{label}' has no matching edge from node "
                    f"'{node.get('name') or node.get('id')}'"
                )
        output["router_label"] = label
        output["scenarios"] = scenarios
    await execution_graph_service.update_node_status(
        db,
        gnode,
        NodeStatus.COMPLETED,
        output_data=output,
        duration_ms=int((time.monotonic() - started) * 1000),
        prompt_tokens=usage.get("prompt_tokens", 0),
        completion_tokens=usage.get("completion_tokens", 0),
        cost_usd=usage.get("cost_usd") or 0.0,
    )
    return output


async def _start_workflow_agent_run(
    db: AnyDB,
    effective_agent: dict,
    user_text: str,
    execution: dict,
    memory: dict,
    config: dict,
) -> dict:
    """One fresh agent run for a workflow node (shared by first run and
    re-runs after a parked run is gone)."""
    return await agent_runtime.run_agent(
        db,
        effective_agent,
        user_text,
        session_id=f"workflow-{execution['id']}",
        # The node's LLM calls land in the ledger under the workflow
        # execution id, so the trace, telemetry and budget all join
        # this node's spend to the workflow run instead of losing it.
        execution_id=str(execution["id"]),
        # T10 G7: the child run links back to this workflow execution,
        # so the workflow run lists its agent runs and sums their spend.
        parent_run_id=str(execution["id"]),
        # The traced run carries where the run came from: a schedule
        # firing shows trigger_source schedule, not manual.
        trigger_source=await _trigger_source_for_execution(execution),
        # C3: memory.mode=off stores no turn, and the node's
        # max_tokens_per_call caps the call when set.
        store_memory=memory["mode"] != "off",
        max_tokens_per_call=config.get("max_tokens_per_call"),
    )


def _parse_router_label(content: str, scenarios: list[str]) -> str | None:
    """The scenario label an agent's reply carries, or None.

    An exact reply wins; otherwise the first scenario label that
    appears as a whole word in the reply wins. A reply naming no
    scenario is a node failure, not a guess.
    """
    text = (content or "").strip().strip("\"'")
    lowered = text.lower()
    for label in scenarios:
        if lowered == label.lower():
            return label
    for label in scenarios:
        if re.search(r"(?<!\w)" + re.escape(label.lower()) + r"(?!\w)", lowered):
            return label
    return None


async def _run_workflow_team(
    db: AnyDB,
    workflow: dict,
    execution: dict,
    node: dict,
    team: dict,
    node_input: dict,
    graph_nodes: dict,
    parent_node_id: str | None = None,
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
        node_id=node.get("id"),
        parent_node_id=parent_node_id,
        input_data=node_input,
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
            trigger_source=await _trigger_source_for_execution(execution),
            # The team parent run carries the workflow execution id,
            # so its telemetry event links to the workflow trace and
            # the trace's per-run event fetch finds its members too.
            execution_id=str(execution["id"]),
            parent_run_id=str(execution["id"]),
        )
        if result.get("status") != "completed":
            # A parked team run reports paused / awaiting_approval
            # honestly now (no error attached); keep the failure message
            # informative instead of a bare "team run failed".
            raise RuntimeError(
                result.get("error")
                or f"team run ended with status '{result.get('status')}'"
            )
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
    db: AnyDB,
    workflow: dict,
    execution: dict,
    node: dict,
    tool: dict,
    node_input: dict,
    graph_nodes: dict,
    parent_node_id: str | None = None,
    context: dict | None = None,
) -> dict:
    """Run one workflow tool node, with the approval gate (T10 G6).

    Same order as the agent loop: validate the args, then check
    approval, then execute. A tool that needs approval parks the
    execution at ``awaiting_approval`` exactly the way approval-gate
    nodes do, with the pending call on the snapshot so the approve
    endpoint resumes this node with the same arguments. A decision
    already on the snapshot (from the approve endpoint) runs the call
    or fails the node on a rejection; read-only tools never park,
    because the check is the same ``requires_approval`` the agent
    loop uses. A park inside a loop or sub-workflow body cannot
    resume, and the walker turns it into a plain error there, same
    as an approval gate in a body.
    """
    gnode = await execution_graph_service.create_node(
        db, execution["id"], NodeType.TOOL_CALL, node_name=tool.get("name"),
        node_id=node.get("id"),
        parent_node_id=parent_node_id, input_data=node_input,
    )
    graph_nodes[node.get("id")] = gnode
    await execution_graph_service.update_node_status(db, gnode, NodeStatus.RUNNING)
    started = time.monotonic()

    try:
        snapshot = execution.get("snapshot") or {}
        pending_tool = snapshot.get("pending_tool") or {}
        decision = snapshot.get("pending_tool_decision")
        tool_name = tool.get("slug") or tool.get("name") or "tool"
        if pending_tool.get("node_id") == node.get("id") and decision:
            # Resume after a park: the approver already decided.
            if decision.get("decision") == "reject":
                note = decision.get("note") or "no reason given"
                snap = dict(snapshot)
                snap["rejected_tool_approval"] = {
                    "node_id": node.get("id"),
                    "tool": tool_name,
                    "args": pending_tool.get("args") or {},
                    "reason": pending_tool.get("reason") or "",
                    "note": note,
                }
                execution["snapshot"] = snap
                db.set(workflow_service.WORKFLOW_EXECUTIONS, execution["id"], execution)
                raise ValueError(f"Tool call rejected by approver: {note}")
            # Stale-state re-check, same rule as the agent loop: if
            # the tool or node policy moved while parked (a read-only
            # tool becoming a write tool is the sharp case), do not
            # execute on the old approval. Park again for a fresh one.
            current_fp = approval_service.state_fingerprint(
                tool, _workflow_tool_agent_context(node),
                pending_tool.get("args") or {},
            )
            reasons = approval_service.drift_reasons(
                pending_tool.get("state_fingerprint"), current_fp
            )
            if reasons:
                stale_reason = (
                    "stale approval blocked: " + "; ".join(reasons)
                    + ". Fresh approval required against current state."
                )
                pending = {
                    "approval_id": approval_service.new_approval_id(),
                    "previous_approval_id": pending_tool.get("approval_id"),
                    "tool": tool_name,
                    "tool_call_id": f"workflow:{execution['id']}:{node.get('id')}",
                    "args": pending_tool.get("args") or {},
                    "reason": stale_reason,
                    "stale_reasons": reasons,
                }
                await execution_graph_service.update_node_status(
                    db, gnode, NodeStatus.AWAITING_INPUT,
                    output_data={"pending_approval": pending},
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
                snap = dict(snapshot)
                snap.pop("pending_tool_decision", None)
                execution["snapshot"] = _snapshot_with_waits(
                    snap,
                    context=context or {},
                    completed_nodes=sorted(snapshot.get("completed_nodes") or []),
                    pending_node=node.get("id"),
                    approval_node_id=gnode["id"],
                    pending_tool={
                        "node_id": node.get("id"),
                        "tool_id": str(tool.get("id") or ""),
                        "tool": tool_name,
                        "args": pending_tool.get("args") or {},
                        "reason": stale_reason,
                        "approval_id": pending["approval_id"],
                        "state_fingerprint": current_fp,
                    },
                    call_depth=snapshot.get("call_depth", 0),
                )
                await workflow_service.request_approval(db, execution)
                db.set(workflow_service.WORKFLOW_EXECUTIONS, execution["id"], execution)
                return {"_parked": True, "pending_approval": pending}
            # Approved: run the exact arguments that were parked, not
            # a fresh render, so the approver sees what actually runs.
            node_input = pending_tool.get("args") or node_input
        else:
            problems = agent_runtime.validate_tool_args(tool, node_input)
            if problems:
                raise ValueError("Invalid tool arguments: " + "; ".join(problems))
            needs, reason = guardrails.requires_approval(
                tool, _workflow_tool_agent_context(node)
            )
            if needs:
                fingerprint = approval_service.state_fingerprint(
                    tool, _workflow_tool_agent_context(node), node_input
                )
                pending = {
                    "approval_id": approval_service.new_approval_id(),
                    "tool": tool_name,
                    "tool_call_id": f"workflow:{execution['id']}:{node.get('id')}",
                    "args": node_input,
                    "reason": reason,
                    "state_fingerprint": fingerprint,
                }
                await execution_graph_service.update_node_status(
                    db, gnode, NodeStatus.AWAITING_INPUT,
                    output_data={"pending_approval": pending},
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
                await workflow_service.request_approval(db, execution)
                execution["snapshot"] = _snapshot_with_waits(
                    snapshot,
                    context=context or {},
                    completed_nodes=sorted(snapshot.get("completed_nodes") or []),
                    pending_node=node.get("id"),
                    approval_node_id=gnode["id"],
                    pending_tool={
                        "node_id": node.get("id"),
                        "tool_id": str(tool.get("id") or ""),
                        "tool": tool_name,
                        "args": node_input,
                        "reason": reason,
                        "approval_id": pending["approval_id"],
                        "state_fingerprint": fingerprint,
                    },
                    call_depth=snapshot.get("call_depth", 0),
                )
                db.set(workflow_service.WORKFLOW_EXECUTIONS, execution["id"], execution)
                return {
                    "_parked": True,
                    "pending_approval": pending,
                }

        # No retry here: the node retry policy owns retries, run_tool
        # with its default would retry again and double-count attempts.
        output, _attempts = await run_tool(
            db, tool, params=node_input, execution_id=execution["id"],
            workspace_id=str(workflow.get("workspace_id") or ""),
            max_retries=0,
        )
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


def _workflow_tool_agent_context(node: dict) -> dict:
    """The agent-shaped context ``requires_approval`` reads, for a tool node.

    A workflow tool node has no agent row, so the node config carries
    the levers: ``tools_requiring_approval`` lists tools that pause
    on this node (same list agent nodes carry), and ``guardrails``
    holds approval mode plus required/exempt lists. Without them the
    defaults apply: destructive tools park, read-only tools do not.
    """
    config = node.get("config") or {}
    guardrails_cfg = config.get("guardrails") or {}
    if not isinstance(guardrails_cfg, dict):
        guardrails_cfg = {}
    return {
        "config": {
            "guardrails": guardrails_cfg,
            "tools_requiring_approval": [
                str(t) for t in (config.get("tools_requiring_approval") or [])
            ],
        },
    }


async def _walk_dag(
    db: AnyDB,
    workflow: dict,
    execution: dict,
    nodes: list[dict],
    edges: list[dict],
    context: dict,
    graph_nodes: dict,
    depth: int = 0,
    parent_node_id: str | None = None,
    workflow_chain: tuple = (),
    persist_heartbeat: bool = True,
    approval_node_id: str | None = None,
    completed_nodes: set | None = None,
    call_depth: int = 0,
) -> tuple[dict, bool]:
    """Walk one DAG in topological order, executing each live node.

    Returns (context, parked): parked is True when the walk stopped at an
    approval gate, which only the top-level walk may do. Branch edges
    labelled ``condition: "true"`` / ``"false"`` follow the matching
    condition result; labelled edges (``label``) from switch nodes and
    router-mode agent nodes follow the chosen label; untaken branches
    are marked SKIPPED, never run.
    Nested walks (loop bodies, sub-workflows) share this code so a node
    behaves the same at any depth.

    ``completed_nodes`` is the resume set from the run snapshot: nodes
    already in it are skipped at the top level (their outputs are in
    the snapshot context), so a resume never repeats a side effect.
    A pause or cancel that lands mid-run stops the top-level walk at
    the next node boundary; the walk returns parked so the caller does
    not complete the run, and the snapshot already holds the progress.
    """
    order = _order_early_merges(nodes, edges, _topological_order(nodes, edges))
    skipped: set = set()
    condition_results: dict = {}
    branch_results: dict = {}
    gate_marked = False
    completed = completed_nodes if completed_nodes is not None else set()

    # Index loop, not `for node in order`: a wait_for_all=false merge
    # whose first branch was skipped is moved later in the list (see
    # below) instead of being marked skipped while a later branch
    # has not run yet.
    i = 0
    while i < len(order):
        node = order[i]
        i += 1
        nid = node.get("id")
        if not nid:
            continue

        # Pause/cancel lands while the run is in flight (top level
        # only: a loop body finishes its current iteration, then the
        # top-level walk stops). The snapshot already holds the
        # context and completed nodes, so a resume picks up here.
        if depth == 0:
            fresh = await workflow_service.get_execution(db, execution["id"])
            if fresh is not None and fresh.get("status") in (
                WorkflowExecutionStatus.PAUSED.value,
                WorkflowExecutionStatus.CANCELLED.value,
            ):
                fresh["snapshot"] = _snapshot_with_waits(
                    fresh.get("snapshot"),
                    context=context,
                    completed_nodes=sorted(completed),
                    call_depth=call_depth,
                )
                db.set(workflow_service.WORKFLOW_EXECUTIONS, fresh["id"], fresh)
                return context, True

        # Mark the previously parked approval gate as passed once we resume.
        if approval_node_id and not gate_marked:
            gate_node = await execution_graph_service.get_node_by_id(db, approval_node_id)
            if gate_node is not None:
                await execution_graph_service.update_node_status(
                    db, gate_node, NodeStatus.COMPLETED, output_data={"approved": True}
                )
            gate_marked = True

        ntype = (node.get("type") or "").lower()
        # Resume: this node already ran, its output is in the snapshot
        # context. Do not re-run it, and restore a condition/branch
        # result so downstream branch edges evaluate the same way as
        # the first run.
        if depth == 0 and nid in completed:
            # Node outputs are dicts in practice, but a snapshot can
            # hold a plain value (a test stores "already done"); only
            # read branch results off dict outputs.
            prior = context.get(nid)
            if isinstance(prior, dict):
                if ntype == "condition":
                    condition_results[nid] = bool(prior.get("result"))
                elif ntype == "switch":
                    branch_results[nid] = prior.get("label")
                elif ntype == "agent":
                    label = prior.get("router_label")
                    if label is not None:
                        branch_results[nid] = label
            continue

        if not _node_active(nid, edges, skipped, condition_results, branch_results, node, context):
            # A wait_for_all=false merge with no live branch yet but a
            # branch still to come is not dead, it is early: move it to
            # just after its next undecided source and try again there.
            # Every move passes at least one unvisited node, so this
            # terminates; once every source has resolved, the merge
            # runs on what arrived or is skipped for real.
            is_early_merge = (node.get("type") or "").lower() == "merge" and (
                (node.get("config") or {}).get("wait_for_all", True) is False
            )
            undecided = _undecided_merge_sources(nid, edges, context) if is_early_merge else []
            if undecided:
                order.pop(i - 1)
                positions = {n.get("id"): j for j, n in enumerate(order)}
                after = [positions[s] for s in undecided if s in positions]
                if after:
                    order.insert(min(after) + 1, node)
                else:
                    order.append(node)
                continue
            gnode = await execution_graph_service.create_node(
                db, execution["id"], NodeType.FUNCTION,
                node_name=node.get("name") or nid,
                node_id=nid,
                parent_node_id=parent_node_id,
                input_data=_node_input(node, context),
            )
            graph_nodes[nid] = gnode
            await execution_graph_service.update_node_status(
                db, gnode, NodeStatus.SKIPPED,
                output_data={"type": node.get("type") or "unknown", "skipped_branch": True},
            )
            skipped.add(nid)
            context[nid] = {"skipped": True}
            continue

        ntype = (node.get("type") or "").lower()
        # Stop at approval gates: request approval and park execution.
        # Nested walks cannot park (there is no resume for a body), so a
        # gate inside a loop or sub-workflow is a plain error instead.
        if ntype in ("approval_gate", "approval", "human_input"):
            if depth > 0:
                raise ValueError(
                    "Approval gates are not supported inside loop or "
                    "sub-workflow bodies"
                )
            gnode = await execution_graph_service.create_node(
                db, execution["id"], NodeType.APPROVAL_GATE, node_name=node.get("name") or nid,
                node_id=nid,
                parent_node_id=parent_node_id,
            )
            await execution_graph_service.update_node_status(
                db, gnode, NodeStatus.AWAITING_INPUT
            )
            await workflow_service.request_approval(db, execution)
            execution["snapshot"] = _snapshot_with_waits(
                execution.get("snapshot"),
                context=context,
                completed_nodes=sorted(completed),
                pending_node=nid,
                approval_node_id=gnode["id"],
                call_depth=call_depth,
            )
            db.set(workflow_service.WORKFLOW_EXECUTIONS, execution["id"], execution)
            return context, True

        output = await _execute_node_with_policy(
            db, workflow, execution, node, context, graph_nodes,
            parent_node_id=parent_node_id, depth=depth,
            workflow_chain=workflow_chain, call_depth=call_depth,
            edges=edges,
        )
        context[nid] = output
        if ntype == "condition":
            condition_results[nid] = bool(output.get("result"))
        elif ntype == "switch":
            branch_results[nid] = output.get("label")
        elif ntype == "agent" and output.get("router_label") is not None:
            branch_results[nid] = output.get("router_label")
        # A tool-level approval parks the run inside the agent runner
        # (the snapshot already holds the pending run). Stop the walk
        # here without a heartbeat: the heartbeat would overwrite the
        # park snapshot with one that has no pending node.
        if output.get("_parked"):
            return context, True

        # Heartbeat: persist progress so resume/cancel can see where we are.
        # Reload first: the engine holds a stale copy, and a blind
        # rewrite would clobber a pause or cancel that landed while
        # this node was running. The fresh row keeps its status.
        if persist_heartbeat:
            if depth == 0:
                completed.add(nid)
            fresh_hb = await workflow_service.get_execution(db, execution["id"])
            if fresh_hb is not None:
                execution = fresh_hb
            execution["snapshot"] = _snapshot_with_waits(
                execution.get("snapshot"),
                context=context,
                completed_nodes=sorted(completed),
                call_depth=call_depth,
            )
            db.set(workflow_service.WORKFLOW_EXECUTIONS, execution["id"], execution)

    return context, False


async def _workflow_finish_totals(db: AnyDB, execution: dict) -> dict:
    """Totals written once onto a finishing workflow execution row.

    T10 G7: agent-node spend is the sum of the child runs' ledger
    usage (``list_runs`` by ``parent_run_id``, ``ledger_usage`` per
    child), the T8 source of truth, never the run-row fields. An
    orchestrator parent run links the same way and lists its members
    in ``child_run_ids``, so the child sum covers the parent plus
    its members, and its graph row (which carries the same spend)
    is skipped to avoid counting it twice. The graph nodes for
    agent runs carry the same spend, so they are left out of the
    graph sum for the same reason; the graph still covers the spend
    no child run owns (team nodes, which link differently). A
    missing graph or an empty child list still leaves zeros instead
    of failing the finish, and the duration always comes from the
    graph.
    """
    child_tokens = 0
    child_cost = 0.0
    counted_run_ids: set[str] = set()
    try:
        page = 1
        while True:
            children, _total = await run_store.list_runs(
                db, parent_run_id=str(execution["id"]), page=page, page_size=100,
            )
            if not children:
                break
            for child in children:
                # An orchestrator parent run lists its members in
                # child_run_ids: their ledger rows carry their own
                # run id, so the parent's own spend alone would
                # leave the whole node spend out of the total.
                for run_id in [child["id"], *(child.get("child_run_ids") or [])]:
                    if str(run_id) in counted_run_ids:
                        continue
                    counted_run_ids.add(str(run_id))
                    usage = run_store.ledger_usage(db, str(run_id))
                    child_tokens += usage["total_tokens"]
                    child_cost += usage["cost_usd"]
            if len(children) < 100:
                break
            page += 1
    except Exception:
        child_tokens, child_cost = 0, 0.0
        counted_run_ids = set()
    try:
        nodes, stats = await execution_graph_service.get_execution_graph(
            db, execution["id"]
        )
        other_tokens = 0
        other_cost = 0.0
        for gnode in nodes:
            # An agent node's graph row is the child run's spend in a
            # second place (same run_id); team nodes share the type
            # but carry team_run_id instead, so they stay in the sum.
            if gnode.get("node_type") == NodeType.AGENT_CALL.value and (
                gnode.get("output_data") or {}
            ).get("run_id"):
                continue
            # Team nodes link their parent run by parent_run_id now,
            # so the child sum already covers parent plus members.
            # Skip the graph row then, same as orchestrator nodes;
            # older unlinked team runs fall back to the graph row.
            team_run_id = (gnode.get("output_data") or {}).get("team_run_id")
            if team_run_id and str(team_run_id) in counted_run_ids:
                continue
            # An orchestrator node's graph row is the same spend in
            # a second place too: the parent run is a counted child
            # and its members are counted with it. Only skip it
            # when the parent run really was counted, so a run
            # linked before this fix still falls back to the graph
            # row instead of losing the spend entirely.
            if gnode.get("node_type") == NodeType.ORCHESTRATOR.value:
                node_run_id = (gnode.get("output_data") or {}).get(
                    "orchestrator_run_id"
                ) or (gnode.get("output_data") or {}).get("run_id")
                if node_run_id and str(node_run_id) in counted_run_ids:
                    continue
            other_tokens += (gnode.get("prompt_tokens") or 0) + (
                gnode.get("completion_tokens") or 0
            )
            other_cost += gnode.get("cost_usd") or 0.0
        return {
            "total_cost_usd": round(child_cost + other_cost, 8),
            "total_tokens": child_tokens + other_tokens,
            "total_duration_ms": stats.get("total_duration_ms") or 0,
        }
    except Exception:
        return {
            "total_cost_usd": round(child_cost, 8),
            "total_tokens": child_tokens,
            "total_duration_ms": 0,
        }


async def _notify_workflow_finished(
    db: AnyDB,
    execution: dict,
    workspace_id: str | None,
    status: str,
    error: str | None = None,
) -> None:
    """Fan a finished workflow execution out to webhook subscriptions.

    The workflow leg of the one fan-out: ``run.completed`` on success,
    ``run.failed`` on failure, with the execution id as the run id.
    Best-effort: a dead subscriber never fails the execution.
    """
    if not workspace_id:
        return
    from app.services import outbound_webhooks

    event = outbound_webhooks.run_event_for_status(status)
    try:
        await outbound_webhooks.notify_run_finished(
            db, str(workspace_id), event,
            {
                "run_id": str(execution["id"]),
                "id": str(execution["id"]),
                "status": status,
                "output": (execution.get("output_data") or {}).get("results"),
                "error": error,
                "workflow_id": str(execution.get("workflow_id") or ""),
                "execution_id": str(execution["id"]),
            },
        )
    except Exception as exc:  # noqa: BLE001 - a dead subscriber never fails the run
        logger.warning("workflow run event dispatch failed: %s", exc)


async def run_workflow_execution(
    db: AnyDB,
    execution_id: str,
    from_node: str | None = None,
    input_override: dict | None = None,
) -> None:
    """Walk a workflow DAG in topological order, executing each node.

    ``from_node`` / ``input_override`` are the single-node re-run
    (canvas C6, plan 7.2): only the named node and its downstream
    nodes run, with the stored outputs of the original run injected
    for everything before it. Both also read off the execution row
    (``from_node`` / ``rerun_of``), so a re-run started through the
    generic start path still replays instead of running the whole DAG.
    """
    execution = await workflow_service.get_execution(db, execution_id)
    if execution is None or execution.get("status") not in (
        WorkflowExecutionStatus.RUNNING.value,
        WorkflowExecutionStatus.AWAITING_APPROVAL.value,
    ):
        return

    workflow = await workflow_service.get_workflow_by_id(db, execution["workflow_id"])
    run_definition = execution.get("run_definition") or {}
    if workflow is None:
        if not run_definition.get("dag_definition"):
            await workflow_service.fail_execution(db, execution, "Workflow not found")
            await _notify_workflow_finished(
                db, execution, run_definition.get("workspace_id"),
                "failed", "Workflow not found",
            )
            return
        # The workflow row is gone (deleted mid-run). The snapshot still
        # has everything the run needs, so the run finishes from it.
        workflow = {
            "id": execution["workflow_id"],
            "workspace_id": run_definition.get("workspace_id"),
            "name": run_definition.get("workflow_name"),
        }

    async def _notify_finished(status: str, error: str | None = None) -> None:
        """Fan the finished execution out to webhook subscriptions."""
        await _notify_workflow_finished(
            db, execution, workflow.get("workspace_id") if workflow else None,
            status, error,
        )

    # Run from the snapshot taken at run start. A mid-run edit to the
    # workflow, an agent, or a prompt changes the next run, never this
    # one. Rows created before snapshots existed fall back to the live
    # workflow. Resume after approval reads the same snapshot.
    dag = run_definition.get("dag_definition") or workflow.get("dag_definition") or {}
    nodes = dag.get("nodes") or []
    edges = dag.get("edges") or []
    node_count = len(nodes)
    snapshot = execution.get("snapshot") or {}
    context = dict(snapshot.get("context") or {})
    completed_nodes = set(snapshot.get("completed_nodes") or [])
    graph_nodes: dict = {}

    # Single-node re-run: seed the context with the original run's
    # stored outputs and mark every node before from_node completed,
    # so the walker skips them and restores their branch results from
    # the seeded outputs instead of running them again. A re-run never
    # repeats an upstream side effect. An input_override replaces the
    # run input the re-run node sees (its {{input.x}} templates).
    rerun_from = from_node or execution.get("from_node")
    rerun_of = execution.get("rerun_of")
    if rerun_from and rerun_of:
        if str(rerun_from) not in {n.get("id") for n in nodes if n.get("id")}:
            await workflow_service.fail_execution(
                db, execution, f"Node '{rerun_from}' is not in this workflow"
            )
            await _notify_finished(
                "failed", f"Node '{rerun_from}' is not in this workflow",
            )
            return
        original = await workflow_service.get_execution(db, str(rerun_of))
        if original is not None:
            stored = (original.get("output_data") or {}).get("results") or (
                original.get("snapshot") or {}
            ).get("context") or {}
            for key, value in (stored or {}).items():
                context.setdefault(key, value)
        for node in _topological_order(nodes, edges):
            if node.get("id") == rerun_from:
                break
            if node.get("id"):
                completed_nodes.add(node.get("id"))
        if input_override is not None:
            execution["input_data"] = input_override
            db.set(workflow_service.WORKFLOW_EXECUTIONS, execution["id"], execution)

    # Pinned node outputs (canvas C7, plan section 7.5): a test run
    # reuses the pinned output for a node instead of running it. The
    # pinned value is seeded into the context, the node is marked
    # completed, and a graph row records it as completed with the
    # pinned output, so the canvas shows the reuse. Pinned data never
    # runs in production: only test executions read pinData.
    if execution.get("is_test"):
        pin_data = dag.get("pinData") or {}
        if isinstance(pin_data, dict) and pin_data:
            node_types = {n.get("id"): (n.get("type") or "").lower() for n in nodes if n.get("id")}
            used_pinned: list[str] = []
            for nid, value in pin_data.items():
                nid = str(nid)
                if nid not in node_types or nid in completed_nodes:
                    continue
                context[nid] = value
                completed_nodes.add(nid)
                used_pinned.append(nid)
                gnode = await execution_graph_service.create_node(
                    db,
                    execution["id"],
                    _PINNED_NODE_TYPE.get(node_types[nid], NodeType.FUNCTION),
                    node_name=next(
                        (n.get("name") or nid for n in nodes if n.get("id") == nid), nid
                    ),
                    node_id=nid,
                )
                graph_nodes[nid] = gnode
                await execution_graph_service.update_node_status(
                    db,
                    gnode,
                    NodeStatus.COMPLETED,
                    output_data=value if isinstance(value, dict) else {"value": value},
                    duration_ms=0,
                )
            if used_pinned:
                execution["used_pinned_nodes"] = used_pinned
                db.set(workflow_service.WORKFLOW_EXECUTIONS, execution["id"], execution)

    # C8 namespaces on the run context (plan 6.2): the trigger payload
    # (``{{trigger.form.name}}`` on form runs, ``{{trigger.<field>}}``
    # otherwise), durable workflow static state (``{{static.key}}``) and
    # declared flow-state keys (``{{state.key}}``). Seeded only when the
    # context does not already carry them, so a resume or a single-node
    # re-run keeps the values the original run started with.
    if "trigger" not in context:
        input_data = execution.get("input_data") or {}
        trigger_payload: object = None
        if isinstance(input_data, dict) and input_data:
            form_workflow = str(workflow.get("trigger_type") or "").lower() == "form"
            form_submit = str(execution.get("trigger_source") or "") == "form"
            if isinstance(input_data.get("trigger"), dict) and (form_workflow or form_submit):
                trigger_payload = {"form": input_data["trigger"]}
            elif form_workflow:
                # A test run from the canvas drawer sends the bare form
                # values instead of the {"trigger": ...} wrapper.
                trigger_payload = {"form": input_data}
            else:
                trigger_payload = input_data
        if trigger_payload is not None:
            context["trigger"] = trigger_payload
    if "static" not in context:
        context["static"] = workflow_service.get_workflow_static(
            db, str(workflow.get("id") or "")
        )
    if "state" not in context:
        context["state"] = {}

    # On resume after an approval gate, skip everything up to and including
    # the parked gate (its upstream nodes already ran; context is preserved).
    # A tool-level approval parks an agent node instead: the node itself
    # stays in the walk so it can continue the parked agent run, and only
    # the nodes before it are dropped. A parked tool node stays for the
    # same reason: it resumes with the approver's decision on the snapshot.
    pending_node = snapshot.get("pending_node")
    pending_agent_run_id = snapshot.get("pending_agent_run_id")
    pending_tool = snapshot.get("pending_tool")
    if pending_node:
        seen_gate = False
        remaining = []
        for node in _topological_order(nodes, edges):
            if not seen_gate:
                if node.get("id") == pending_node:
                    seen_gate = True
                    if pending_agent_run_id or pending_tool:
                        remaining.append(node)
                continue  # drop nodes already executed before the gate
            remaining.append(node)
        nodes = remaining
        # Keep only the edges between the remaining nodes.
        remaining_ids = {n.get("id") for n in remaining}
        edges = [e for e in edges if e.get("source") in remaining_ids and e.get("target") in remaining_ids]

    # Resume after a pause is handled inside _walk_dag: nodes already in
    # completed_nodes are skipped there (their outputs are in the snapshot
    # context), so re-running them cannot repeat side effects or bill twice.

    # The parked approval gate's graph node should read as passed on resume.
    approval_node_id = snapshot.get("approval_node_id")

    try:
        context, parked = await _walk_dag(
            db, workflow, execution, nodes, edges, context, graph_nodes,
            depth=0, workflow_chain=(str(workflow["id"]),),
            approval_node_id=approval_node_id,
            completed_nodes=completed_nodes,
            call_depth=int(snapshot.get("call_depth") or 0),
        )
        if parked:
            return

        # Reload before finishing: a pause that landed after the last
        # node owns the row, and completing a PAUSED row would raise.
        fresh = await workflow_service.get_execution(db, execution["id"])
        if fresh is not None and fresh.get("status") in (
            WorkflowExecutionStatus.PAUSED.value,
            WorkflowExecutionStatus.CANCELLED.value,
        ):
            return
        await workflow_service.complete_execution(
            db,
            fresh or execution,
            # The trigger payload and the static snapshot are re-seeded
            # fresh at run start, so they are not run results; flow
            # state stays, so a single-node re-run keeps the values its
            # upstream transforms wrote.
            output_data={
                "results": {
                    k: v for k, v in context.items() if k not in ("trigger", "static")
                }
            },
        )
        # Child-run ledger sums plus the remaining graph spend, written
        # once at finish; carry those totals onto the execution row and
        # into the telemetry event, so Graphs, Telemetry and the trace
        # endpoint all report the same numbers for this run (telemetry G15).
        # Totals go on the reloaded row complete_execution wrote, not
        # the stale copy, or the completed status would be overwritten.
        target = fresh or execution
        finish_totals = await _workflow_finish_totals(db, target)
        target["total_cost_usd"] = finish_totals["total_cost_usd"]
        target["total_tokens"] = finish_totals["total_tokens"]
        target["total_duration_ms"] = finish_totals["total_duration_ms"]
        db.set(workflow_service.WORKFLOW_EXECUTIONS, target["id"], target)
        await _record_telemetry(
            db,
            workflow.get("workspace_id"),
            str(execution["id"]),
            "workflow_execution_completed",
            EventSeverity.INFO,
            attributes={
                "workflow_id": str(workflow["id"]),
                "workflow_name": workflow.get("name"),
                "node_count": node_count,
                # This event already carries every child run's spend,
                # so the telemetry cost sum skips the child events
                # instead of counting the same money twice.
                "includes_child_spend": True,
            },
            duration_ms=finish_totals["total_duration_ms"],
            cost_usd=finish_totals["total_cost_usd"],
        )
        await _notify_workflow_finished(
            db, target, workflow.get("workspace_id"), "completed",
        )
    except Exception as exc:
        # A pause or cancel that lands between the last node and the
        # completion owns the row: completing or failing it here would
        # raise (both refuse a PAUSED/CANCELLED row) and leave the run
        # stuck. Leave the status alone.
        fresh = await workflow_service.get_execution(db, execution["id"])
        if fresh is not None and fresh.get("status") in (
            WorkflowExecutionStatus.PAUSED.value,
            WorkflowExecutionStatus.CANCELLED.value,
        ):
            return
        target = fresh or execution
        await workflow_service.fail_execution(db, target, str(exc))
        finish_totals = await _workflow_finish_totals(db, target)
        target["total_cost_usd"] = finish_totals["total_cost_usd"]
        target["total_tokens"] = finish_totals["total_tokens"]
        db.set(workflow_service.WORKFLOW_EXECUTIONS, target["id"], target)
        await _record_telemetry(
            db,
            workflow.get("workspace_id") if workflow else None,
            str(execution["id"]),
            "workflow_execution_failed",
            EventSeverity.ERROR,
            attributes={
                "workflow_id": str(workflow["id"]) if workflow else None,
                "workflow_name": workflow.get("name") if workflow else None,
                # This event already carries every child run's spend,
                # so the telemetry cost sum skips the child events
                # instead of counting the same money twice.
                "includes_child_spend": True,
            },
            duration_ms=finish_totals["total_duration_ms"],
            cost_usd=finish_totals["total_cost_usd"],
            error_message=str(exc)[:500],
        )
        await _notify_workflow_finished(
            db, target, workflow.get("workspace_id") if workflow else None,
            "failed", str(exc),
        )
