"""Durable run + trace store.

One row per run in ``agent_runs``, one row per step in
``agent_run_steps``. This is the source of truth the external run API
serves: ``GET .../runs/{run_id}`` returns the same steps the SSE stream
showed, because both read these rows.

A run carries: run id, agent id + agent/prompt/tool versions,
session id, user id, workspace id, status, timestamps, total tokens +
total cost, final output or error, and a checkpoint (messages + step
count + totals) so a restart or a pause can resume instead of failing.
A step carries: sequence number, kind (model / tool / guardrail /
approval), name, input summary, output summary, model + tokens + cost
for model steps, tool name + version + args + duration + status for
tool steps, and timestamps.

Tool arguments are stored as given; tool results are stored as a
summary (truncated) so a runaway tool cannot blow up the trace.
"""

import copy
import logging

from app.core.collections import AGENTS, LLM_CALLS, RUN_STEPS, RUNS
from app.core.db import AnyDB, AttrDict, normalize_iso, now_iso, stamp

logger = logging.getLogger(__name__)

# The one cost ledger. Run rows carry prompt/completion/total tokens
# and cost only as a cached projection of this ledger (see
# ``ledger_usage``): nothing here ever sums step costs into a second
# total, so the trace, Dashboard, Telemetry and the budget check can
# never disagree about what a run spent.

RUN_STATUSES = ("pending", "running", "completed", "failed", "cancelled", "paused", "awaiting_approval")

# How a run was started. Shown in the UI next to every run so a user can
# tell a manual run from a scheduled one or an external API call.
# "manual" is the default: the browser UI and curl without a value.
# "schedule" is set by the scheduler, "api" by an external caller that
# says so in the request body, "webhook" by a webhook trigger.
TRIGGER_SOURCES = ("manual", "api", "schedule", "webhook", "replay", "fork")


def resolve_agent_name(db: AnyDB, run: dict) -> str | None:
    """Live agent name for a run row, falling back to its snapshot.

    Runs snapshot agent_name at creation, so a renamed agent kept its
    old name on Dashboard Recent Runs and in RunInspector. The live
    row wins when the agent still exists; a deleted agent keeps the
    snapshot instead of going blank.
    """
    agent_id = run.get("agent_id")
    if agent_id:
        agent = db.get(AGENTS, str(agent_id))
        if agent is not None and not agent.get("deleted_at"):
            return agent.get("name") or run.get("agent_name")
    return run.get("agent_name")


def with_live_agent_names(db: AnyDB, runs: list[dict]) -> list[dict]:
    """Copies of run rows with the live agent name resolved.

    Copies, not the stored rows: the in-memory store hands out the
    same dict objects it stores, so writing the name back would
    rewrite the snapshot itself.
    """
    resolved = []
    for run in runs:
        copy_row = dict(run)
        copy_row["agent_name"] = resolve_agent_name(db, run)
        resolved.append(copy_row)
    return resolved


def normalize_trigger_source(value: str | None) -> str:
    """Validate a trigger source, defaulting to manual."""
    if value in TRIGGER_SOURCES:
        return value
    return "manual"


# Run content a guest must never read. The public demo workspace is
# shared by every visitor, and demo chat runs land in the same trace
# store as any run, so a guest reading run lists, traces, executions
# or streams would otherwise read other visitors' messages, model
# output, errors and tool payloads. Guests keep the showcase fields
# (status, agent name, tokens, cost, duration); content fields null
# out. Signed-in members never pass through this.
_RUN_CONTENT_KEYS = frozenset({
    "input", "output", "error", "error_message",
    "input_data", "output_data", "input_params",
    "tool_args", "tool_calls", "tool_steps", "args", "arguments",
    "content", "response", "messages", "checkpoint", "step_checkpoints",
    "pending_approval", "approval_decision", "last_approval", "citations",
    "handoff", "landing", "forked_from", "untrusted_content",
    "trigger_event", "attributes", "details",
    "session_id", "user_id", "outcome_by", "ip_address",
})


