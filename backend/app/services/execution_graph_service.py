"""Execution Graph service - node-level execution tracing (Firestore-backed)."""

import uuid

from app.core.collections import NODES
from app.core.db import AnyDB, now_iso, stamp
from app.core.enums import NodeStatus

# ─── Errors ──────────────────────────────────────────


class ExecutionGraphError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


class NodeNotFoundError(ExecutionGraphError):
    def __init__(self):
        super().__init__("Execution graph node not found", status_code=404)


# ─── CRUD ────────────────────────────────────────────


async def create_node(
    db: AnyDB,
    execution_id: str,
    node_type,
    node_name: str | None = None,
    parent_node_id: str | None = None,
    input_data: dict | None = None,
    model_provider: str | None = None,
    model_name: str | None = None,
    node_id: str | None = None,
) -> dict:
    """Create a new node in the execution graph.

    ``node_id`` is the DAG node id this graph node traces (canvas
    C6): the canvas matches a graph row to the node it renders by
    this id, not by ``node_name``, which is a display name. Rows
    created before C6 have no ``node_id``; readers fall back to
    ``node_name`` for those.
    """
    node = stamp({
        "execution_id": str(execution_id),
        "node_id": str(node_id) if node_id else None,
        "parent_node_id": str(parent_node_id) if parent_node_id else None,
        "node_type": node_type.value if hasattr(node_type, "value") else str(node_type),
        "node_name": node_name,
        "status": NodeStatus.PENDING.value,
        "input_data": input_data,
        "output_data": None,
        "error_message": None,
        "started_at": None,
        "completed_at": None,
        "duration_ms": None,
        "model_provider": model_provider,
        "model_name": model_name,
        "prompt_tokens": None,
        "completion_tokens": None,
        "cost_usd": None,
        "checkpoint_path": None,
    })
    db.add(NODES, node)
    return node


async def get_node_by_id(db: AnyDB, node_id: str) -> dict | None:
    return db.get(NODES, str(node_id))


async def update_node_status(
    db: AnyDB,
    node: dict,
    status,
    output_data: dict | None = None,
    error_message: str | None = None,
    duration_ms: int | None = None,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    cost_usd: float | None = None,
    checkpoint_path: str | None = None,
) -> dict:
    """Update node status and execution metrics."""
    status_value = status.value if hasattr(status, "value") else str(status)
    node["status"] = status_value

    if output_data is not None:
        node["output_data"] = output_data
    if error_message is not None:
        node["error_message"] = error_message
    if duration_ms is not None:
        node["duration_ms"] = duration_ms
    if prompt_tokens is not None:
        node["prompt_tokens"] = prompt_tokens
    if completion_tokens is not None:
        node["completion_tokens"] = completion_tokens
    if cost_usd is not None:
        node["cost_usd"] = cost_usd
    if checkpoint_path is not None:
        node["checkpoint_path"] = checkpoint_path

    # Timing
    if status_value == NodeStatus.RUNNING.value and node.get("started_at") is None:
        node["started_at"] = now_iso()
    elif status_value in (
        NodeStatus.COMPLETED.value,
        NodeStatus.FAILED.value,
        NodeStatus.CANCELLED.value,
    ):
        node["completed_at"] = now_iso()

    db.set(NODES, node["id"], node)
    return node


async def list_execution_nodes(db: AnyDB, execution_id: str) -> list[dict]:
    """Get all nodes for an execution, ordered by creation."""
    rows = db.query(NODES, "execution_id", str(execution_id))
    rows.sort(key=lambda r: r.get("created_at") or "")
    return rows


async def _run_totals(db: AnyDB, execution_id: str) -> tuple[int, float, int]:
    """Tokens, cost and duration for an execution with no graph nodes.

    Agent and team runs never write graph nodes, so node-only sums
    report a run that spent tokens as 0 nodes / 0 ms / $0 / 0 tokens
    while the trace below shows the real spend. The fallback reads
    the linked runs' ledger totals instead: ``ledger_usage`` sums the
    LLM-call ledger, the same source the trace reads, never a second
    bookkeeping path. Failed runs count the same as completed ones:
    a run that spent tokens before failing still spent them, and a
    run that never finished still has its ledger rows summed live
    instead of trusting a possibly stale row.
    """
    from app.services import run_store, workflow_service

    runs: list[dict] = []
    seen: set[str] = set()

    def _add(row: dict | None) -> None:
        if row is not None and str(row["id"]) not in seen:
            seen.add(str(row["id"]))
            runs.append(row)

    _add(await run_store.get_run(db, str(execution_id)))
    for row in db.query(run_store.RUNS, "execution_id", str(execution_id)):
        _add(row)

    total_tokens = 0
    total_cost = 0.0
    total_duration = 0
    for row in runs:
        usage = run_store.ledger_usage(db, str(row["id"]))
        total_tokens += usage["total_tokens"]
        total_cost += usage["cost_usd"]
        total_duration += row.get("duration_ms") or 0

    execution = None
    if not runs:
        # A workflow execution with no runs and no nodes: report the
        # execution row's own totals instead of zeros.
        execution = await workflow_service.get_execution(db, str(execution_id))
        if execution is not None:
            total_tokens = execution.get("total_tokens") or 0
            total_cost = execution.get("total_cost_usd") or 0.0
            total_duration = execution.get("duration_ms") or 0
    elif total_duration == 0:
        # Wall time, not summed child time, when the row has it.
        execution = await workflow_service.get_execution(db, str(execution_id))
        if execution is not None and execution.get("duration_ms"):
            total_duration = execution.get("duration_ms") or 0

    return total_duration, round(total_cost, 8), total_tokens


_RUN_NODE_STATUS = {
    "completed": "completed",
    "failed": "failed",
    "cancelled": "cancelled",
    "running": "running",
    "pending": "pending",
    "paused": "awaiting_input",
    "awaiting_approval": "awaiting_input",
}


async def _synthesized_run_nodes(db: AnyDB, execution_id: str) -> list[dict]:
    """Graph nodes for a run that never wrote graph rows (#538).

    Agent, team and orchestrator runs have no execution-graph rows,
    so their graph read 0 nodes next to real tokens and cost. One
    node per linked run, carrying that run's ledger tokens and cost,
    is the real shape of the work. Nothing is written: the nodes are
    derived on read, with deterministic ids, and carry no input or
    output content.
    """
    from app.services import run_store

    runs: list[dict] = []
    seen: set[str] = set()

    def _add(row: dict | None) -> None:
        if row is not None and str(row["id"]) not in seen:
            seen.add(str(row["id"]))
            runs.append(row)

    _add(await run_store.get_run(db, str(execution_id)))
    for row in db.query(run_store.RUNS, "execution_id", str(execution_id)):
        _add(row)
    runs.sort(key=lambda r: r.get("created_at") or "")

    nodes = []
    for run in runs:
        usage = run_store.ledger_usage(db, str(run["id"]))
        if run.get("team_id"):
            node_type = "orchestrator"
            node_name = run.get("agent_name") or "Team run"
        elif run.get("orchestrator_id"):
            node_type = "orchestrator"
            node_name = run.get("agent_name") or "Orchestrator run"
        else:
            node_type = "agent_call"
            node_name = run.get("agent_name") or "Agent run"
        nodes.append({
            "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"agentos-run-node:{run['id']}")),
            "execution_id": str(execution_id),
            "node_id": str(run["id"]),
            "parent_node_id": None,
            "node_type": node_type,
            "node_name": node_name,
            "status": _RUN_NODE_STATUS.get(str(run.get("status") or ""), "pending"),
            "input_data": None,
            "output_data": None,
            "error_message": run.get("error_message"),
            "started_at": run.get("started_at"),
            "completed_at": run.get("completed_at"),
            "duration_ms": run.get("duration_ms"),
            "model_provider": None,
            "model_name": run.get("_model") or run.get("model_name"),
            "prompt_tokens": usage["prompt_tokens"],
            "completion_tokens": usage["completion_tokens"],
            "cost_usd": usage["cost_usd"],
            "checkpoint_path": None,
            "created_at": run.get("created_at"),
            "updated_at": run.get("updated_at") or run.get("created_at"),
        })
    return nodes