def redact_run_content(value):
    """Deep copy with run content fields nulled, for guest readers.

    Walks dicts and lists so nested steps, child runs, graph nodes
    and telemetry events in a trace are covered by the same rule,
    not by each endpoint remembering every field.
    """
    if isinstance(value, dict):
        return {
            key: None if key in _RUN_CONTENT_KEYS else redact_run_content(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_run_content(item) for item in value]
    return value

# Result summaries are capped so one huge tool result cannot bloat the trace.
STEP_OUTPUT_MAX_CHARS = 2000


def summarize(value, max_chars: int = STEP_OUTPUT_MAX_CHARS):
    """Truncate a step output to a short string for the trace."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value
    else:
        import json

        try:
            text = json.dumps(value, default=str)
        except Exception:
            text = str(value)
    if len(text) > max_chars:
        return text[:max_chars] + f"... [truncated, {len(text)} chars total]"
    return text


# ─── Runs ───────────────────────────────────────────────────────────


async def create_run(
    db: AnyDB,
    agent: dict,
    input_text: str,
    session_id: str | None = None,
    user_id: str | None = None,
    execution_id: str | None = None,
    mode: str = "sync",
    webhook_url: str | None = None,
    tool_versions: list[dict] | None = None,
    parent_run_id: str | None = None,
    team_id: str | None = None,
    orchestrator_id: str | None = None,
    trigger_source: str | None = None,
    prompt_id: str | None = None,
    prompt_version: int | None = None,
    eval_run_id: str | None = None,
    ab_variant_id: str | None = None,
    ab_test_id: str | None = None,
) -> dict:
    """Create a run row in pending status. The caller flips it to running."""
    import uuid

    # Prompt binding: the row records the binding from the agent when
    # the caller does not pass a resolved one. prompt_version is the
    # pinned version (None = follow current); the runtime overwrites
    # it with the version that actually ran once resolved.
    bound_prompt_id = prompt_id if prompt_id is not None else agent.get("prompt_id")
    bound_prompt_version = (
        prompt_version if prompt_version is not None else agent.get("prompt_version")
    )

    run = stamp({
        "agent_id": str(agent["id"]),
        "agent_version": agent.get("version") or 1,
        "agent_name": agent.get("name"),
        "_provider": agent.get("model_provider") or None,
        "_model": agent.get("model_name") or None,
        # The version of the system prompt that ran: the prompt
        # version for a bound agent, the agent's own version for an
        # unbound one (its system prompt is the agent's own text).
        "system_prompt_version": bound_prompt_version or (agent.get("version") or 1),
        "prompt_id": str(bound_prompt_id) if bound_prompt_id else None,
        "prompt_version": bound_prompt_version,
        # A/B test variant served by this run, resolved at run start
        # (see agent_runtime): the variant id plus its test, so the
        # trace says which variant served without a second lookup.
        "ab_variant_id": str(ab_variant_id) if ab_variant_id else None,
        "ab_test_id": str(ab_test_id) if ab_test_id else None,
        "workspace_id": str(agent.get("workspace_id") or ""),
        "session_id": session_id or str(uuid.uuid4()),
        "user_id": str(user_id) if user_id else None,
        "execution_id": str(execution_id) if execution_id else None,
        "status": "pending",
        "mode": mode,
        "trigger_source": normalize_trigger_source(trigger_source),
        "webhook_url": webhook_url,
        "input": input_text,
        "output": None,
        "error_message": None,
        "tool_versions": tool_versions or [],
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "cost_usd": 0.0,
        "step_count": 0,
        "started_at": None,
        "completed_at": None,
        "duration_ms": None,
        # Supervisor teams (Phase 5): a sub-run links to its parent run,
        # and a parent run lists its children with their own totals. The
        # parent's own prompt/completion tokens stay supervisor-only;
        # child spend lives in child_tokens / child_cost_usd so the two
        # are never mixed up in the trace.
        "parent_run_id": str(parent_run_id) if parent_run_id else None,
        "team_id": str(team_id) if team_id else None,
        "orchestrator_id": str(orchestrator_id) if orchestrator_id else None,
        "eval_run_id": str(eval_run_id) if eval_run_id else None,
        "child_run_ids": [],
        "child_tokens": 0,
        "child_cost_usd": 0.0,
        "cancel_requested": False,
        "pause_requested": False,
        # Approval pause (Phase 3 guardrails): the tool call waiting
        # for a decision, and the decision once it lands. Both are
        # part of the checkpointed state, so a resume after a deploy
        # still knows what was asked and what was decided.
        "pending_approval": None,
        "approval_decision": None,
        "checkpoint": None,
        # Per-step checkpoint snapshots for fork-from-step, keyed by
        # step seq. Capped in checkpoint_run so a long run cannot
        # grow the row without bound.
        "step_checkpoints": {},
        # Lineage when this run was forked from another run's step.
        "forked_from": None,
        # Injection policy taint: set once untrusted tool output
        # enters the run, never cleared within the run.
        "untrusted_content": None,
    })
    db.add(RUNS, run)
    try:
        from app.services import log_service

        log_service.emit(
            db, "agent.run.started", component="runs",
            message=f"Run started for {agent.get('name') or 'agent'}",
            workspace_id=run.get("workspace_id"), user_id=user_id,
            agent_id=run.get("agent_id"), run_id=run["id"],
            trace_id=str(run["id"]),
            provider=agent.get("model_provider") or None,
            model=agent.get("model_name") or None,
            team_id=team_id, orchestrator_id=orchestrator_id,
            attributes={"trigger_source": run.get("trigger_source"), "mode": mode},
        )
    except Exception:  # noqa: BLE001 - logging never blocks a run
        pass
    return run


async def create_gateway_run(
    db: AnyDB,
    workspace_id: str | None,
    input_text: str,
    user_id: str | None = None,
    execution_id: str | None = None,
    trigger_source: str | None = "api",
    run_id: str | None = None,
    agent_name: str | None = None,
) -> dict:
    """Create a run row for a standalone gateway call (no agent).

    Raw chat paths (POST /mcp/chat/completions, /mcp/chat/stream, the
    MCP ``chat`` tool, memory summaries, eval judge calls) have no
    agent and no run loop, so without this their model calls left no
    trace: spend showed in the ledger but nowhere else. A gateway run
    is the same row shape as an agent run with no agent id, so the
    trace, telemetry and dashboard reads all work unchanged. The
    run starts running at once: a gateway call starts the moment it
    is created, there is no pending step before it.

    ``run_id`` pins the row id (an eval run creates its run row under
    the eval run's own id, so the case runs link to it and the trace
    endpoint finds it); ``agent_name`` labels the row (an eval run
    reads "eval" instead of the generic "gateway chat").
    """
    import uuid

    row: dict = {
        "agent_id": None,
        "agent_version": 1,
        "agent_name": agent_name or "gateway chat",
        "system_prompt_version": 1,
        "prompt_id": None,
        "prompt_version": None,
        # A/B variant served by this gateway call, resolved in route()
        # through the same shared function the runtime uses.
        "ab_variant_id": None,
        "ab_test_id": None,
        "workspace_id": str(workspace_id) if workspace_id else "",
        "session_id": str(uuid.uuid4()),
        "user_id": str(user_id) if user_id else None,
        "execution_id": str(execution_id) if execution_id else None,
        "status": "running",
        "mode": "sync",
        "trigger_source": normalize_trigger_source(trigger_source),
        "webhook_url": None,
        "input": input_text,
        "output": None,
        "error_message": None,
        "tool_versions": [],
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "cost_usd": 0.0,
        "step_count": 0,
        "started_at": now_iso(),
        "completed_at": None,
        "duration_ms": None,
        "parent_run_id": None,
        "team_id": None,
        "orchestrator_id": None,
        "eval_run_id": None,
        "child_run_ids": [],
        "child_tokens": 0,
        "child_cost_usd": 0.0,
        "cancel_requested": False,
        "pause_requested": False,
        "pending_approval": None,
        "approval_decision": None,
        "checkpoint": None,
        # Per-step checkpoint snapshots for fork-from-step, keyed by
        # step seq. Capped in checkpoint_run so a long run cannot
        # grow the row without bound.
        "step_checkpoints": {},
        # Lineage when this run was forked from another run's step.
        "forked_from": None,
        # Injection policy taint: set once untrusted tool output
        # enters the run, never cleared within the run.
        "untrusted_content": None,
    }
    if run_id:
        row["id"] = run_id
    run = stamp(row)
    db.add(RUNS, run)
    return run


# ─── Legacy execution view (T7) ─────────────────────────

# Run rows carry "awaiting_approval" too, and the execution view
# keeps it: collapsing it to "paused" made the same run read as two
# different states on the AgentDetail tab (the runs list shows
# awaiting_approval, the executions list showed paused).
EXECUTION_STATUS_FOR_RUN = {
    "pending": "pending",
    "running": "running",
    "completed": "completed",
    "failed": "failed",
    "cancelled": "cancelled",
    "paused": "paused",
    "awaiting_approval": "awaiting_approval",
}


def project_execution(run: dict, redact_content: bool = False) -> dict:
    """The legacy execution shape for one run row.

    T7 read view: ``agent_executions`` is gone as a collection, so
    every reader that used to fetch that row gets this projection of
    the run row instead, under the same id. Tokens and cost are the
    run's live totals, not None until finished: the runs list on the
    same AgentDetail tab already shows live totals, and hiding them
    here made one run read as two different runs. ``tool_steps``
    comes from the tool calls the runtime stored on the run row when
    it finished.
    """
    status = EXECUTION_STATUS_FOR_RUN.get(run.get("status") or "pending", "pending")
    output_data = None
    if status == "completed":
        output_data = {
            "response": run.get("output") or "",
            "provider": run.get("_provider") or "",
            "model": run.get("_model") or "",
            "run_id": str(run["id"]),
        }
        tool_calls = run.get("tool_calls") or []
        if tool_calls:
            output_data["tool_steps"] = tool_calls
    input_data = run.get("input_data")
    if input_data is None:
        input_data = {"input": run.get("input")} if run.get("input") is not None else None
    payload = {
        "id": str(run["id"]),
        "agent_id": str(run.get("agent_id") or ""),
        "user_id": run.get("user_id"),
        "session_id": run.get("session_id"),
        "status": status,
        "input_data": input_data,
        "output_data": output_data,
        "error_message": run.get("error_message"),
        "started_at": run.get("started_at"),
        "completed_at": run.get("completed_at"),
        "duration_ms": run.get("duration_ms"),
        "prompt_tokens": run.get("prompt_tokens") or 0,
        "completion_tokens": run.get("completion_tokens") or 0,
        "total_tokens": run.get("total_tokens") or 0,
        "cost_usd": run.get("cost_usd") or 0.0,
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
        # Run-row links, for callers that need the trace fields.
        "run_id": str(run["id"]),
        "parent_run_id": run.get("parent_run_id"),
        "child_run_ids": list(run.get("child_run_ids") or []),
        "eval_run_id": run.get("eval_run_id"),
    }
    if redact_content:
        payload = redact_run_content(payload)
    return AttrDict(payload)


async def get_run(db: AnyDB, run_id: str) -> dict | None:
    """Get a run row by id."""
    return db.get(RUNS, str(run_id))


async def get_run_by_execution(db: AnyDB, execution_id: str) -> dict | None:
    """Get the run linked to an agent execution, if any."""
    rows = db.query(RUNS, "execution_id", str(execution_id))
    if not rows:
        return None
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows[0]


def _duration_ms(started_iso: str | None) -> int | None:
    if not started_iso:
        return None
    from datetime import datetime, timezone

    try:
        start = datetime.fromisoformat(started_iso.replace("Z", "+00:00"))
        return int((datetime.now(timezone.utc) - start).total_seconds() * 1000)
    except Exception:
        return None


def _merge_control_flags(db: AnyDB, run: dict) -> None:
    """Keep cancel/pause flags set by another request.

    The runtime holds the run row in memory and rewrites it after every
    step. A cancel or pause request that lands between two writes sets
    the flag on the stored row; a blind rewrite from the stale in-memory
    copy would wipe it and the run would never stop. The stored flag
    wins when it is set.
    """
    current = db.get(RUNS, str(run["id"]))
    if current is not None:
        if current.get("cancel_requested"):
            run["cancel_requested"] = True
        if current.get("pause_requested"):
            run["pause_requested"] = True


def save_run(db: AnyDB, run: dict) -> dict:
    """Persist a mutated run row."""
    _merge_control_flags(db, run)
    db.set(RUNS, run["id"], run)
    return run


def clear_control_flags(db: AnyDB, run: dict) -> dict:
    """Clear cancel/pause flags with a raw write.

    The merge in :func:`save_run` preserves flags set by another
    request, so clearing must bypass it: after a run pauses, the stored
    pause flag is cleared here, and ``continue_run`` clears both flags
    before resuming, or the resumed run would pause again at once.
    """
    run["pause_requested"] = False
    run["cancel_requested"] = False
    db.set(RUNS, run["id"], run)
    return run


def ledger_usage(db: AnyDB, run_id: str) -> dict:
    """A run's tokens and cost, summed from the one ledger.

    The join is ``llm_calls.trace_id``: the gateway stamps every
    ledger row with the run id, so this is the same spend the
    Dashboard, Telemetry and the budget check read. Failed provider
    attempts (``is_error``) are not spend: the simulated
    "all providers unavailable" reply carries estimated tokens for a
    call that never happened, and the per-provider fallback rows
    carry zeros, so skipping them keeps phantom tokens out of the
    run row, the dashboard tokens and the budget tokens. A run with
    no model calls sums to zero. The failed attempts are counted
    separately (``failed_call_count``) instead of dropped: a failed
    run reads 0 tokens but the dashboard can still say it attempted
    calls, so the failure stays visible instead of invisible.
    """
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0
    cost_usd = 0.0
    failed_call_count = 0
    for row in db.query(LLM_CALLS, "trace_id", str(run_id)):
        if row.get("is_error"):
            failed_call_count += 1
            continue
        prompt_tokens += int(row.get("prompt_tokens") or 0)
        completion_tokens += int(row.get("completion_tokens") or 0)
        # A stored total of 0 with real prompt/completion parts is a
        # missing total, not zero spend (#492): fall back to the sum.
        total_tokens += int(
            row.get("total_tokens")
            or (row.get("prompt_tokens") or 0) + (row.get("completion_tokens") or 0)
        )
        cost_usd += float(row.get("cost_usd") or 0.0)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "cost_usd": round(cost_usd, 8),
        "failed_call_count": failed_call_count,
    }


def refresh_run_usage(db: AnyDB, run: dict) -> dict:
    """Rewrite a run row's usage fields from the ledger and persist it.

    The fields stay on the row (the trace, the legacy execution view
    and the run envelopes all read them), but they are a projection,
    never a second bookkeeping path: after any step lands, the row
    reports exactly what the ledger says the run spent.
    """
    usage = ledger_usage(db, str(run["id"]))
    run["prompt_tokens"] = usage["prompt_tokens"]
    run["completion_tokens"] = usage["completion_tokens"]
    run["total_tokens"] = usage["total_tokens"]
    run["cost_usd"] = usage["cost_usd"]
    save_run(db, run)
    return run


def refresh_child_usage(db: AnyDB, run: dict) -> dict:
    """Rewrite a parent run's child totals from the children's ledger.

    Same projection rule as :func:`refresh_run_usage`, one level up:
    each child run's spend is its own ledger sum, so the parent's
    child totals are recomputed from the ledger every time a child
    lands instead of accumulated from child row fields.
    """
    child_tokens = 0
    child_cost = 0.0
    child_prompt = 0
    child_completion = 0
    for child_id in run.get("child_run_ids") or []:
        usage = ledger_usage(db, str(child_id))
        child_tokens += usage["total_tokens"]
        child_cost += usage["cost_usd"]
        child_prompt += usage["prompt_tokens"]
        child_completion += usage["completion_tokens"]
    run["child_tokens"] = child_tokens
    run["child_cost_usd"] = round(child_cost, 8)
    run["child_prompt_tokens"] = child_prompt
    run["child_completion_tokens"] = child_completion
    save_run(db, run)
    return run


def checkpoint_run(db: AnyDB, run: dict, messages: list[dict]) -> dict:
    """Persist the loop state after a step so a restart can resume.

    The checkpoint holds the message list (plain dicts), the step count
    and the running totals. It is best-effort: a checkpoint failure is
    logged by the caller, never fatal to the run.
    """
    # The checkpointed totals are the ledger projection, same as the
    # row itself, so a resumed run never restarts from a stale sum.
    refresh_run_usage(db, run)
    scrubbed = copy.deepcopy(messages)
    for message in scrubbed:
        if isinstance(message, dict) and message.get("role") == "system":
            content = message.get("content")
            if isinstance(content, str):
                # A checkpoint is stored run state: secret-ref
                # literals never belong in it.
                import re as _re

                message["content"] = _re.sub(
                    r"\{\{secrets\.[A-Za-z0-9_\-]+\}\}",
                    "[secret reference removed]",
                    content,
                )
    run["checkpoint"] = {
        "messages": scrubbed,
        "step_count": run.get("step_count") or 0,
        "prompt_tokens": run.get("prompt_tokens") or 0,
        "completion_tokens": run.get("completion_tokens") or 0,
        "cost_usd": run.get("cost_usd") or 0.0,
    }
    # Fork-from-step snapshot: the same scrubbed messages keyed by
    # the step they follow. Last 50 steps kept; older forks get a
    # clear error from the fork endpoint instead of a wrong state.
    snapshots = dict(run.get("step_checkpoints") or {})
    # Size guard: snapshots are full message lists, and a run row is
    # one document. Past roughly 200KB of context the snapshot is
    # skipped and that step simply is not forkable; the latest
    # checkpoint above still resumes the run itself.
    import json as _json

    if len(_json.dumps(scrubbed, default=str)) <= 200_000:
        snapshots[str(run.get("step_count") or 0)] = scrubbed
    if len(snapshots) > 50:
        for key in sorted(snapshots, key=lambda k: int(k))[: len(snapshots) - 50]:
            snapshots.pop(key, None)
    run["step_checkpoints"] = snapshots
    _merge_control_flags(db, run)
    db.set(RUNS, run["id"], run)
    return run


def finish_run(
    db: AnyDB,
    run: dict,
    status: str,
    output: str | None = None,
    error_message: str | None = None,
) -> dict:
    """Mark a run terminal (completed / failed / cancelled / paused)."""
    run["status"] = status
    run["output"] = output
    run["error_message"] = error_message
    run["completed_at"] = now_iso()
    run["duration_ms"] = _duration_ms(run.get("started_at"))
    # Final totals come from the ledger, not from the step sums the
    # row used to carry: a finished run reports its ledger spend.
    refresh_run_usage(db, run)
    # Cost anomaly (#411): flag a run far above its agent p90 in the
    # trace. Best effort, never blocks finishing.
    try:
        from app.services import governance_service

        run["cost_anomaly"] = governance_service.run_cost_anomaly(db, run)
    except Exception:  # noqa: BLE001
        pass
    # T21 (G20): a finished or parked run exports its trace as OTel
    # spans. Best effort only: export never raises, and with the toggle
    # off it is a no-op, so runs behave exactly as before when OTel is
    # off. Parked runs (paused, awaiting_approval) export too: a run
    # that parks is visible in the trace backend at once, and a run
    # that later resumes and finishes exports a second span carrying
    # its final status, told apart by the status attribute.
    try:
        from app.services import log_service

        if not run.get("_provider") or not run.get("_model"):
            # Gateway and resumed runs can finish without the transient
            # fields set. The ledger row for this trace names the
            # provider and model that actually answered.
            for row in db.query(LLM_CALLS, "trace_id", str(run.get("id"))):
                if row.get("provider"):
                    run["_provider"] = row.get("provider")
                if row.get("model"):
                    run["_model"] = row.get("model")
        log_service.emit(
            db,
            "agent.run.failed" if status == "failed" else "agent.run.completed",
            component="runs",
            severity="error" if status == "failed" else "info",
            message=f"Run {status}" + (f": {error_message}" if error_message else ""),
            workspace_id=run.get("workspace_id"), user_id=run.get("user_id"),
            agent_id=run.get("agent_id"), run_id=run.get("id"),
            trace_id=str(run.get("id")) if run.get("id") else None,
            provider=run.get("_provider") or None,
            model=run.get("_model") or None,
            team_id=run.get("team_id"), orchestrator_id=run.get("orchestrator_id"),
            duration_ms=run.get("duration_ms"),
            attributes={"status": status, "cost_usd": run.get("cost_usd"),
                        "total_tokens": run.get("total_tokens")},
        )
    except Exception:  # noqa: BLE001 - logging never blocks a run
        pass
    # Dashboard sync: a finished or parked run changes call, token,
    # cost and run counts. Drop the read cache so the next dashboard
    # load recomputes instead of serving pre-run counts.
    try:
        from app.services import read_cache

        read_cache.clear_read_cache()
    except Exception:  # noqa: BLE001 - cache clear never blocks a run
        pass
    if status in ("completed", "failed", "cancelled", "paused", "awaiting_approval"):
        try:
            from app.services import otel_export

            otel_export.export_run_trace(db, run)
        except Exception as e:
            logger.warning("OTel export failed for run %s: %s", run.get("id"), e)
    return run


# ─── Steps ──────────────────────────────────────────────────────────


async def add_step(db: AnyDB, run: dict, step: dict) -> dict:
    """Append one ordered step to the trace and refresh the run usage.

    The step keeps its own tokens and cost (the trace shows what each
    turn spent), but the run row's totals are NOT summed from the
    steps: they are refreshed from the ``llm_calls`` ledger, so a step
    with no ledger row behind it can never invent spend on the run.
    """
    seq = (run.get("step_count") or 0) + 1
    row = stamp({
        "run_id": str(run["id"]),
        "agent_id": str(run.get("agent_id") or ""),
        "workspace_id": str(run.get("workspace_id") or ""),
        "user_id": str(run.get("user_id") or "") if run.get("user_id") else None,
        "execution_id": str(run.get("execution_id") or "") if run.get("execution_id") else None,
        "seq": seq,
        "kind": step.get("kind") or "model",
        "name": step.get("name"),
        "status": step.get("status") or "completed",
        "model": step.get("model"),
        "provider": step.get("provider"),
        "input": summarize(step.get("input")),
        "output": summarize(step.get("output")),
        "tool_name": step.get("tool_name"),
        "tool_version": step.get("tool_version"),
        "tool_args": step.get("tool_args"),
        "ab_variant_id": step.get("ab_variant_id"),
        "duration_ms": step.get("duration_ms"),
        "prompt_tokens": step.get("prompt_tokens") or 0,
        "completion_tokens": step.get("completion_tokens") or 0,
        "cost_usd": step.get("cost_usd") or 0.0,
        "error_message": step.get("error_message"),
        "attempts": step.get("attempts") or 1,
        "idempotency_key": step.get("idempotency_key"),
        "deduped": bool(step.get("deduped")),
        "handoff": step.get("handoff"),
        "context_breakdown": step.get("context_breakdown"),
        "trust": step.get("trust"),
    })
    db.add(RUN_STEPS, row)
    run["step_count"] = seq
    # Usage on the row is the ledger projection (see ledger_usage),
    # refreshed here so every reader of the row sees the ledger spend
    # the moment the step lands.
    refresh_run_usage(db, run)
    return row


async def list_steps(db: AnyDB, run_id: str) -> list[dict]:
    """All steps for a run, in order."""
    rows = db.query(RUN_STEPS, "run_id", str(run_id))
    rows.sort(key=lambda r: (r.get("seq") or 0, r.get("created_at") or ""))
    return rows


# ─── Listing ────────────────────────────────────────────────────────


async def list_runs(
    db: AnyDB,
    agent_id: str | None = None,
    workspace_id: str | None = None,
    session_id: str | None = None,
    status: str | None = None,
    since_iso: str | None = None,
    page: int = 1,
    page_size: int = 50,
    team_id: str | None = None,
    orchestrator_id: str | None = None,
    parent_run_id: str | None = None,
    parent_only: bool = False,
    trigger_source: str | None = None,
) -> tuple[list[dict], int]:
    """List runs with optional filters, newest first."""
    if agent_id:
        rows = db.query(RUNS, "agent_id", str(agent_id))
    elif workspace_id:
        rows = db.query(RUNS, "workspace_id", str(workspace_id))
    else:
        rows = db.query(RUNS)
    if team_id:
        rows = [r for r in rows if str(r.get("team_id") or "") == str(team_id)]
    if orchestrator_id:
        rows = [r for r in rows if str(r.get("orchestrator_id") or "") == str(orchestrator_id)]
    if parent_run_id:
        rows = [r for r in rows if str(r.get("parent_run_id") or "") == str(parent_run_id)]
    if parent_only:
        rows = [r for r in rows if not r.get("parent_run_id")]
    if trigger_source:
        rows = [r for r in rows if (r.get("trigger_source") or "manual") == trigger_source]
    if session_id:
        rows = [r for r in rows if str(r.get("session_id") or "") == str(session_id)]
    if status:
        rows = [r for r in rows if r.get("status") == status]
    if since_iso:
        # Normalize both sides: rows carry Z and +00:00 spellings,
        # and a raw string compare misorders/excludes real runs
        # (dashboard recent runs omitted a just-made run, #498).
        since_norm = normalize_iso(since_iso)
        rows = [r for r in rows if normalize_iso(r.get("created_at")) >= since_norm]
    rows.sort(key=lambda r: normalize_iso(r.get("created_at")), reverse=True)
    total = len(rows)
    start = (page - 1) * page_size
    page_rows = rows[start : start + page_size]
    # Live agent names, not the creation-time snapshot: a renamed agent
    # kept its old name in every run list otherwise.
    return with_live_agent_names(db, page_rows), total


def build_receipts(run: dict, steps: list[dict] | None) -> dict:
    """Answer receipts: what actually produced this run's output.

    Every field comes from stored run data, nothing is invented.
    A field the run never recorded stays None and the UI shows it
    as not recorded. Tool entries carry the trace step seq so the
    UI can anchor back to the stored trace row.
    """
    steps = steps or []
    tools_used = [
        {
            "tool": s.get("tool_name") or s.get("name"),
            "status": s.get("status"),
            "seq": s.get("seq"),
            "duration_ms": s.get("duration_ms"),
        }
        for s in steps
        if s.get("kind") == "tool"
    ]
    model = None
    provider = None
    for step in reversed(steps):
        if step.get("kind") == "model" and step.get("model"):
            model = step.get("model")
            provider = step.get("provider")
            break
    if model is None:
        model = run.get("_model") or run.get("model_name")
        provider = run.get("_provider") or run.get("model_provider")
    citations = run.get("citations")
    return {
        "tools_used": tools_used,
        "citations": citations if isinstance(citations, list) else None,
        "model": model,
        "provider": provider,
        "prompt_tokens": run.get("prompt_tokens"),
        "completion_tokens": run.get("completion_tokens"),
        "total_tokens": run.get("total_tokens"),
        "cost_usd": run.get("cost_usd"),
        "duration_ms": run.get("duration_ms"),
        "output_validation": run.get("output_validation"),
    }


def public_run(run: dict, steps: list[dict] | None = None, child_runs: list[dict] | None = None, db: AnyDB | None = None, redact_content: bool = False) -> dict:
    """The trace shape the API returns: run + every step in order.

    ``child_runs`` is a list of already-public child runs (supervisor
    sub-runs); pass it when the caller has expanded the children, so a
    parent trace shows each sub-run with its own tokens and cost.

    Pass ``db`` on single-run reads: the agent name resolves live
    instead of showing the creation-time snapshot. List reads resolve
    in :func:`list_runs` already, so they do not need it here.
    """
    agent_name = resolve_agent_name(db, run) if db is not None else run.get("agent_name")
    payload = {
        "run_id": str(run["id"]),
        "agent_id": str(run.get("agent_id") or ""),
        "agent_name": agent_name,
        "agent_version": run.get("agent_version"),
        "prompt_id": run.get("prompt_id"),
        "prompt_version": run.get("prompt_version"),
        "prompt_label": run.get("prompt_label"),
        "system_prompt_version": run.get("system_prompt_version"),
        "ab_variant_id": run.get("ab_variant_id"),
        "ab_test_id": run.get("ab_test_id"),
        "workspace_id": str(run.get("workspace_id") or ""),
        "session_id": run.get("session_id"),
        "user_id": run.get("user_id"),
        "execution_id": run.get("execution_id"),
        "parent_run_id": run.get("parent_run_id"),
        "team_id": run.get("team_id"),
        "orchestrator_id": run.get("orchestrator_id"),
        "eval_run_id": run.get("eval_run_id"),
        "child_run_ids": list(run.get("child_run_ids") or []),
        "child_runs": child_runs if child_runs is not None else [],
        "child_tokens": run.get("child_tokens") or 0,
        "child_cost_usd": run.get("child_cost_usd") or 0.0,
        "status": run.get("status"),
        # Human verdict on the result, the denominator of cost per
        # accepted outcome. None until someone marks it.
        "outcome": run.get("outcome"),
        # Batch 15 (#502): human annotation and online judge score
        # ride on the run row, so the trace shows both.
        "annotation": run.get("annotation"),
        "online_eval": run.get("online_eval"),
        "outcome_at": run.get("outcome_at"),
        "outcome_note": run.get("outcome_note"),
        "outcome_by": run.get("outcome_by"),
        # Budget envelope landing: partial is completed work that
        # stopped at the cap, never dressed up as full success.
        "partial": bool(run.get("partial")),
        "landing": run.get("landing"),
        "context_breakdown": run.get("context_breakdown"),
        "mode": run.get("mode"),
        "trigger_source": run.get("trigger_source") or "manual",
        "input": run.get("input"),
        "output": run.get("output"),
        "error_message": run.get("error_message"),
        "tool_versions": run.get("tool_versions") or [],
        "usage": {
            "prompt_tokens": run.get("prompt_tokens") or 0,
            "completion_tokens": run.get("completion_tokens") or 0,
            "total_tokens": run.get("total_tokens") or 0,
            "cost_usd": run.get("cost_usd") or 0.0,
        },
        # One meaning for totals everywhere: own usage plus child
        # spend. Parent rows and dashboards show total_usage, the
        # own/child split stays available above for the trace view.
        "total_usage": {
            "prompt_tokens": (run.get("prompt_tokens") or 0)
            + (run.get("child_prompt_tokens") or 0),
            "completion_tokens": (run.get("completion_tokens") or 0)
            + (run.get("child_completion_tokens") or 0),
            "total_tokens": (run.get("total_tokens") or 0)
            + (run.get("child_tokens") or 0),
            "cost_usd": round(
                (run.get("cost_usd") or 0.0)
                + (run.get("child_cost_usd") or 0.0), 6
            ),
        },
        "step_count": run.get("step_count") or 0,
        "started_at": run.get("started_at"),
        "completed_at": run.get("completed_at"),
        "duration_ms": run.get("duration_ms"),
        "pending_approval": run.get("pending_approval"),
        "handoff": run.get("handoff"),
        "replay_of": run.get("replay_of"),
        "forked_from": run.get("forked_from"),
        "untrusted_content": run.get("untrusted_content"),
        "forkable_steps": sorted(
            int(k) for k in (run.get("step_checkpoints") or {}).keys()
            if str(k).isdigit()
        ),
        "tool_verification": run.get("tool_verification"),
        # Batch 10: delegation chain, identity metadata (never the
        # token), external trace mark, cost anomaly flag.
        "delegation_chain": run.get("delegation_chain"),
        "agent_identity": run.get("agent_identity"),
        "external": bool(run.get("external")),
        "source": run.get("source"),
        "cost_anomaly": run.get("cost_anomaly"),
        "output_validation": run.get("output_validation"),
        "citations": run.get("citations"),
        "receipts": build_receipts(run, steps),
        "approval_decision": run.get("approval_decision"),
        "last_approval": run.get("last_approval"),
        "created_at": run.get("created_at"),
        "steps": [
            {
                "seq": s.get("seq"),
                "kind": s.get("kind"),
                "name": s.get("name"),
                "status": s.get("status"),
                "user_id": s.get("user_id"),
                "model": s.get("model"),
                "provider": s.get("provider"),
                "input": s.get("input"),
                "output": s.get("output"),
                "tool_name": s.get("tool_name"),
                "tool_version": s.get("tool_version"),
                "tool_args": s.get("tool_args"),
                "ab_variant_id": s.get("ab_variant_id"),
                "duration_ms": s.get("duration_ms"),
                "prompt_tokens": s.get("prompt_tokens") or 0,
                "completion_tokens": s.get("completion_tokens") or 0,
                "cost_usd": s.get("cost_usd") or 0.0,
                "error_message": s.get("error_message"),
                "attempts": s.get("attempts") or 1,
                "idempotency_key": s.get("idempotency_key"),
                "deduped": bool(s.get("deduped")),
                "handoff": s.get("handoff"),
                "context_breakdown": s.get("context_breakdown"),
                "trust": s.get("trust"),
                "created_at": s.get("created_at"),
            }
            for s in (steps or [])
        ],
    }
    # Guest readers of the public demo get the showcase fields only:
    # input, output, error, step payloads and session ids null out.
    return redact_run_content(payload) if redact_content else payload