async def get_execution_graph(db: AnyDB, execution_id: str) -> tuple[list[dict], dict]:
    """Get full execution graph with summary stats.

    With nodes the stats are the node sums, as before. A run with
    no graph rows gets one synthesized node per linked run (#538),
    so its node count, tokens and cost agree with the trace. With
    neither, the stats fall back to the linked runs' ledger totals
    (see :func:`_run_totals`).
    """
    nodes = await list_execution_nodes(db, execution_id)
    if not nodes:
        nodes = await _synthesized_run_nodes(db, execution_id)

    if nodes:
        total_duration = sum(r.get("duration_ms") or 0 for r in nodes)
        total_cost = sum(r.get("cost_usd") or 0 for r in nodes)
        total_tokens = sum(
            (r.get("prompt_tokens") or 0) + (r.get("completion_tokens") or 0) for r in nodes
        )
    else:
        total_duration, total_cost, total_tokens = await _run_totals(db, execution_id)

    stats = {
        "total_duration_ms": total_duration,
        "total_cost_usd": round(total_cost, 8),
        "total_tokens": total_tokens,
        "node_count": len(nodes),
        "by_status": {},
        "by_type": {},
    }

    for n in nodes:
        status = n.get("status") or "pending"
        ntype = n.get("node_type") or "unknown"
        stats["by_status"][status] = stats["by_status"].get(status, 0) + 1
        stats["by_type"][ntype] = stats["by_type"].get(ntype, 0) + 1

    return nodes, stats


async def get_node_children(db: AnyDB, parent_node_id: str) -> list[dict]:
    """Get child nodes of a given node."""
    rows = db.query(NODES, "parent_node_id", str(parent_node_id))
    rows.sort(key=lambda r: r.get("created_at") or "")
    return rows


# ─── Single trace ────────────────────────────────────────────


async def get_execution_trace(db: AnyDB, execution_id: str) -> dict | None:
    """One trace for one run, joining every record that describes it.

    A run used to live in four places that had to be stitched by hand:
    the execution row, the graph nodes, the LLM-call ledger and the
    telemetry events, and the ledger leg could not even be fetched by
    execution id. This joins them all under the execution id and
    reports the totals from each source side by side, so a mismatch
    is visible instead of hidden.

    The id may be a workflow execution id or an agent/team run id
    (Phase 1 run store). Runs linked to the execution are collected
    three ways: runs whose ``execution_id`` is this id, runs named in
    graph node outputs (workflow agent/team nodes carry ``run_id`` /
    ``team_run_id``), and children of those runs (team delegations).
    LLM calls are joined by execution id and by those run ids, because
    a team member's calls carry the member run id, not the workflow id.
    """
    from app.services import (
        agent_service,
        mcp_service,
        run_store,
        telemetry_service,
        workflow_service,
    )

    execution = await workflow_service.get_execution(db, str(execution_id))
    run = None
    kind = "workflow"
    known_ws_id = None
    if execution is None:
        # T7: the execution id is the run id, so the run row answers
        # first. Its kind (team vs plain agent run) and its own
        # totals come from the row, not the legacy projection.
        run = await run_store.get_run(db, str(execution_id))
        if run is not None:
            kind = "team" if run.get("team_id") else "agent_run"
            execution = {
                "id": run["id"],
                "workflow_id": None,
                "status": run.get("status"),
                "triggered_by": run.get("trigger_source"),
                "input_data": {"input": run.get("input")},
                "output_data": {"response": run.get("output")},
                "error_message": run.get("error_message"),
                "started_at": run.get("started_at"),
                "completed_at": run.get("completed_at"),
                "duration_ms": run.get("duration_ms"),
                "total_tokens": run.get("total_tokens"),
                "total_cost_usd": run.get("cost_usd"),
            }
        else:
            # No run row: a pre-T7 legacy execution row, if one exists.
            agent_execution = await agent_service.get_execution_by_id(db, str(execution_id))
            if agent_execution is not None:
                kind = "agent"
                agent = await agent_service.get_agent_by_id(db, str(agent_execution.get("agent_id") or ""))
                known_ws_id = (agent or {}).get("workspace_id")
                execution = {
                    "id": agent_execution["id"],
                    "workflow_id": None,
                    "agent_id": agent_execution.get("agent_id"),
                    "status": agent_execution.get("status"),
                    "triggered_by": None,
                    "input_data": agent_execution.get("input_data"),
                    "output_data": agent_execution.get("output_data"),
                    "error_message": agent_execution.get("error_message"),
                    "started_at": agent_execution.get("started_at"),
                    "completed_at": agent_execution.get("completed_at"),
                    "duration_ms": agent_execution.get("duration_ms"),
                    "total_tokens": agent_execution.get("total_tokens"),
                    "total_cost_usd": agent_execution.get("cost_usd"),
                }
    if execution is None:
        return None

    nodes, graph_stats = await get_execution_graph(db, str(execution_id))

    # Runs linked to this execution.
    runs: list[dict] = []
    seen: set[str] = set()

    def _add_run(row: dict | None) -> None:
        if row is None or str(row["id"]) in seen:
            return
        seen.add(str(row["id"]))
        runs.append(row)

    _add_run(run)
    for row in db.query(run_store.RUNS, "execution_id", str(execution_id)):
        _add_run(row)
    for node in nodes:
        output = node.get("output_data") or {}
        for key in ("run_id", "team_run_id"):
            if output.get(key):
                _add_run(await run_store.get_run(db, str(output[key])))
    # Team children of any linked run.
    for row in list(runs):
        for child_id in row.get("child_run_ids") or []:
            _add_run(await run_store.get_run(db, str(child_id)))

    # Steps (with pinned tool versions) for every linked run.
    steps: list[dict] = []
    for row in runs:
        for step in await run_store.list_steps(db, str(row["id"])):
            steps.append({**step, "run_id": str(row["id"])})
    steps.sort(key=lambda s: s.get("created_at") or "")

    run_ids = {str(r["id"]) for r in runs}
    llm_calls = await mcp_service.get_recent_calls(db, limit=500, execution_id=str(execution_id))
    for run_id in run_ids:
        for call in await mcp_service.get_recent_calls(db, limit=500, execution_id=run_id):
            if call["id"] not in {c["id"] for c in llm_calls}:
                llm_calls.append(call)
    # A call carries the trace id of the run that made it. Join by
    # trace_id too: a row whose execution_id is a workflow id still
    # belongs to one run, and the trace_id join lands it on that run
    # even when two runs of the same agent overlap.
    _seen_call_ids = {c["id"] for c in llm_calls}
    for run_id in run_ids:
        for call in db.query(mcp_service.LLM_CALLS, "trace_id", run_id):
            if call["id"] not in _seen_call_ids:
                llm_calls.append(call)
                _seen_call_ids.add(call["id"])
    # Legacy rows: runs recorded before the ledger carried the run id
    # have execution_id None. Claim those that belong to a linked run
    # by agent and time window, never a row already owned by another
    # run, so old runs still trace even though nothing can re-tag them.
    # A row that carries a trace_id is owned by the run that id names,
    # and a run still going has no end bound, so only a finished run
    # claims rows, and only inside its own start/finish window. Two
    # overlapping runs of the same agent used to both claim the same
    # call; the first finished run that fits now takes it and the rest
    # skip it.
    if runs:
        seen_ids = {c["id"] for c in llm_calls}
        agent_ids = {str(r.get("agent_id") or "") for r in runs}
        legacy = await mcp_service.get_recent_calls(
            db, limit=500, workspace_id=str(known_ws_id) if known_ws_id else None
        )
        for call in legacy:
            if call.get("execution_id") is not None or call.get("trace_id") is not None:
                continue
            if call["id"] in seen_ids:
                continue
            if str(call.get("agent_id") or "") not in agent_ids:
                continue
            created = call.get("created_at") or ""
            for row in runs:
                if str(row.get("agent_id") or "") != str(call.get("agent_id") or ""):
                    continue
                started = row.get("started_at") or row.get("created_at") or ""
                finished = row.get("completed_at") or ""
                if not finished:
                    continue
                if started <= created <= finished:
                    llm_calls.append(call)
                    seen_ids.add(call["id"])
                    break
    llm_calls.sort(key=lambda c: c.get("created_at") or "")

    events, _total = await telemetry_service.list_events(
        db, workspace_id=None, execution_id=str(execution_id), limit=500
    )
    # Team-node children carry execution_id equal to their own run
    # id, not the workflow execution id, so the plain execution_id
    # list misses their events. Fetch each linked run's events too
    # and merge them in, deduped by event id.
    _seen_event_ids = {e["id"] for e in events}
    for run in runs:
        run_events, _ = await telemetry_service.list_events(
            db, workspace_id=None, execution_id=str(run["id"]), limit=500
        )
        for event in run_events:
            if event["id"] not in _seen_event_ids:
                events.append(event)
                _seen_event_ids.add(event["id"])
    events.sort(key=lambda e: e.get("created_at") or "")
    ws_id = known_ws_id
    if ws_id is None and kind == "workflow":
        workflow = await workflow_service.get_workflow_by_id(db, str(execution.get("workflow_id") or ""))
        ws_id = (workflow or {}).get("workspace_id")
    if ws_id is None and runs:
        ws_id = runs[0].get("workspace_id")

    # Failed provider attempts are not spend: the simulated "all
    # providers unavailable" reply carries estimated tokens for a
    # call that never happened, and the per-provider fallback rows
    # carry zeros. The run rows, the dashboard and the budget all
    # exclude them (see run_store.ledger_usage); the trace headline
    # used to count them, so a failed run showed phantom tokens the
    # run row did not have. The rows stay listed below with their
    # is_error flag, only the totals skip them.
    ledger_tokens = sum(
        mcp_service.call_total_tokens(c) for c in llm_calls if not c.get("is_error")
    )
    # Failed attempts stay listed; their tokens are excluded from
    # spend, and the payload says so instead of a bare "Totals
    # agree" next to a 94-token row and a 0-token header (#492).
    excluded_error_tokens = sum(
        mcp_service.call_total_tokens(c) for c in llm_calls if c.get("is_error")
    )
    excluded_error_calls = sum(1 for c in llm_calls if c.get("is_error"))
    ledger_cost = round(
        float(sum(c.get("cost_usd") or 0 for c in llm_calls if not c.get("is_error"))), 8
    )
    run_tokens = sum(r.get("total_tokens") or 0 for r in runs)
    run_cost = round(float(sum(r.get("cost_usd") or 0 for r in runs)), 8)
    graph_cost = round(graph_stats.get("total_cost_usd") or 0.0, 8)
    graph_tokens = graph_stats.get("total_tokens") or 0
    event_cost = round(float(sum(e.get("cost_usd") or 0 for e in events)), 8)

    return {
        "execution_id": str(execution_id),
        "kind": kind,
        "workspace_id": str(ws_id) if ws_id else None,
        "execution": execution,
        "graph": {"nodes": nodes, "stats": graph_stats},
        "runs": [
            run_store.public_run(
                r,
                child_runs=[
                    run_store.public_run(c)
                    for c in runs
                    if str(c.get("parent_run_id") or "") == str(r["id"])
                ],
            )
            for r in runs
        ],
        "steps": steps,
        "llm_calls": [
            {
                "id": str(c.get("id", "")),
                "provider": c.get("provider", ""),
                "model_name": c.get("model_name", ""),
                "execution_id": c.get("execution_id"),
                "agent_id": c.get("agent_id"),
                "prompt_tokens": c.get("prompt_tokens", 0),
                "completion_tokens": c.get("completion_tokens", 0),
                "total_tokens": mcp_service.call_total_tokens(c),
                "cost_usd": c.get("cost_usd", 0),
                "cost_known": c.get("cost_known", True),
                "cost_source": c.get("cost_source", "table"),
                "duration_ms": c.get("duration_ms", 0),
                "is_error": c.get("is_error", False),
                "created_at": c.get("created_at", ""),
            }
            for c in llm_calls
        ],
        "telemetry_events": events,
        "totals": {
            "ledger_tokens": ledger_tokens,
            "ledger_cost_usd": ledger_cost,
            "graph_tokens": graph_tokens,
            "graph_cost_usd": graph_cost,
            "run_tokens": run_tokens,
            "run_cost_usd": run_cost,
            "telemetry_event_cost_usd": event_cost,
            # The ledger is the single source of truth for cost: the
            # dashboard, telemetry stats and budget all sum it. Graph
            # and run totals are reported for comparison, not summed
            # in, so a drift between them is visible, not averaged away.
            "tokens": ledger_tokens,
            "cost_usd": ledger_cost,
            "excluded_error_tokens": excluded_error_tokens,
            "excluded_error_calls": excluded_error_calls,
            # The badge is a real comparison, on cost and on tokens:
            # a missing source used to count as agreement (a zero on
            # any side passed), so a run with no graph nodes showed
            # "Totals agree" next to cards reading 0 and a trace
            # showing spend. With the graph stats falling back to the
            # ledger when there are no nodes, a consistent run still
            # agrees; anything else shows the mismatch honestly.
            "totals_agree": (
                ledger_cost == graph_cost == run_cost
                and ledger_tokens == graph_tokens == run_tokens
            ),
        },
    }
